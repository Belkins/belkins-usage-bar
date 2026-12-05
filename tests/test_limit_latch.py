"""A session stopped at a limit stays marked (SPEC-CAPACITY 13.10, second paragraph).

Measured over 900 transcripts (``.research/probes/limit-probe/REPORT.md``): every
stop is an assistant record marked as an API error, model ``<synthetic>``, error
``rate_limit``; the person came back after a median of 1,180 s; and in 5 of 16
stops the session wrote other records while still stopped (queued notices of
background tasks, a scheduled-task record). The fleet used to drop the flag 180 s
after the transcript's last change. These tests pin the rule that replaced it:

* a stop holds while its process lives, until the person's own text or an
  assistant reply that is not an error follows it;
* records of any other kind, and growth alone, do not release it, and no time
  window ends it;
* the stop's own ``timestamp`` is kept (``limit_since``), never the status stamp;
* the latch's memory is pruned to live sessions every pass, and a pass reads only
  a bounded part of each transcript.

Every transcript here is written by the test from the record shapes the report
names; no real transcript is read. Run directly::

    PY=~/.local/share/uv/tools/claude-swap/bin/python
    $PY tests/test_limit_latch.py
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import sys
import tempfile
import time
import traceback
from pathlib import Path
from typing import Any, Iterator

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")  # never open Finder from a test

from cc_usage_widget import fleet  # noqa: E402

PID = 4242
SID = "0c4e9a51-7d2b-4c1e-9f00-5b6a7c8d9e01"
CWD = "/work/orbit"
T_STOP = "2026-12-03T10:00:00.000Z"
T_STOP_EPOCH = 1796292000.0
T_LATER = "2026-12-03T10:20:00.000Z"
T_LATER_EPOCH = 1796293200.0


# --- record shapes named by the report -------------------------------------------------


def stop(ts: str | None = T_STOP, text: str = "You've hit your limit · resets 5pm") -> dict[str, Any]:
    rec: dict[str, Any] = {
        "type": "assistant",
        "isApiErrorMessage": True,
        "error": "rate_limit",
        "message": {"role": "assistant", "model": "<synthetic>", "content": [{"type": "text", "text": text}]},
    }
    if ts is not None:
        rec["timestamp"] = ts
    return rec


def credits_stop(ts: str = T_STOP) -> dict[str, Any]:
    return stop(ts, text="Fable 5.2 now requires usage credits")


def persons_text(ts: str = T_LATER) -> dict[str, Any]:
    return {"type": "user", "message": {"role": "user", "content": "carry on"}, "timestamp": ts}


def good_reply(ts: str = T_LATER) -> dict[str, Any]:
    return {
        "type": "assistant",
        "message": {
            "role": "assistant",
            "model": "claude-opus-5-5",
            "content": [{"type": "text", "text": "Picking up where we stopped."}],
            "usage": {"input_tokens": 120, "output_tokens": 30},
        },
        "timestamp": ts,
    }


def error_reply() -> dict[str, Any]:
    return {
        "type": "assistant",
        "isApiErrorMessage": True,
        "message": {"role": "assistant", "model": "<synthetic>", "content": [{"type": "text", "text": "Overloaded"}]},
    }


def queued_notice() -> dict[str, Any]:
    return {
        "type": "queue-operation",
        "operation": "enqueue",
        "timestamp": T_LATER,
        "content": "<task-notification>background task finished</task-notification>",
    }


def scheduled_task_record() -> dict[str, Any]:
    return {"type": "system", "subtype": "scheduled_task_fire", "timestamp": T_LATER, "content": "tick"}


def snapshot_record() -> dict[str, Any]:
    return {"type": "file-history-snapshot", "messageId": "m-1", "snapshot": {"trackedFileBackups": {}}}


def hook_records() -> list[dict[str, Any]]:
    return [
        {"type": "system", "subtype": "stop_hook_summary", "hookCount": 1, "timestamp": T_LATER},
        {"type": "attachment", "attachment": {"type": "hook_success", "hookName": "Stop"}, "timestamp": T_LATER},
    ]


def caveat_and_command_records() -> list[dict[str, Any]]:
    """What a slash command run at the stop writes: a hidden caveat, the command, its output."""
    return [
        {"type": "user", "isMeta": True, "message": {"role": "user", "content": "<local-command-caveat>x</local-command-caveat>"}},
        {"type": "user", "message": {"role": "user", "content": "<command-name>/usage</command-name>"}},
        {"type": "user", "message": {"role": "user", "content": "<local-command-stdout>5h 100%</local-command-stdout>"}},
        {"type": "last-prompt", "lastPrompt": "carry on"},
    ]


def tool_result_record() -> dict[str, Any]:
    return {
        "type": "user",
        "toolUseResult": {"stdout": "ok"},
        "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}]},
    }


# --- harness ------------------------------------------------------------------------------


class Harness:
    """One synthetic session: a transcript in a temporary projects root, a registry
    record passed straight in (so no real pid is looked at), and its own latch."""

    def __init__(self, root: Path, *, pid: int = PID, sid: str = SID, latch: fleet.LimitLatch | None = None) -> None:
        self.root = root
        self.pid, self.sid = pid, sid
        self.projects = root / "projects"
        slug = re.sub(r"[^a-zA-Z0-9-]", "-", CWD)
        (self.projects / slug).mkdir(parents=True, exist_ok=True)
        self.path = self.projects / slug / f"{sid}.jsonl"
        self.latch = latch if latch is not None else fleet.LimitLatch()

    def write(self, *records: dict[str, Any]) -> None:
        with self.path.open("a", encoding="utf-8") as fh:
            for rec in records:
                fh.write(json.dumps(rec) + "\n")

    def age(self, seconds: float) -> None:
        """Make the transcript look untouched for *seconds* (the old window was 180 s)."""
        then = time.time() - seconds
        os.utime(self.path, (then, then))

    def run(self, *, now: float | None = None) -> dict[str, Any]:
        record = {"pid": self.pid, "sessionId": self.sid, "cwd": CWD, "kind": "interactive"}
        out = fleet.detect_session_interruptions(
            self.root / "sessions",
            [self.projects],
            records=[record],
            latch=self.latch,
            now=time.time() + 7200 if now is None else now,
        )
        return out.get(self.pid, {})


@contextlib.contextmanager
def harness(**kw: Any) -> Iterator[Harness]:
    with tempfile.TemporaryDirectory() as tmp:
        yield Harness(Path(tmp), **kw)


START_A = "Tue Dec  1 09:03:23 2026"
START_B = "Wed Dec  2 11:15:40 2026"
ORG = "00000000-0000-4000-8000-0000000000aa"


@contextlib.contextmanager
def fake_processes(running: dict[int, str | None]) -> Iterator[dict[int, str | None]]:
    """The fleet's liveness check, answered from *running* ({pid: its start, or None
    when unknown}), so no real pid is looked at and no signal is sent. A test edits the
    dict between passes: a pid taken out has ended, a new start is another process."""
    orig_alive, orig_match = fleet._pid_alive, fleet._pid_matches_proc_start
    fleet._pid_alive = lambda pid: int(pid) in running  # type: ignore[assignment]
    fleet._pid_matches_proc_start = (  # type: ignore[assignment]
        lambda pid, start: not start or running.get(int(pid)) in (None, str(start))
    )
    try:
        yield running
    finally:
        fleet._pid_alive, fleet._pid_matches_proc_start = orig_alive, orig_match  # type: ignore[assignment]


@contextlib.contextmanager
def default_registry(root: Path) -> Iterator[Path]:
    """The default profile's registry folder, under *root*, for :func:`fleet.collect`."""
    sess = root / "sessions"
    sess.mkdir(exist_ok=True)
    prev = os.environ.get(fleet.SESSIONS_DIR_ENV)
    os.environ[fleet.SESSIONS_DIR_ENV] = str(sess)
    try:
        yield sess
    finally:
        if prev is None:
            os.environ.pop(fleet.SESSIONS_DIR_ENV, None)
        else:
            os.environ[fleet.SESSIONS_DIR_ENV] = prev


