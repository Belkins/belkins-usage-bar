"""The heavy-check queue reader (``cc_usage_widget.heavy_queue``, SPEC-CAPACITY 15.7's heavy checks).

What these tests hold, and why each matters:

* the reader writes nothing: the queue's folder holds the tool's own lock, and a reader that
  creates, touches, renames or deletes a file there can let two heavy checks run where one was
  allowed. The folder's listing and every file's mtime and size are the same after a read;
* not installed means not installed: until ``hq`` exists nothing under the folder is read and
  the surfaces say ``not installed``, never ``0 running``;
* the counts are the tool's: held slots (``slot-<i>`` and the over-the-limit ``slot-over-<i>``)
  whose record does not say the run ended, and ``wait-<pid>-<token>`` files; a link, a stray
  file and a name of another shape are not counted;
* only a Claude Code session id leaves a record: a canary in ``cwd``, ``cmd`` and ``label``,
  and a path put in ``session``, reach no field (the privacy rule of SPEC-CAPACITY 2.9);
* a figure that could not be read is unknown: a lane that cannot be listed makes the reading
  ``unavailable`` with no lane (drawn ``not read``), and the slot count, which the folder does
  not say, is ``None``;
* a flood of stray files cannot hide the real ones or be drawn as zero: past 4,096 names the
  lane is ``unavailable``, and the walk stops there instead of listing and sorting the flood;
* the off switch is read; the key a worker compares leaves out the time of the read;
* the record of runs gives the queue's own totals for a day (runs that took a slot, waits of a
  second or more, the longest), counts only, read from both of its files and never followed
  through a link; one that cannot be read is unknown, never zero.

Every path is a temporary folder this file makes; nothing under /private/tmp/heavy-queue or the
home folder is read or written.

Run standalone:
    CC_USAGE_WIDGET_NO_REVEAL=1 ~/.local/share/uv/tools/claude-swap/bin/python tests/test_heavy_queue.py
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import traceback
from pathlib import Path
from typing import Any

os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cc_usage_widget import heavy_queue as HQ  # noqa: E402
from cc_usage_widget.heavy_queue import QueueLane, QueueState, queue_key, queue_words, read_queue  # noqa: E402

CANARY = "ZQ9-hqcanary"
SID_A = "5e550001-0000-4000-8000-00000000000a"
SID_B = "5e550002-0000-4000-8000-00000000000b"


def _record(slot: str, session: str, *, alive: Any = True, **over: Any) -> str:
    rec = {"slot": slot, "pid": 4242, "hq_pid": 4241, "label": f"vitest {CANARY}", "since": 1796000000.0,
           "cwd": f"/work/orbit/{CANARY}", "cmd": f"npx vitest run {CANARY}", "session": session, "alive": alive}
    rec.update(over)
    return json.dumps(rec)


class _Home:
    """A temporary queue root, ``hq`` and off-switch paths, filled by the test."""

    def __init__(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="hq-test-")
        base = Path(self._tmp.name)
        self.root = base / "heavy-queue"
        self.hq = base / "bin" / "hq"
        self.off = base / "state" / "OFF"
        (base / "bin").mkdir()
        (base / "state").mkdir()

    def install(self) -> "_Home":
        self.hq.write_text("#!/bin/sh\n", encoding="utf-8")
        return self

    def put(self, lane: str, name: str, text: str = "") -> Path:
        folder = self.root / lane
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / name
        path.write_text(text, encoding="utf-8")
        return path

    def read(self) -> QueueState:
        return read_queue(root=str(self.root), hq_path=str(self.hq), off_path=str(self.off), clock=lambda: 1000.0)

    def close(self) -> None:
        self._tmp.cleanup()


def _busy(home: _Home) -> None:
    """Two runs and two waiting in ``mem`` (one over the limit, one ended), one unreadable run
    and one waiting in ``cpu``, and things that are not the tool's."""
    home.put("mem", "slot-0", _record("0", SID_A))
    home.put("mem", "slot-1", _record("1", SID_B, alive=False))
    home.put("mem", "slot-over-0", _record("over-0", SID_B))
    home.put("mem", "wait-123-abc", "")
    home.put("mem", "wait-456-d.e_f", "")
    home.put("mem", "notes.txt", _record("9", SID_A))
    home.put("mem", "slot-x", _record("x", SID_A))
    home.put("mem", "wait-nopid", "")
    target = home.put("cpu", "slot-0", "{not json")
    home.put("cpu", "wait-789-x", "")
    os.symlink(target, home.root / "cpu" / "slot-1")
    os.symlink(target, home.root / "cpu" / "wait-999-link")


def _listing(root: Path) -> list[tuple[str, int, int, bool]]:
    """Every entry under *root*: path, mtime in ns, size, and whether it is a link."""
    out: list[tuple[str, int, int, bool]] = []
    for dirpath, dirnames, filenames in os.walk(root):
        for name in sorted(dirnames + filenames):
            st = os.lstat(os.path.join(dirpath, name))
            out.append((os.path.join(dirpath, name), st.st_mtime_ns, st.st_size, os.path.islink(os.path.join(dirpath, name))))
    st = os.lstat(root)
    out.append((str(root), st.st_mtime_ns, st.st_size, False))
    return sorted(out)


# ---------------------------------------------------------------------------


def test_the_reader_writes_nothing_under_the_queue_folder() -> None:
    """The tool's lock lives in this folder: a reader that touches a file can break it. The
    listing, every mtime (folders included) and every size are the same after two reads."""
    home = _Home().install()
    try:
        _busy(home)
        before = _listing(home.root)
        home.read()
        home.read()
        after = _listing(home.root)
        assert after == before, [b for b in after if b not in before]
    finally:
        home.close()


def test_not_installed_reads_nothing_and_says_so() -> None:
    """Until ``hq`` exists the panel says ``not installed``: no lane, no count, not a zero."""
    home = _Home()
    try:
        _busy(home)
        state = home.read()
        assert state == QueueState(installed=False, off=False, unavailable="", lanes=(), read_at=1000.0), state
        assert queue_words(state) == "not installed"
        assert queue_words(None) == "not read"
    finally:
        home.close()


def test_the_counts_are_held_slots_and_wait_files_and_nothing_else() -> None:
    """``mem``: slot-0 and the over-the-limit slot run; slot-1 says its run ended; two waits.
    ``cpu``: an unreadable record still holds its slot (with no session); one wait. A stray
    file, a name of another shape and a link are not the tool's and are not counted."""
    home = _Home().install()
    try:
        _busy(home)
        state = home.read()
        assert state.installed and not state.off and state.unavailable == "", state
        assert [lane.name for lane in state.lanes] == ["mem", "cpu"], state.lanes
        mem, cpu = state.lanes
        assert (mem.running, mem.waiting, mem.sessions) == (2, 2, (SID_A, SID_B)), mem
        assert (cpu.running, cpu.waiting, cpu.sessions) == (1, 1, ()), cpu
        assert (state.running, state.waiting) == (3, 3)
        assert queue_words(state) == "3 running, 3 waiting"
        assert mem.slots is None and cpu.slots is None, "the folder does not say how many slots: never guessed"
    finally:
        home.close()


def test_a_session_id_is_kept_once_and_lowercased() -> None:
    home = _Home().install()
    try:
        home.put("mem", "slot-0", _record("0", SID_A.upper()))
        home.put("mem", "slot-1", _record("1", SID_A))
        state = home.read()
        assert state.lanes[0].sessions == (SID_A,) and state.lanes[0].running == 2, state.lanes[0]
    finally:
        home.close()


def test_no_cwd_command_label_or_path_reaches_a_field() -> None:
    """A canary in ``cwd``, ``cmd`` and ``label``, and a folder put where the session id goes,
    reach nothing the reader returns: only an id with a session id's shape leaves a record."""
    home = _Home().install()
    try:
        home.put("mem", "slot-0", _record("0", SID_A))
        home.put("mem", "slot-1", _record("1", f"/work/orbit/{CANARY}"))
        home.put("cpu", "slot-0", _record("0", f"{SID_B} {CANARY}"))
        home.put("cpu", "slot-1", _record("1", 12345))
        state = home.read()
        assert CANARY not in repr(state) and "/work" not in repr(state), repr(state)
        assert state.lanes[0].sessions == (SID_A,) and state.lanes[1].sessions == (), state.lanes
        assert (state.lanes[0].running, state.lanes[1].running) == (2, 2), "a held slot counts even with no id"
    finally:
        home.close()