def register(sess: Path, pid: int, sid: str, start: str | None) -> None:
    record: dict[str, Any] = {"pid": pid, "sessionId": sid, "cwd": CWD, "kind": "interactive"}
    if start is not None:
        record["procStart"] = start
    (sess / f"{pid}.json").write_text(json.dumps(record), encoding="utf-8")


def burst() -> list[dict[str, Any]]:
    """Queued notices a stopped session writes while it waits: more than 16 KiB, so
    the stop is no longer in the tail a first sighting reads."""
    filler = dict(queued_notice(), content="<task-notification>" + "x" * 900 + "</task-notification>")
    return [filler] * 24


def _stop_out_of_the_tail(h: "Harness") -> None:
    after_stop = h.path.stat().st_size - len(json.dumps(stop()) + "\n")
    assert after_stop > 16 * 1024, after_stop


@contextlib.contextmanager
def counting_reads(path: Path) -> Iterator[list[int]]:
    """Bytes read from *path* in binary mode, one entry per read call."""
    reads: list[int] = []
    orig_open = Path.open

    class Counting:
        def __init__(self, inner: Any) -> None:
            self._inner = inner

        def seek(self, *a: Any) -> int:
            return self._inner.seek(*a)

        def tell(self) -> int:
            return self._inner.tell()

        def read(self, n: int = -1) -> bytes:
            chunk = self._inner.read(n)
            reads.append(len(chunk))
            return chunk

        def __enter__(self) -> "Counting":
            return self

        def __exit__(self, *exc: Any) -> Any:
            return self._inner.__exit__(*exc)

    def wrapped(self_path: Path, mode: str = "r", *a: Any, **kw: Any) -> Any:
        fh = orig_open(self_path, mode, *a, **kw)
        return Counting(fh) if self_path == path and "b" in mode else fh

    Path.open = wrapped  # type: ignore[assignment]
    try:
        yield reads
    finally:
        Path.open = orig_open  # type: ignore[assignment]


def _assert_still_stopped_after(*following: dict[str, Any]) -> None:
    with harness() as h:
        h.write(stop())
        assert h.run().get("hit_rate_limit") is True
        h.write(*following)
        got = h.run()
        assert got.get("hit_rate_limit") is True, ("a record of another kind released the stop", following, got)
        assert got.get("limit_since") == T_STOP_EPOCH, got


# --- the rule ---------------------------------------------------------------------------------


def test_a_stop_holds_past_the_old_180_second_window() -> None:
    """The stop lasted twenty minutes; the old mark described three. An hour after the
    transcript last changed, the session is still marked, with the stop's own time."""
    with harness() as h:
        h.write(stop())
        assert h.run().get("hit_rate_limit") is True
        h.age(3600)
        got = h.run(now=time.time())
        assert got.get("hit_rate_limit") is True, got
        assert got.get("limit_since") == T_STOP_EPOCH, got
        # A first sighting of a transcript last touched an hour ago sees the stop too: the
        # panel started while a session sat at its limit.
        with harness() as fresh:
            fresh.write(stop())
            fresh.age(3600)
            assert fresh.run(now=time.time()).get("hit_rate_limit") is True


def test_a_queued_notice_of_a_background_task_does_not_release_it() -> None:
    _assert_still_stopped_after(queued_notice(), queued_notice())


def test_a_scheduled_task_record_does_not_release_it() -> None:
    _assert_still_stopped_after(scheduled_task_record())


def test_a_snapshot_does_not_release_it() -> None:
    _assert_still_stopped_after(snapshot_record())


def test_hook_records_do_not_release_it() -> None:
    _assert_still_stopped_after(*hook_records())


def test_a_slash_command_and_its_caveat_do_not_release_it() -> None:
    """The person may run ``/usage`` while stopped: the session is still at its limit."""
    _assert_still_stopped_after(*caveat_and_command_records())


def test_a_tool_result_or_an_error_reply_does_not_release_it() -> None:
    _assert_still_stopped_after(tool_result_record(), error_reply())


def test_growth_the_tail_cannot_show_does_not_release_it() -> None:
    """Twenty kilobytes of queued notices push the stop out of the 16 KiB tail; the latch
    remembers it, and only a later record of the right kind releases it."""
    with harness() as h:
        h.write(stop())
        assert h.run().get("hit_rate_limit") is True
        filler = dict(queued_notice(), content="<task-notification>" + "x" * 900 + "</task-notification>")
        h.write(*([filler] * 24))
        assert h.path.stat().st_size > 20 * 1024
        got = h.run()
        assert got.get("hit_rate_limit") is True, got
        assert got.get("limit_since") == T_STOP_EPOCH, got


def test_the_persons_own_text_releases_it() -> None:
    with harness() as h:
        h.write(stop())
        assert h.run().get("hit_rate_limit") is True
        h.write(queued_notice(), persons_text())
        assert h.run() == {}, "the person came back: the mark must go"


def test_a_good_assistant_reply_releases_it() -> None:
    with harness() as h:
        h.write(credits_stop())
        got = h.run()
        assert got.get("latched_credits") is True and got.get("hit_rate_limit") is False, got
        h.write(good_reply())
        assert h.run() == {}