def test_an_unreadable_lane_is_unknown_and_never_zero() -> None:
    """A lane that cannot be listed makes the reading unavailable, with the reason in words and
    no lane: a surface then says ``not read``, never ``0 running``. A lane folder that does
    not exist yet holds no run (the tool makes it at its first run; /private/tmp is emptied at
    every restart), which is a reading, not a failure."""
    home = _Home().install()
    try:
        state = home.read()
        assert state.unavailable == "" and [(ln.running, ln.waiting) for ln in state.lanes] == [(0, 0), (0, 0)]
        home.root.mkdir()
        (home.root / "mem").write_text("", encoding="utf-8")
        state = home.read()
        assert state.installed and state.lanes == () and state.unavailable == "the mem lane is not a folder", state
        assert queue_words(state) == "not read"
    finally:
        home.close()


def _flood(home: _Home, lane: str, n: int) -> None:
    """*n* stray files whose names sort before ``slot-`` (anyone can write in /private/tmp)."""
    folder = home.root / lane
    folder.mkdir(parents=True, exist_ok=True)
    for i in range(n):
        (folder / f"a-{i:05d}").write_bytes(b"")


def test_a_flood_of_decoys_is_not_read_as_zero_and_writes_nothing() -> None:
    """5,000 stray names that sort before ``slot-`` once pushed the real slot and wait files out
    of the first 4,096 names, and the lane said "0 running, 0 waiting" as if read. A lane past
    the cap is not counted from the part looked at: the reading is unavailable, drawn ``not
    read``, never a zero. The flood is still only read: nothing under the folder changes."""
    home = _Home().install()
    try:
        home.put("mem", "slot-0", _record("0", SID_A))
        home.put("mem", "wait-123-abc", "")
        _flood(home, "mem", 5000)
        before = _listing(home.root)
        state = home.read()
        assert state.installed and state.lanes == (), state
        assert state.unavailable == "the mem lane holds too many files to read", state.unavailable
        assert queue_words(state) == "not read", queue_words(state)
        assert _listing(home.root) == before, "the reader changed the flooded folder"
    finally:
        home.close()


def test_the_walk_stops_at_the_cap_rather_than_listing_the_whole_flood() -> None:
    """The cap is there so a flood cannot stall the worker's 10-second pass: the walk takes at
    most 4,096 names and one more (the one that shows the lane is over), never all 5,000, and
    no sort of the whole listing runs before it."""
    home = _Home().install()
    real = HQ.os.scandir
    pulled = [0]

    class _Counting:
        def __init__(self, it: Any) -> None:
            self._it = it

        def __enter__(self) -> "_Counting":
            self._it.__enter__()
            return self

        def __exit__(self, *exc: Any) -> Any:
            return self._it.__exit__(*exc)

        def __iter__(self) -> "_Counting":
            return self

        def __next__(self) -> Any:
            entry = next(self._it)
            pulled[0] += 1
            return entry

    try:
        _flood(home, "mem", 5000)
        HQ.os.scandir = lambda path: _Counting(real(path))  # type: ignore[assignment]
        state = home.read()
        assert state.unavailable == "the mem lane holds too many files to read", state
        assert pulled[0] <= 4097, f"the walk pulled {pulled[0]} names past a cap of 4096"
    finally:
        HQ.os.scandir = real  # type: ignore[assignment]
        home.close()


def test_decoys_under_the_cap_do_not_hide_the_real_files() -> None:
    """Under the cap every slot and wait file is counted whatever the strays around them are
    called: 4,000 names that sort first, a link named like a slot, and a folder named like one."""
    home = _Home().install()
    try:
        _flood(home, "mem", 4000)
        home.put("mem", "slot-0", _record("0", SID_A))
        home.put("mem", "wait-123-abc", "")
        (home.root / "mem" / "slot-2").mkdir()
        (home.root / "mem" / "wait-9-dir").mkdir()
        state = home.read()
        assert state.unavailable == "", state.unavailable
        mem = state.lanes[0]
        assert (mem.running, mem.waiting, mem.sessions) == (1, 1, (SID_A,)), mem
    finally:
        home.close()


def test_the_off_switch_is_read() -> None:
    home = _Home().install()
    try:
        home.off.write_text("", encoding="utf-8")
        state = home.read()
        assert state.installed and state.off and queue_words(state) == "off", state
    finally:
        home.close()