def test_a_second_stop_after_a_resume_has_its_own_time() -> None:
    with harness() as h:
        h.write(stop(T_STOP))
        assert h.run().get("limit_since") == T_STOP_EPOCH
        h.write(persons_text(), good_reply(), stop(T_LATER))
        got = h.run()
        assert got.get("hit_rate_limit") is True, got
        assert got.get("limit_since") == T_LATER_EPOCH, ("a new stop is a new episode", got)
    # The same within one pass's read.
    with harness() as h:
        h.write(stop(T_STOP), persons_text(), good_reply(), stop(T_LATER))
        assert h.run().get("limit_since") == T_LATER_EPOCH


def test_a_retry_that_stops_again_keeps_the_first_stops_time() -> None:
    """Without the person in between, two stops are one episode: it began at the first."""
    with harness() as h:
        h.write(stop(T_STOP))
        h.run()
        h.write(queued_notice(), stop(T_LATER))
        assert h.run().get("limit_since") == T_STOP_EPOCH


def test_a_stop_with_no_timestamp_is_marked_with_no_time() -> None:
    with harness() as h:
        h.write(stop(ts=None))
        got = h.run()
        assert got.get("hit_rate_limit") is True and got.get("limit_since") is None, got


def test_a_process_that_ends_takes_its_stop_with_it() -> None:
    """Prune keeps only live sessions. After the process ends, a process that comes back
    under the same pid and session id starts from what its transcript shows, not from the
    dead one's memory: here the stop has scrolled out of the tail, so it is not marked."""
    with harness() as h:
        h.write(stop())
        assert h.run().get("hit_rate_limit") is True
        filler = dict(queued_notice(), content="<task-notification>" + "x" * 900 + "</task-notification>")
        h.write(*([filler] * 24))
        assert h.run().get("hit_rate_limit") is True
        h.latch.prune([])
        assert len(h.latch) == 0
        assert h.run() == {}, "a pruned stop came back"