def test_the_key_leaves_out_the_time_of_the_read() -> None:
    """The worker publishes only when what a surface draws moved: two readings a pass apart
    that differ only in their time have one key; one more waiting run moves it."""
    lane = QueueLane("mem", None, 1, 0, (SID_A,))
    one = QueueState(True, False, "", (lane,), 10.0)
    assert queue_key(one) == queue_key(QueueState(True, False, "", (lane,), 99.0))
    assert queue_key(one) != queue_key(QueueState(True, False, "", (QueueLane("mem", None, 1, 1, (SID_A,)),), 10.0))
    assert queue_key(None) is None


def test_the_real_paths_are_the_tools_own() -> None:
    """The contract's paths, as that tool's session wrote them: a different literal here would
    read a folder the tool never writes and say ``not installed`` for ever."""
    assert HQ.QUEUE_ROOT == "/private/tmp/heavy-queue"
    assert HQ.HQ_PATH == os.path.expanduser("~/.local/bin/hq")
    assert HQ.OFF_PATH == os.path.expanduser("~/.claude/state/heavy-queue/OFF")
    assert HQ.LANES == ("mem", "cpu")
    assert HQ.RUNS_PATH == os.path.expanduser("~/.claude/state/heavy-queue/runs.jsonl")


# ---------------------------------------------------------------------------
# The record of runs (SPEC-CAPACITY 19.2: the queue's own totals)
# ---------------------------------------------------------------------------

# 2026-12-05T00:00:00Z and the next day's start, as epoch seconds.
DAY_START = 1796428800.0
DAY_END = DAY_START + 86400.0


def _run(ts: str, how: str, waited: Any, **over: Any) -> str:
    rec = {"ts": ts, "lane": "cpu", "label": f"vitest {CANARY}", "how": how, "slot": "slot-0", "waited_s": waited,
           "ran_s": 12.5, "exit": 0, "cwd": f"/work/orbit/{CANARY}", "session": SID_A, "argv0": "pnpm", "pid": 4241}
    rec.update(over)
    return json.dumps(rec)


def _runs_file(lines: list[str], rotated: list[str] | None = None) -> tuple[str, Path]:
    folder = Path(tempfile.mkdtemp(prefix="hq-runs-"))
    path = folder / "runs.jsonl"
    path.write_text("".join(line + "\n" for line in lines), encoding="utf-8")
    if rotated is not None:
        (folder / "runs.jsonl.1").write_text("".join(line + "\n" for line in rotated), encoding="utf-8")
    return str(path), folder


def test_run_totals_count_queued_runs_of_the_day_and_their_waits() -> None:
    """The totals are the queue's: runs that took a slot (``slot``, ``overflow``) and ended in the
    day. A ``lent`` run rode inside another's slot and a ``busy`` one never ran, so counting
    them would say the queue ran checks it did not. A wait is a second or more: a free slot is
    taken in a few hundredths and is no wait. A run of the day before is not today's."""
    path, folder = _runs_file(
        [
            _run("2026-12-05T08:00:00.000Z", "slot", 0.02),
            _run("2026-12-05T09:00:00.000Z", "slot", 0.99),
            _run("2026-12-05T10:00:00.000Z", "slot", 1.0),
            _run("2026-12-05T11:00:00.000Z", "overflow", 2700.5),
            _run("2026-12-05T12:00:00.000Z", "lent", 30.0),
            _run("2026-12-05T13:00:00.000Z", "busy", 40.0),
            _run("2026-12-04T23:59:59.000Z", "slot", 500.0),
            _run("2026-12-06T00:00:00.000Z", "slot", 600.0),
            "not a record",
            json.dumps(["a", "list"]),
            _run("bad time", "slot", 9.0),
        ]
    )
    try:
        got = HQ.read_runs(DAY_START, DAY_END, path)
        assert got == HQ.QueueRuns(runs=4, waits=2, longest_wait=2700.5), got
    finally:
        for item in folder.iterdir():
            item.unlink()
        folder.rmdir()


def test_run_totals_read_the_moved_aside_file_too() -> None:
    """``hq`` moves the record to ``runs.jsonl.1`` at 5 MB: a day whose first runs sit there
    would lose them if only the live file were read."""
    path, folder = _runs_file([_run("2026-12-05T20:00:00Z", "slot", 3.0)], [_run("2026-12-05T01:00:00Z", "slot", 7.0)])
    try:
        assert HQ.read_runs(DAY_START, DAY_END, path) == HQ.QueueRuns(2, 2, 7.0)
    finally:
        for item in folder.iterdir():
            item.unlink()
        folder.rmdir()