def test_collect_prunes_the_latch_to_live_sessions() -> None:
    """The memory of a session that ended does not outlive the pass that no longer sees it."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        live = Harness(root, pid=os.getpid(), sid="live-1")
        live.write(stop())
        sess = root / "sessions"
        sess.mkdir()
        (sess / f"{os.getpid()}.json").write_text(
            json.dumps({"pid": os.getpid(), "sessionId": "live-1", "cwd": CWD, "kind": "interactive"}),
            encoding="utf-8",
        )
        latch = fleet.LimitLatch()
        dead = Harness(root, pid=999_999_001, sid="dead-1", latch=latch)
        dead.write(stop())
        assert dead.run().get("hit_rate_limit") is True
        assert len(latch) == 1
        prev = os.environ.get(fleet.SESSIONS_DIR_ENV)
        os.environ[fleet.SESSIONS_DIR_ENV] = str(sess)
        try:
            # Only this test process runs; the dead pid is never probed for real.
            with fake_processes({os.getpid(): None}):
                snap = fleet.collect(backup_dir=None, active_slot=1, latch=latch)
        finally:
            if prev is None:
                os.environ.pop(fleet.SESSIONS_DIR_ENV, None)
            else:
                os.environ[fleet.SESSIONS_DIR_ENV] = prev
        assert [row.session_id for row in snap.sessions] == ["live-1"], snap.sessions
        assert snap.sessions[0].hit_rate_limit is True
        assert len(latch) == 1, "the dead session's entry was kept"


def test_limit_since_is_the_stop_records_time_not_the_status_stamp() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        h = Harness(root, pid=os.getpid(), sid="stamp-1")
        h.write(stop(T_STOP))
        sess = root / "sessions"
        sess.mkdir()
        status_ms = int((time.time() - 30) * 1000)
        (sess / f"{os.getpid()}.json").write_text(
            json.dumps(
                {
                    "pid": os.getpid(),
                    "sessionId": "stamp-1",
                    "cwd": CWD,
                    "kind": "interactive",
                    "status": "idle",
                    "statusUpdatedAt": status_ms,
                }
            ),
            encoding="utf-8",
        )
        prev = os.environ.get(fleet.SESSIONS_DIR_ENV)
        os.environ[fleet.SESSIONS_DIR_ENV] = str(sess)
        try:
            snap = fleet.collect(backup_dir=None, active_slot=1, latch=fleet.LimitLatch())
        finally:
            if prev is None:
                os.environ.pop(fleet.SESSIONS_DIR_ENV, None)
            else:
                os.environ[fleet.SESSIONS_DIR_ENV] = prev
        (row,) = snap.sessions
        assert row.hit_rate_limit is True
        assert row.status_since is not None and abs(row.status_since - status_ms / 1000) < 0.01
        assert row.limit_since == T_STOP_EPOCH, row.limit_since


def test_a_row_with_no_stop_has_no_limit_since() -> None:
    row = fleet._row_from_record(
        {"pid": 1, "sessionId": "s"},
        slot=None,
        pinned=False,
        interruption={"session_id": "s", "latched_credits": False, "hit_rate_limit": False, "limit_since": 5.0},
    )
    assert row.limit_since is None
    assert fleet.SessionRow(pid=1, cwd="/work/orbit").limit_since is None


def test_ten_thousand_sessions_leave_nothing_behind() -> None:
    """Churn: 10,000 synthetic sessions pass through in batches of 500 (500 transcripts,
    each read under 20 different pids). Each pass prunes to its batch; at the end, with
    nobody live, nothing is left."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        latch = fleet.LimitLatch()
        projects = root / "projects"
        slug = re.sub(r"[^a-zA-Z0-9-]", "-", CWD)
        (projects / slug).mkdir(parents=True)
        sids = [f"churn-{i:04d}" for i in range(500)]
        line = json.dumps(stop()) + "\n"
        for sid in sids:
            (projects / slug / f"{sid}.jsonl").write_text(line, encoding="utf-8")
        seen = 0
        for batch in range(20):
            records = [
                {"pid": 100_000 + batch * 500 + i, "sessionId": sid, "cwd": CWD, "kind": "interactive"}
                for i, sid in enumerate(sids)
            ]
            out = fleet.detect_session_interruptions(root / "sessions", [projects], records=records, latch=latch)
            assert len(out) == 500
            seen += len(records)
            # As collect prunes: the batch before this one has ended.
            batch_pids = {r["pid"] for r in records}
            latch.prune(
                ((r["pid"], r["sessionId"]) for r in records),
                running=lambda pid, _start, pids=batch_pids: pid in pids,
            )
            assert len(latch) == 500, len(latch)
        assert seen == 10_000
        latch.prune([], running=lambda _pid, _start: False)
        assert len(latch) == 0
    # The hard cap holds for a caller that never prunes.
    capped = fleet.LimitLatch(max_entries=64)
    for i in range(10_000):
        capped._put((i, "s"), fleet._LatchEntry(path="p", offset=0, seen_size=0, seen_mtime_ns=0))
    assert len(capped) == 64


def test_a_pass_reads_only_a_bounded_part_and_skips_an_unchanged_transcript() -> None:
    with harness() as h:
        filler = json.dumps(persons_text()) + "\n"
        with h.path.open("w", encoding="utf-8") as fh:
            fh.write(filler * 40_000)  # about 3 MB
            fh.write(json.dumps(stop()) + "\n")
        reads: list[int] = []
        orig_open = Path.open

        class Counting:
            def __init__(self, inner: Any) -> None:
                self._inner = inner

            def seek(self, *a: Any) -> int:
                return self._inner.seek(*a)

            def read(self, n: int = -1) -> bytes:
                chunk = self._inner.read(n)
                reads.append(len(chunk))
                return chunk

            def __enter__(self) -> "Counting":
                return self

            def __exit__(self, *exc: Any) -> Any:
                return self._inner.__exit__(*exc)

        def wrapped(self_path: Path, mode: str = "r", *a: Any, **kw: Any) -> Any:
            fh = orig_open(self_path, mode, *a, **kw)
            return Counting(fh) if self_path == h.path and "b" in mode else fh

        Path.open = wrapped  # type: ignore[assignment]
        try:
            assert h.run().get("hit_rate_limit") is True
            first = list(reads)
            assert first and max(first) <= 16 * 1024, first
            reads.clear()
            assert h.run().get("hit_rate_limit") is True
            assert reads == [], ("an unchanged transcript was read again", reads)
            h.write(*([queued_notice()] * 3000))  # far more than 256 KiB while stopped
            assert h.path.stat().st_size - 3_000_000 > 256 * 1024
            h.run()
            assert reads and max(reads) <= 256 * 1024, reads
        finally:
            Path.open = orig_open  # type: ignore[assignment]