def test_run_totals_are_unknown_when_the_record_cannot_be_read_and_zero_when_none_exists() -> None:
    """No record yet means no run has ended: zero is true. A record that is there and cannot be
    read (a link planted in its place, a folder) is unknown, never zero, and a link is never
    followed to whatever it points at."""
    folder = Path(tempfile.mkdtemp(prefix="hq-runs-"))
    try:
        missing = str(folder / "runs.jsonl")
        assert HQ.read_runs(DAY_START, DAY_END, missing) == HQ.QueueRuns(0, 0, 0.0)
        target = folder / "elsewhere.jsonl"
        target.write_text(_run("2026-12-05T08:00:00Z", "slot", 5.0) + "\n", encoding="utf-8")
        os.symlink(target, folder / "runs.jsonl")
        assert HQ.read_runs(DAY_START, DAY_END, missing) is None
        (folder / "runs.jsonl").unlink()
        (folder / "runs.jsonl").mkdir()
        assert HQ.read_runs(DAY_START, DAY_END, missing) is None
    finally:
        for item in sorted(folder.rglob("*"), reverse=True):
            item.rmdir() if item.is_dir() and not item.is_symlink() else item.unlink()
        folder.rmdir()


def test_reading_the_record_writes_nothing_and_keeps_no_label_or_folder() -> None:
    """The record is the tool's, beside its lock and off switch: the reader changes no byte or
    time of it. Its totals carry counts and seconds only: the canary in ``label``, ``cwd`` and
    ``session`` reaches no field."""
    path, folder = _runs_file([_run("2026-12-05T08:00:00Z", "slot", 5.0)])
    try:
        before = _listing(folder)
        got = HQ.read_runs(DAY_START, DAY_END, path)
        assert _listing(folder) == before
        assert CANARY not in repr(got) and "orbit" not in repr(got), got
    finally:
        for item in folder.iterdir():
            item.unlink()
        folder.rmdir()


def test_a_flooded_record_is_read_from_its_end_only() -> None:
    """A record larger than the tool ever leaves is read from its last 6 MB: a pass must not
    parse a flood, and the newest runs (today's) are at the end."""
    filler = _run("2026-12-04T08:00:00Z", "slot", 5.0)
    count = (6 * 1024 * 1024) // (len(filler) + 1) + 50
    path, folder = _runs_file([filler] * count + [_run("2026-12-05T08:00:00Z", "slot", 5.0)])
    try:
        assert os.path.getsize(path) > 6 * 1024 * 1024
        assert HQ.read_runs(DAY_START, DAY_END, path) == HQ.QueueRuns(1, 1, 5.0)
        assert HQ.read_runs(DAY_START - 86400.0, DAY_START, path).runs < count
    finally:
        for item in folder.iterdir():
            item.unlink()
        folder.rmdir()


def test_a_run_without_its_wait_or_its_time_is_not_counted() -> None:
    """X13 of the wave 7 fix round: a record with no numeric ``waited_s`` or ``ran_s`` is not a
    run this reader can count. Counted, it would be a run that waited zero: a quiet queue made
    out of a record that said nothing about waiting."""
    path, folder = _runs_file(
        [
            _run("2026-12-05T08:00:00Z", "slot", 4.0),
            json.dumps({"ts": "2026-12-05T09:00:00Z", "how": "slot", "ran_s": 3.0}),
            _run("2026-12-05T10:00:00Z", "slot", None),
            _run("2026-12-05T11:00:00Z", "slot", "7"),
            _run("2026-12-05T12:00:00Z", "slot", True),
            _run("2026-12-05T13:00:00Z", "slot", float("nan")),
            _run("2026-12-05T14:00:00Z", "slot", 2.0, ran_s=None),
            _run("2026-12-05T15:00:00Z", "slot", 2.0, ran_s="12"),
            json.dumps({"ts": "2026-12-05T16:00:00Z", "how": "slot", "waited_s": 9.0}),
        ]
    )
    try:
        got = HQ.read_runs(DAY_START, DAY_END, path)
        assert got == HQ.QueueRuns(runs=1, waits=1, longest_wait=4.0), got
    finally:
        _clean_folder(folder)


def _clean_folder(folder: Path) -> None:
    for item in folder.iterdir():
        os.chmod(item, 0o600)
        item.unlink()
    folder.rmdir()