def test_a_half_written_last_line_waits_for_the_next_pass() -> None:
    """A record being written has no newline yet: it is applied once it is whole."""
    with harness() as h:
        h.write(stop())
        assert h.run().get("hit_rate_limit") is True
        text = json.dumps(persons_text())
        with h.path.open("a", encoding="utf-8") as fh:
            fh.write(text[:20])
        assert h.run().get("hit_rate_limit") is True
        with h.path.open("a", encoding="utf-8") as fh:
            fh.write(text[20:] + "\n")
        assert h.run() == {}


def test_no_transcript_text_reaches_the_result_or_the_latch() -> None:
    canary = "LATCH_CANARY_5x9_do_not_leak"
    with harness() as h:
        h.write(stop(text=f"You've hit your limit {canary}"), dict(queued_notice(), content=canary))
        got = h.run()
        assert got.get("hit_rate_limit") is True
        assert canary not in json.dumps(got)
        assert canary not in repr(h.latch._entries)


# --- the latch forgets ended processes, not rows a pass missed (review S3) ----------------


def _collect(latch: fleet.LimitLatch, backup: Path | None = None) -> fleet.FleetSnapshot:
    return fleet.collect(backup_dir=backup, active_slot=1, latch=latch)


def test_a_record_unreadable_for_one_pass_keeps_the_held_stop() -> None:
    """A torn read of a live session's registry record loses its row for one pass, not
    its stop. Were the stop forgotten, the next pass would start again from the 16 KiB
    tail, which the queued notices have pushed the stop out of: the flag would clear
    while the person is still stopped (SPEC-CAPACITY 13.10: it holds while the process lives)."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        latch = fleet.LimitLatch()
        h = Harness(root, latch=latch)
        h.write(stop())
        with default_registry(root) as sess, fake_processes({PID: START_A}):
            register(sess, PID, SID, START_A)
            (row,) = _collect(latch).sessions
            assert row.hit_rate_limit is True
            h.write(*burst())
            _stop_out_of_the_tail(h)
            (sess / f"{PID}.json").write_text('{"pid": 42', encoding="utf-8")  # torn mid-write
            snap = _collect(latch)
            assert snap.sessions == () and any("unreadable" in note for note in snap.notes), snap
            register(sess, PID, SID, START_A)
            (row,) = _collect(latch).sessions
        assert row.hit_rate_limit is True, "one unreadable pass released a held stop"
        assert row.limit_since == T_STOP_EPOCH, row.limit_since


def test_a_pass_that_skips_the_pinned_profiles_keeps_a_pinned_sessions_stop() -> None:
    """With the account identities unreadable for one pass, the pinned profiles are not
    scanned and their rows are missing; a pinned session stopped at a limit is still
    stopped, and is shown so once the profiles are read again."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        backup = root / "backup"
        backup.mkdir()
        sequence = json.dumps({"accounts": {"2": {"email": "pat@example.com", "organizationUuid": ORG}}})
        (backup / "sequence.json").write_text(sequence, encoding="utf-8")
        profile = root / "profile-2"
        profile_sess = profile / "sessions"
        profile_sess.mkdir(parents=True)
        latch = fleet.LimitLatch()
        h = Harness(profile, latch=latch)
        h.write(stop())
        register(profile_sess, PID, SID, START_A)
        orig_dir = fleet.profile_sessions_dir
        fleet.profile_sessions_dir = (  # type: ignore[assignment]
            lambda _backup, slot, _email: profile_sess if int(slot) == 2 else None
        )
        try:
            with default_registry(root), fake_processes({PID: START_A}):
                (row,) = _collect(latch, backup).sessions
                assert row.pinned is True and row.slot == 2 and row.hit_rate_limit is True, row
                h.write(*burst())
                _stop_out_of_the_tail(h)
                (backup / "sequence.json").write_text("{", encoding="utf-8")
                snap = _collect(latch, backup)
                assert snap.pinned_scanned is False and snap.sessions == (), snap
                (backup / "sequence.json").write_text(sequence, encoding="utf-8")
                (row,) = _collect(latch, backup).sessions
        finally:
            fleet.profile_sessions_dir = orig_dir  # type: ignore[assignment]
        assert row.pinned is True and row.hit_rate_limit is True, "a skipped profile scan released a held stop"
        assert row.limit_since == T_STOP_EPOCH, row.limit_since


def test_a_process_that_ended_drops_its_stop_at_the_next_pass() -> None:
    """Its record is gone and its pid answers no more: the memory goes with it."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        latch = fleet.LimitLatch()
        h = Harness(root, latch=latch)
        h.write(stop())
        with default_registry(root) as sess, fake_processes({PID: START_A}) as running:
            register(sess, PID, SID, START_A)
            assert _collect(latch).sessions[0].hit_rate_limit is True
            assert len(latch) == 1
            (sess / f"{PID}.json").unlink()
            del running[PID]
            assert _collect(latch).sessions == ()
        assert len(latch) == 0, "an ended process kept its stop"


def test_a_pid_taken_by_another_process_drops_the_stop() -> None:
    """The record is gone and the pid is alive, but with another start: another process
    has the pid, and the ended session's stop is not kept for it."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        latch = fleet.LimitLatch()
        h = Harness(root, latch=latch)
        h.write(stop())
        with default_registry(root) as sess, fake_processes({PID: START_A}) as running:
            register(sess, PID, SID, START_A)
            assert _collect(latch).sessions[0].hit_rate_limit is True
            (sess / f"{PID}.json").unlink()
            running[PID] = START_B
            assert _collect(latch).sessions == ()
        assert len(latch) == 0, "a reused pid kept the ended process's stop"