def test_the_moved_aside_file_is_not_opened_when_it_ended_before_the_window() -> None:
    """X20: ``runs.jsonl.1`` stops changing when it is moved aside, so a file last changed
    before the window holds no run that ended in it and is not opened. Shown with a file that
    cannot be read: older than the window it is skipped, newer it makes the totals unknown."""
    path, folder = _runs_file([_run("2026-12-05T20:00:00Z", "slot", 3.0)], [_run("2026-12-05T01:00:00Z", "slot", 7.0)])
    rotated = folder / "runs.jsonl.1"
    try:
        os.chmod(rotated, 0)
        os.utime(rotated, (DAY_START - 60.0, DAY_START - 60.0))
        assert HQ.read_runs(DAY_START, DAY_END, path) == HQ.QueueRuns(1, 1, 3.0)
        os.utime(rotated, (DAY_START + 60.0, DAY_START + 60.0))
        assert HQ.read_runs(DAY_START, DAY_END, path) is None, "control: a file of the window is opened"
    finally:
        _clean_folder(folder)


class _CountingJson:
    """``json`` with ``loads`` counted, so a test can see which lines were parsed."""

    def __init__(self) -> None:
        self.parsed: list[str] = []

    def loads(self, text: Any) -> Any:
        self.parsed.append(text if isinstance(text, str) else text.decode("utf-8", "replace"))
        return json.loads(text)


def test_a_line_of_another_day_is_not_parsed() -> None:
    """X20: a minute's read of a 5 MB record parsed every line though almost all are earlier
    days. A line is parsed only when its ``ts`` can fall in the window, told from its leading
    bytes (``hq`` writes ``ts`` first, measured on 5 December 2026: 902 of 902 lines); a line
    with ``ts`` elsewhere is told by the day's text anywhere in it. The window's runs are all
    still counted."""
    old = [_run(f"2026-11-{day:02d}T08:00:00Z", "slot", 5.0) for day in range(1, 29)]
    moved = json.dumps({"how": "slot", "waited_s": 2.0, "ran_s": 1.0, "ts": "2026-12-05T09:00:00Z"})
    moved_old = json.dumps({"how": "slot", "waited_s": 2.0, "ran_s": 1.0, "ts": "2026-11-30T09:00:00Z"})
    compact = '{"ts":"2026-12-05T10:00:00Z","how":"slot","waited_s":6.0,"ran_s":1.0}'
    path, folder = _runs_file(old + [moved_old, _run("2026-12-05T08:00:00Z", "slot", 4.0), moved, compact])
    counting = _CountingJson()
    saved = HQ.json
    try:
        HQ.json = counting  # type: ignore[assignment]
        got = HQ.read_runs(DAY_START, DAY_END, path)
        assert got == HQ.QueueRuns(3, 3, 6.0), got
        assert len(counting.parsed) == 3, [line[:30] for line in counting.parsed]
    finally:
        HQ.json = saved  # type: ignore[assignment]
        _clean_folder(folder)


def test_a_read_holds_less_than_one_files_bytes() -> None:
    """X20: the live and the moved-aside file are each up to 5 MB; read whole, one after the
    other, with every line split out, a minute's read peaked at about 16 MB on the worker
    (measured on a synthetic pair of 5 MB files). Read in pieces, the peak stays under one
    file's size."""
    import tracemalloc

    filler = _run("2026-12-05T08:00:00Z", "lent", 5.0)
    count = (5 * 1024 * 1024) // (len(filler) + 1)
    path, folder = _runs_file([filler] * count + [_run("2026-12-05T09:00:00Z", "slot", 2.0)], [filler] * count)
    try:
        tracemalloc.start()
        try:
            got = HQ.read_runs(DAY_START, DAY_END, path)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        assert got == HQ.QueueRuns(1, 1, 2.0), got
        assert peak < 5 * 1024 * 1024, f"peak {peak / 1e6:.1f} MB"
    finally:
        _clean_folder(folder)


# ---------------------------------------------------------------------------
# runner
# ---------------------------------------------------------------------------


def _tests() -> list[tuple[str, Any]]:
    items = [(name, obj) for name, obj in globals().items() if name.startswith("test_") and callable(obj)]
    return sorted(items, key=lambda pair: pair[1].__code__.co_firstlineno)


def _uncollected_tests(found: list[tuple[str, Any]]) -> list[str]:
    source = Path(__file__).read_text(encoding="utf-8")
    declared = re.findall(r"^def (test_\w+)\(", source, flags=re.MULTILINE)
    names = {name for name, _ in found}
    return [name for name in declared if name not in names]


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