def test_a_new_process_under_the_same_pid_and_session_reads_its_own_state() -> None:
    """The session is resumed by a new process that got the same pid: its record names
    the same session with another start. It is judged from its transcript, as on a first
    sighting, not from the ended process's stop."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        latch = fleet.LimitLatch()
        h = Harness(root, latch=latch)
        h.write(stop())
        with default_registry(root) as sess, fake_processes({PID: START_A}) as running:
            register(sess, PID, SID, START_A)
            assert _collect(latch).sessions[0].hit_rate_limit is True
            h.write(*burst())
            _stop_out_of_the_tail(h)
            running[PID] = START_B
            register(sess, PID, SID, START_B)
            (row,) = _collect(latch).sessions
        assert row.hit_rate_limit is False, "a new process inherited the ended one's stop"
        assert row.limit_since is None


# --- the owner lookup rides on what the latch read (review S7) -----------------------------


def _org_record(i: int, org: str = ORG) -> dict[str, Any]:
    return {
        "type": "assistant",
        "organizationUuid": org,
        "message": {"role": "assistant", "content": [{"type": "text", "text": "y" * 300}]},
        "n": i,
    }


def _owner_pass(h: Harness, identities: dict[int, tuple[str, str]]) -> tuple[int | None, dict[Path, Any]]:
    """What collect does for one unpinned session: the stop pass, then the owner lookup,
    sharing one tail cache."""
    record = {"pid": h.pid, "sessionId": h.sid, "cwd": CWD, "kind": "interactive"}
    tail_cache: dict[Path, tuple[bytes, int]] = {}
    fleet.detect_session_interruptions(
        h.root / "sessions", [h.projects], records=[record], tail_cache=tail_cache, latch=h.latch
    )
    slot, _shifted = fleet.detect_workspace_owner_slot(
        CWD, identities, current_slot=1, session_id=h.sid, pid=h.pid,
        projects_root=h.projects, tail_cache=tail_cache,
    )
    return slot, tail_cache


def test_the_owner_lookup_reads_nothing_for_an_unchanged_transcript_and_only_new_bytes_of_a_grown_one() -> None:
    """Every pass asks each unpinned session for its owner. Before the latch the 16 KiB
    tail it had just read answered; the latch skipped unchanged transcripts and so sent
    the lookup to a fresh 256 KiB read per session per pass. An unchanged transcript
    now costs no read at all, and a grown one only the bytes it grew by."""
    identities = {1: ("pat@example.com", ORG)}
    with harness() as h:
        with h.path.open("w", encoding="utf-8") as fh:
            for i in range(330):  # about 300 KiB, an org record every 10th
                fh.write(json.dumps(_org_record(i) if i % 10 == 0 else dict(persons_text(), n="x" * 900)) + "\n")
        assert h.path.stat().st_size > 256 * 1024
        with counting_reads(h.path) as reads:
            slot, _ = _owner_pass(h, identities)
            assert slot == 1
            assert sum(reads) <= 16 * 1024, reads
            reads.clear()
            slot, _ = _owner_pass(h, identities)
            assert slot == 1
            assert reads == [], ("an unchanged transcript was read for its owner", reads)
            grown = "".join(json.dumps(persons_text()) + "\n" for _ in range(3))
            with h.path.open("a", encoding="utf-8") as fh:
                fh.write(grown)
            slot, _ = _owner_pass(h, identities)
            assert slot == 1
            assert sum(reads) <= len(grown.encode("utf-8")), ("a grown transcript was read past its growth", reads)


def test_the_owner_answer_without_a_read_is_the_one_the_last_16_kib_gives() -> None:
    """The lookup gets no bytes now, only what the latch kept. Over random transcripts
    that grow pass by pass, with all three kinds of owner record, records that carry the
    marker but no org, and records of every size, its answer and its window must be the
    ones the transcript's last 16 KiB would give, since that decides both the owner and
    whether the lookup falls back to reading 256 KiB."""
    import random

    rng = random.Random(1307)
    orgs = [f"00000000-0000-4000-8000-0000000000{n:02d}" for n in range(4)]

    def owner_record() -> dict[str, Any]:
        kind = rng.randrange(4)
        org = rng.choice(orgs)
        if kind == 0:
            return {"type": "attachment", "attachment": {"type": "credential_org", "organizationUuid": org}}
        if kind == 1:
            return {"type": "system", "subtype": "session-owner", "organizationUuid": org}
        if kind == 2:
            return _org_record(0, org)
        return {"type": "system", "subtype": "credential_org", "note": "no org here"}

    def some_records(n: int) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for _ in range(n):
            if rng.random() < 0.3:
                out.append(owner_record())
            else:
                out.append({"type": "user", "message": {"role": "user", "content": "z" * rng.randrange(50, 3000)}})
        return out

    checked = found = 0
    for _trial in range(25):
        with harness() as h:
            h.write(*some_records(rng.randrange(0, 40)))
            for _pass in range(6):
                record = {"pid": h.pid, "sessionId": h.sid, "cwd": CWD, "kind": "interactive"}
                tail_cache: dict[Path, tuple[bytes, int]] = {}
                fleet.detect_session_interruptions(
                    h.root / "sessions", [h.projects], records=[record], tail_cache=tail_cache, latch=h.latch
                )
                size = h.path.stat().st_size
                window = max(0, size - 16 * 1024)
                with open(h.path, "rb") as fh:
                    fh.seek(window)
                    tail = fh.read()
                want = (fleet._extract_owner_org_from_tail(tail, start=window), window)
                hint = tail_cache.get(h.path)
                assert hint is not None, "the pass left the owner lookup nothing"
                got = (fleet._extract_owner_org_from_tail(hint[0], start=hint[1]), hint[1])
                assert got == want, (got, want)
                checked += 1
                found += want[0] is not None
                if rng.random() < 0.8:
                    h.write(*some_records(rng.randrange(1, 15)))
    assert checked == 150 and 0 < found < checked, (checked, found)


# ---------------------------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------------------------


def _tests() -> list[tuple[str, Any]]:
    items = [(name, obj) for name, obj in globals().items() if name.startswith("test_") and callable(obj)]
    return sorted(items, key=lambda pair: pair[1].__code__.co_firstlineno)


def _uncollected_tests(collected: list[tuple[str, Any]]) -> list[str]:
    """Test names in the SOURCE that never reached ``globals()``."""
    try:
        source = Path(__file__).read_text(encoding="utf-8")
    except OSError:  # pragma: no cover - the file is right there
        return []
    declared = re.findall(r"^def (test_\w+)", source, re.MULTILINE)
    found = {name for name, _ in collected}
    return [name for name in declared if name not in found]


def main() -> int:
    failures: list[str] = []
    tests = _tests()
    for name, func in tests:
        try:
            func()
        except Exception:
            failures.append(name)
            print(f"FAIL  {name}")
            print(traceback.format_exc().rstrip())
        else:
            print(f"pass  {name}")
    total = len(tests)
    print(f"\n{total - len(failures)} passed, {len(failures)} failed, out of {total}")
    if failures:
        print("failed: " + ", ".join(failures))
    orphans = _uncollected_tests(tests)
    if orphans:
        print(
            f"ERROR: {len(orphans)} test(s) are defined in this file but were never "
            f"collected — they sit below the `if __name__` guard: " + ", ".join(orphans)
        )
    return 1 if (failures or orphans) else 0


if __name__ == "__main__":
    raise SystemExit(main())
