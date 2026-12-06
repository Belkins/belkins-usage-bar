"""Worktrees on the worker: the job's own thread, its cadence, the two moves, Finder, privacy.

``SPEC-CAPACITY.md`` sections 14.5, 14.6 and 14.9 are the design. What each test defends,
and why it matters to the person in front of the menu:

===  ====================================================================  =====================================================================
 1   a switch or a Stop never waits behind a slow worktree slice           :func:`test_a_slice_that_blocks_five_seconds_delays_no_worker_command`
 2   an unchanged reading rebuilds no menu, however many minutes pass      :func:`test_nothing_is_published_for_an_unchanged_snapshot_over_many_ticks`
 3   a first read does not rebuild the menu on every 2 s slice             :func:`test_a_partial_read_is_handed_over_at_most_every_ten_seconds`
 4   discovery every 600 s, a slice every 60 s, back to back while partial :func:`test_the_cadence_is_600_s_discovery_and_a_60_s_slice`
 5   switched off, nothing is read and nothing is drawn; on again, it reads :func:`test_switching_the_setting_off_and_on`
 6   a quit ends the engine's thread                                       :func:`test_a_quit_ends_the_job`
 7   each folder the person said yes to is moved once, the rest go on      :func:`test_each_token_reaches_the_trasher_once_and_a_refusal_does_not_stop_the_rest`
 8   Put back moves the folder back, and a refusal is told                 :func:`test_put_back_moves_the_folder_back_and_tells_a_refusal`
 9   the "Could not move" line is told once and leaves after 300 s         :func:`test_the_note_stands_300_seconds_and_the_next_move_replaces_it`
10   a malformed command is one short log line and nothing else            :func:`test_a_malformed_payload_is_one_log_line_and_nothing_else`
11   off, a trash or a put back moves nothing                              :func:`test_with_the_setting_off_the_commands_do_nothing`
12   an engine that raises is one log line, and the thread lives on        :func:`test_an_engine_that_raises_does_not_kill_the_thread`
13   a reveal resolves on the job's thread and parks for Finder, unprinted :func:`test_reveal_resolves_on_the_job_thread_and_names_no_folder`
14   no path or branch reaches a log line, the snapshot or a note          :func:`test_no_path_or_branch_reaches_a_log_line_a_snapshot_or_a_note`
15   the two settings: on by default, the root absolute or empty           :func:`test_the_two_settings`
16   a row that is never read does not spin the thread (one slice / 10 s)  :func:`test_a_partial_slice_that_reads_nothing_more_waits_ten_seconds`
17   a first read that gets further is not slowed down                     :func:`test_a_partial_slice_that_reads_more_is_followed_at_once`
18   a move asked for before the first discovery is not refused as gone    :func:`test_a_request_before_the_first_discovery_is_served_after_one`
19   rule 8 at the click reads the sessions of now                         :func:`test_the_sessions_of_now_reach_the_engine_before_a_move_and_a_slice`
20   Put back outlives a switch off and on, a new root and a dead job      :func:`test_put_back_outlives_the_job_that_moved_the_folder`
21   a size walk rebuilds the menu only for a step the menu draws          :func:`test_a_size_walk_publishes_only_a_step_the_menu_draws`
===  ====================================================================  =====================================================================

Nothing here moves a real folder. The engine is a fake in every test but 14, which makes
its own repository in a temporary folder (own git identity, no config of the person) and
whose trasher and mover are recorders that move folders inside that temporary folder only.
``CC_USAGE_WIDGET_NO_REVEAL`` is set, so no Finder window opens and the real Trash call and
mover stay unreachable. Names are synthetic (``orbit``, ``lane-a``, ``/work/orbit``).

Run one module per process::

    PY=~/.local/share/uv/tools/claude-swap/bin/python
    CC_USAGE_WIDGET_NO_REVEAL=1 $PY tests/test_worktrees_worker.py
"""

from __future__ import annotations

import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")  # never open Finder or the Trash from a test
os.environ.setdefault("CC_USAGE_WIDGET_HOME", tempfile.mkdtemp(prefix="wt-worker-test-"))
_GIT_HOME = tempfile.mkdtemp(prefix="wt-worker-gitcfg-")
os.environ.update({
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_NOSYSTEM": "1",
    "XDG_CONFIG_HOME": _GIT_HOME,
    "GIT_AUTHOR_NAME": "pat",
    "GIT_AUTHOR_EMAIL": "pat@example.com",
    "GIT_COMMITTER_NAME": "pat",
    "GIT_COMMITTER_EMAIL": "pat@example.com",
    "GIT_TERMINAL_PROMPT": "0",
})

from cc_usage_widget import app as app_mod  # noqa: E402
from cc_usage_widget import worktrees_job  # noqa: E402
from cc_usage_widget.worktrees_job import TrashAsk  # noqa: E402
from cc_usage_widget.contracts import SETTINGS_DEFAULTS, normalize_settings  # noqa: E402
from cc_usage_widget.procs import StaticTable  # noqa: E402
from cc_usage_widget.worktrees import (  # noqa: E402
    TrashedWorktree,
    Worktree,
    WorktreeEngine,
    WorktreeSnapshot,
    WorktreeVerdict,
)

CANARY = "WTW_CANARY_7Q2_do_not_leak"
T1, T2, T3 = "wt:00000000a1", "wt:00000000b2", "wt:00000000c3"
_TEMPS: list[Path] = []


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _settings(**over: Any) -> dict[str, Any]:
    return normalize_settings({**SETTINGS_DEFAULTS, **over})


def _row(token: str, name: str, state: str = "merged", **over: Any) -> Worktree:
    base: dict[str, Any] = dict(token=token, repo="orbit", name=name, maker="claude_code", state=state,
                                evidence="clean, merged into main (as of the last fetch)", changes=0, ahead=0)
    base.update(over)
    return Worktree(**base)


def _snap(*items: Worktree, read_at: float = 1000.0, partial: bool = False,
          trashed: tuple[TrashedWorktree, ...] = (), notes: tuple[str, ...] = ()) -> WorktreeSnapshot:
    return WorktreeSnapshot(read_at=read_at, ok=True, repos=1, sources=("sessions",), items=tuple(items),
                            trashed=trashed, partial=partial, notes=notes)


class _Engine:
    """A WorktreeEngine stand-in. Records every call with the thread it came on."""

    def __init__(self, *snaps: Any, block: float | None = None) -> None:
        self.snaps = list(snaps) or [_snap(_row(T1, "lane-a"))]
        self.block = block
        self.entered = threading.Event()
        self.release = threading.Event()
        self.calls: list[tuple[str, str]] = []
        self.discovered: list[tuple[tuple[str, ...], tuple[str, ...]]] = []
        self.raise_slices = 0
        self.raise_judge = False
        self.paths = {T1: "/work/orbit/.claude/worktrees/lane-a", T2: "/work/orbit/.claude/worktrees/lane-b",
                      T3: "/work/orbit/.claude/worktrees/lane-c"}
        self.names = {T1: ("orbit", "lane-a"), T2: ("orbit", "lane-b"), T3: ("orbit", "lane-c")}
        self.refused: dict[str, str] = {}
        self.places: dict[str, tuple[str, str, str]] = {}
        self.noted: list[tuple[str, str]] = []
        self.put_back: list[str] = []
        self.session_dirs: list[tuple[str, ...]] = []
        self.imported: list[tuple[Any, ...]] = []
        self.created: dict[str, float | None] = {T1: 1_764_000_001.0, T2: 1_764_000_002.0, T3: 1_764_000_003.0}

    def _rec(self, name: str) -> None:
        self.calls.append((name, threading.current_thread().name))

    def discover(self, session_dirs: Any, process_dirs: Any, **_kw: Any) -> None:
        self._rec("discover")
        self.discovered.append((tuple(session_dirs), tuple(process_dirs)))

    def read_slice(self, budget_seconds: float = 2.0) -> Any:
        self._rec("read_slice")
        if self.block is not None:
            self.entered.set()
            self.release.wait(self.block)
        if self.raise_slices > 0:
            self.raise_slices -= 1
            raise RuntimeError(f"cannot read {CANARY}/orbit")
        return self.snaps.pop(0) if len(self.snaps) > 1 else self.snaps[0]

    def judge(self, token: str) -> WorktreeVerdict:
        self._rec("judge")
        if self.raise_judge:
            raise RuntimeError(f"cannot judge {CANARY}")
        repo, name = self.names.get(token, ("", ""))
        code = self.refused.get(token, "")
        return WorktreeVerdict(token, repo, name, offered=not code, refusal=code)

    def path_of(self, token: str) -> str | None:
        self._rec("path_of")
        return self.paths.get(token)

    def created_of(self, token: str) -> float | None:
        self._rec("created_of")
        return self.created.get(token)

    def reveal_path_of(self, token: str) -> str | None:
        self._rec("reveal_path_of")
        return self.paths.get(token)

    def names_of(self, token: str) -> tuple[str, str]:
        return self.names.get(token, ("", ""))

    def note_trashed(self, token: str, landed: str) -> None:
        self.noted.append((token, landed))

    def trashed_place(self, token: str) -> tuple[str, str, str] | None:
        return self.places.get(token)

    def note_put_back(self, token: str) -> None:
        self.put_back.append(token)
        self.noted = [(t, landed) for t, landed in self.noted if t != token]

    def set_session_dirs(self, dirs: Any) -> None:
        self._rec("set_session_dirs")
        self.session_dirs.append(tuple(dirs))

    def export_trashed(self) -> tuple[Any, ...]:
        """Opaque records that hold paths, as the real engine's do."""
        self._rec("export_trashed")
        return tuple(("record", token, landed) for token, landed in self.noted)

    def import_trashed(self, records: Any) -> None:
        """Remembers them as its own, as the real engine does, so it exports them again."""
        self._rec("import_trashed")
        self.imported.append(tuple(records))
        self.noted.extend((token, landed) for _kind, token, landed in records)


def _worker(engine: Any = None, *, settings: dict[str, Any] | None = None, monitor: Any = None,
            trasher: Any = None, mover: Any = None) -> tuple[Any, list[Any], list[str]]:
    """A worker whose worktrees job builds *engine*; returns (worker, published, roots asked for)."""
    published: list[Any] = []
    roots: list[str] = []
    worker = app_mod.BackgroundWorker(
        publish=published.append,
        snapshot=app_mod.UiSnapshot(settings=settings or _settings()),
        sources=(),
        capacity=monitor,
    )
    if engine is not None:
        def factory(root: str) -> Any:
            roots.append(root)
            return engine

        worker._worktree_engine_factory = factory
        worker._worktree_process_dirs = lambda: ["/work/orbit"]
    worker._worktree_trasher = trasher
    worker._worktree_mover = mover
    return worker, published, roots


def _pump(worker: Any, until: Callable[[], bool], within: float = 3.0) -> bool:
    """Run the worker's queued commands (the job's news) on this thread until *until* holds."""
    deadline = time.monotonic() + within
    while time.monotonic() < deadline:
        if until():
            return True
        try:
            command = worker._commands.get(timeout=0.05)
        except queue.Empty:
            continue
        worker._handle_command(command)
    return until()


def _capture_log() -> tuple[list[str], Any]:
    lines: list[str] = []
    saved = app_mod._log
    app_mod._log = lambda message: lines.append(str(message))  # type: ignore[assignment]
    return lines, saved


def _shown(worker: Any) -> Any:
    return worker._snapshot.worktrees


def _same_slice(shown: Any, want: Any) -> bool:
    """``shown`` is ``want``, or ``want`` with the batch the job stamped on it (SPEC 15.4)."""
    if shown is want:
        return True
    if shown is None or want is None:
        return False
    from dataclasses import replace

    return replace(shown, last_batch=(), last_batch_tier="") == want


def _stop(worker: Any) -> None:
    job = worker._worktree_job
    worker._stop_worktree_job()
    if job is not None:
        job.stop(3.0)


class _Clock:
    def __init__(self, now: float = 0.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def _job(engine: Any, news: list[Any], clock: _Clock, logs: list[str] | None = None) -> worktrees_job.WorktreeJob:
    return worktrees_job.WorktreeJob(
        engine_factory=lambda: engine, hand_off=news.append, process_dirs=lambda: ["/work/orbit"],
        log=(logs.append if logs is not None else (lambda _m: None)), clock=clock,
    )


class _Monitor:
    def __init__(self) -> None:
        self.calls: list[bool] = []

    def refresh(self, sessions: Any = (), *, force: bool = False) -> Any:
        self.calls.append(bool(force))
        return None


# ---------------------------------------------------------------------------
# 1-6: the thread
# ---------------------------------------------------------------------------


def test_a_slice_that_blocks_five_seconds_delays_no_worker_command() -> None:
    """SPEC 14.6: a first read took 242 s of slices on the real Mac; a switch or a Stop that
    waited behind one would be a frozen panel. The slice blocks for five seconds on the job's
    thread while the worker starts the job, takes a capacity refresh and answers it."""
    engine = _Engine(block=5.0)
    monitor = _Monitor()
    worker, _published, _roots = _worker(engine, monitor=monitor)
    worker._wire_sources = lambda: None  # type: ignore[assignment]
    done: dict[str, float] = {}

    def worker_side() -> None:
        started = time.monotonic()
        worker._worktrees_sync()  # starts the job
        engine.entered.wait(2.0)
        worker.submit(app_mod._CMD_EXTERNAL_WAKE, ("capacity",))
        worker._loop_once(float("inf"), float("inf"))
        done["elapsed"] = time.monotonic() - started

    thread = threading.Thread(target=worker_side, daemon=True)
    thread.start()
    thread.join(3.0)
    stuck = thread.is_alive()
    entered = engine.entered.is_set()
    engine.release.set()
    _stop(worker)
    thread.join(6.0)
    assert not stuck, "the worker was still waiting 3 s after a refresh, behind a slice in progress"
    assert entered, "the slice never started, so nothing was proven"
    assert done.get("elapsed", 99.0) < 1.5, done
    assert monitor.calls == [True], monitor.calls
    assert {thread_name for _name, thread_name in engine.calls} == {"cc-usage-worktrees"}, engine.calls


def test_nothing_is_published_for_an_unchanged_snapshot_over_many_ticks() -> None:
    """Trap 2.8: a publish is a full menu rebuild. An hour of 60 s slices whose rows read the
    same (only the wall time and the "changed N min ago" words move) hands nothing over for a
    publish; quiet hand-offs, stored for the next publish, keep "read at" honest. A state
    that changes is one publish."""
    snaps = [_snap(_row(T1, "lane-a", state="recent", evidence=f"changed {m} min ago", age_seconds=m * 60.0),
                   read_at=1000.0 + m * 60) for m in range(1, 61)]
    snaps.append(_snap(_row(T1, "lane-a", state="changes", evidence="1 uncommitted or untracked", changes=1)))
    engine = _Engine(*snaps)
    news: list[Any] = []
    clock = _Clock(0.0)
    job = _job(engine, news, clock)
    for minute in range(60):
        clock.now = minute * 60.0
        job.step(clock.now)
    loud = [n for n in news if n.publish]
    quiet = [n for n in news if not n.publish]
    assert len(loud) == 1, f"{len(loud)} publishes in an hour of an unchanged reading"
    assert 10 <= len(quiet) <= 13, f"{len(quiet)} quiet hand-offs in an hour (one per 300 s expected)"
    clock.now = 3600.0
    job.step(clock.now)
    assert [n.publish for n in news[len(loud) + len(quiet):]] == [True], "a changed state was not published"

    # On the worker, a quiet one is stored and not published.
    worker, published, _roots = _worker(_Engine())
    worker._worktrees_sync()
    gen = worker._worktree_job.generation
    worker._worktree_job.stop(3.0)  # the thread ends; the job stays current, so its news counts
    before = len(published)
    worker._handle_command((app_mod._CMD_WORKTREE_NEWS, worktrees_job.WorktreeNews(gen, snaps[0], publish=False)))
    assert len(published) == before, "a quiet hand-off rebuilt the menu"
    assert _shown(worker) is snaps[0], "a quiet hand-off was not stored for the next publish"
    worker._handle_command((app_mod._CMD_WORKTREE_NEWS, worktrees_job.WorktreeNews(gen, snaps[-1], publish=True)))
    assert len(published) == before + 1 and published[-1].worktrees is snaps[-1]
    worker._worktree_job = None


def test_a_partial_read_is_handed_over_at_most_every_ten_seconds() -> None:
    """A first read changes a row on nearly every 2 s slice; each publish rebuilds the menu.
    Partial snapshots go at most every 10 s; a change of the offer goes at once; the complete
    one goes at once."""
    def rows_after(read: int, offered: bool) -> list[Worktree]:
        rows = []
        for j in range(31):
            if j >= read:  # not read yet
                rows.append(_row(f"wt:{j:010x}", f"lane-{j}", state="unknown", evidence="not read yet",
                                 changes=None, ahead=None))
            elif j == 0 and offered:
                rows.append(_row(f"wt:{j:010x}", f"lane-{j}", offered=True))
            else:
                rows.append(_row(f"wt:{j:010x}", f"lane-{j}", state="recent", evidence="changed 5 min ago",
                                 refusal="recent"))
        return rows

    snaps = [_snap(*rows_after(i + 1, i >= 17), partial=True) for i in range(30)]
    snaps.append(_snap(*rows_after(31, True)))
    engine = _Engine(*snaps)
    news: list[Any] = []
    clock = _Clock(0.0)
    job = _job(engine, news, clock)
    for second in range(31):
        clock.now = float(second)
        job.step(clock.now)
    assert len(news) <= 7, f"{len(news)} hand-offs for a 31 s first read"
    assert news[0].snapshot is snaps[0], "the first partial reading was held back"
    assert any(n.snapshot is snaps[17] for n in news), "a change of the offer was held back"
    assert news[-1].snapshot is snaps[-1] and not news[-1].snapshot.partial, "the complete reading was held back"


def test_the_cadence_is_600_s_discovery_and_a_60_s_slice() -> None:
    """SPEC 14.6: discovery every 10 minutes; while partial, slices back to back; complete, one
    cheap slice a minute. Literals, not the constants."""
    unread = dict(state="unknown", evidence="not read yet", changes=None, ahead=None)
    two_left = _snap(_row(T1, "lane-a", **unread), _row(T2, "lane-b", **unread), partial=True)
    one_left = _snap(_row(T1, "lane-a"), _row(T2, "lane-b", **unread), partial=True)
    done = _snap(_row(T1, "lane-a"), _row(T2, "lane-b"))
    engine = _Engine(two_left, one_left, done)
    news: list[Any] = []
    clock = _Clock(0.0)
    job = _job(engine, news, clock)
    job.set_sessions(["/work/orbit", None, ""])
    due = job.step(0.0)
    assert [c for c, _t in engine.calls if c in ("discover", "read_slice")] == ["discover", "read_slice"]
    assert engine.discovered == [(("/work/orbit",), ("/work/orbit",))]
    assert due == 0.0, f"a partial snapshot must be followed at once, next due {due}"
    assert job.step(0.5) == 0.5
    assert job.step(1.0) == 61.0, "complete: the next slice is 60 s on"
    engine.calls.clear()
    assert job.step(30.0) == 61.0 and engine.calls == [], "a step before anything is due read something"
    job.step(61.0)
    assert [c for c, _t in engine.calls if c in ("discover", "read_slice")] == ["read_slice"]
    engine.calls.clear()
    for t in range(121, 600, 60):
        job.step(float(t))
    assert [c for c, _t in engine.calls].count("discover") == 0, "discovered before 600 s"
    assert [c for c, _t in engine.calls].count("read_slice") == 8
    engine.calls.clear()
    job.step(600.0)
    assert [c for c, _t in engine.calls if c in ("discover", "read_slice")] == ["discover", "read_slice"], engine.calls


def test_switching_the_setting_off_and_on() -> None:
    """Off: the thread ends, the snapshot goes (one publish), news still on its way from the old
    job is dropped, and nothing is read. On again: a new job reads again."""
    engine = _Engine()
    worker, published, roots = _worker(engine)
    worker._snapshot = app_mod.replace(worker._snapshot, sessions=(type("Row", (), {"cwd": "/work/orbit-7c"})(),))
    worker._worktrees_sync()
    old = worker._worktree_job
    assert _pump(worker, lambda: _shown(worker) is not None), "the first reading never arrived"
    # The row carries no start, so the session goes with an unknown one (SPEC 17.6).
    assert engine.discovered[0] == ((("/work/orbit-7c", None),), ("/work/orbit",)), \
        f"the first discovery did not have the sessions' folders: {engine.discovered[0]}"
    count = len(published)
    worker._set_setting("worktrees_enabled", False)
    assert len(published) == count + 1, f"switching off cost {len(published) - count} publishes"
    assert worker._worktree_job is None
    deadline = time.monotonic() + 3.0
    while old._thread.is_alive() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert not old._thread.is_alive(), "the engine's thread was still running after the switch went off"
    assert _shown(worker) is None and published[-1].worktrees is None
    count = len(published)
    worker._handle_command((app_mod._CMD_WORKTREE_NEWS, worktrees_job.WorktreeNews(old.generation, _snap())))
    assert _shown(worker) is None and len(published) == count, "news from a stopped job was drawn"
    worker._worktrees_tick()
    assert worker._worktree_job is None, "a loop pass started a job while the switch is off"
    worker._set_setting("worktrees_enabled", True)
    new = worker._worktree_job
    assert new is not None and new.generation != old.generation and new.alive
    assert _pump(worker, lambda: _shown(worker) is not None), "on again, nothing was read"
    # The old job's last words, arriving while a new job runs, are not drawn either.
    shown = _shown(worker)
    worker._handle_command((app_mod._CMD_WORKTREE_NEWS, worktrees_job.WorktreeNews(old.generation, _snap())))
    assert _shown(worker) is shown, "news from a replaced job was drawn over the running one"
    assert roots == ["", ""], roots
    # Off by another route (settings.json edited by the CLI and read back): the next loop pass
    # stops the job and clears the field, with no settings command at all.
    running = worker._worktree_job
    worker._snapshot = app_mod.replace(worker._snapshot, settings=_settings(worktrees_enabled=False))
    worker._worktrees_tick()
    assert worker._worktree_job is None and not running.alive, "a loop pass left the job running while off"
    assert _shown(worker) is None and published[-1].worktrees is None
    _stop(worker)
    running.stop(3.0)


def test_a_quit_ends_the_job() -> None:
    """The worker's stop() is the quit path: the engine's thread goes with it."""
    worker, _published, _roots = _worker(_Engine())
    worker._worktrees_sync()
    job = worker._worktree_job
    assert job.alive
    worker.stop(3.0)
    assert not job._thread.is_alive(), "the engine's thread outlived the quit"
    assert worker._worktree_job is None


# ---------------------------------------------------------------------------
# 7-12: the commands
# ---------------------------------------------------------------------------


def _started(worker: Any) -> None:
    worker._worktrees_sync()
    assert _pump(worker, lambda: _shown(worker) is not None), "the first reading never arrived"


def test_each_token_reaches_the_trasher_once_and_a_refusal_does_not_stop_the_rest() -> None:
    """SPEC 14.5: one folder at a time, each judged again; one refused in the middle is kept
    and told, and the others still go. A token repeated in the payload is moved once. One log
    line per folder (repository, folder, outcome). Then a fresh slice, so the row moves."""
    moved: list[str] = []
    after = _snap(_row(T2, "lane-b", state="changes", changes=2))
    engine = _Engine(_snap(_row(T1, "lane-a"), _row(T2, "lane-b"), _row(T3, "lane-c")), after)
    engine.snaps = [engine.snaps[0], after]
    engine.refused[T2] = "changes"
    worker, published, _roots = _worker(engine, trasher=lambda path: moved.append(path) or f"/trash/{len(moved)}")
    lines, saved = _capture_log()
    try:
        _started(worker)
        slices = [c for c, _t in engine.calls].count("read_slice")
        worker._handle_command((app_mod._CMD_WORKTREE_TRASH, (T1, T2, T3, T1)))
        # The job stamps the batch's folders and group on what it hands over (SPEC 15.4), so the slice
        # published after the move is ``after`` with those two fields, not the same object.
        assert _pump(worker, lambda: _same_slice(_shown(worker), after)), "no fresh slice was published after the move"
    finally:
        app_mod._log = saved
        _stop(worker)
    assert moved == [engine.paths[T1], engine.paths[T3]], moved
    assert [c for c, _t in engine.calls].count("read_slice") == slices + 1
    move_lines = [line for line in lines if line.startswith("worktrees · ")]
    assert move_lines == ["worktrees · orbit · lane-a · moved", "worktrees · orbit · lane-b · refused · changes",
                          "worktrees · orbit · lane-c · moved"], move_lines
    notes = [t for t in worker._snapshot.wiring_errors if t.startswith("Could not move")]
    assert notes == ["Could not move orbit · lane-b to the Trash: It has uncommitted or untracked changes."], notes
    assert _same_slice(published[-1].worktrees, after)
    assert (published[-1].worktrees.last_batch, published[-1].worktrees.last_batch_tier) == ((T1, T2, T3), "safe")
    assert engine.noted == [(T1, "/trash/1"), (T3, "/trash/2")]


def test_one_folders_stamp_rides_the_ask_to_the_move() -> None:
    """SPEC 18.2, a single folder's Move: the ask carries the stamp of the row that was drawn
    (when its worktree was made) through the worker and the job to the move. A folder made
    under the same token since has another time: refused as changed and told, nothing moved.
    The same ask on the folder that was drawn moves it. A stamp on an ask of several tokens is
    not an ask at all: a group's folders travel with their own rule."""
    moved: list[str] = []
    engine = _Engine(_snap(_row(T1, "lane-a")))
    worker, _published, _roots = _worker(engine, trasher=lambda path: moved.append(path) or f"/trash/{len(moved)}")
    lines, saved = _capture_log()
    try:
        _started(worker)
        engine.created[T1] = 1_764_000_999.0  # a folder made since, under the same token
        worker._handle_command((app_mod._CMD_WORKTREE_TRASH, TrashAsk((T1,), ("safe",), expect_created=1_764_000_001.0)))
        assert _pump(worker, lambda: any(line.endswith("refused · changed") for line in lines)), lines
        assert moved == [], moved
        told = lambda: [t for t in worker._snapshot.wiring_errors if t.startswith("Could not move")]  # noqa: E731
        assert _pump(worker, lambda: bool(told())), "the refusal was not told"
        assert "lane-a" in told()[0], told()
        engine.created[T1] = 1_764_000_001.0  # the folder that was drawn
        worker._handle_command((app_mod._CMD_WORKTREE_TRASH, TrashAsk((T1,), ("safe",), expect_created=1_764_000_001.0)))
        assert _pump(worker, lambda: moved == [engine.paths[T1]]), moved
    finally:
        app_mod._log = saved
        _stop(worker)
    assert worktrees_job.trash_ask(TrashAsk((T1, T2), ("safe",), expect_created=1_764_000_001.0)) is None
    for bad in (True, "1764000001", float("nan"), -1.0, float("inf")):
        assert worktrees_job.trash_ask(TrashAsk((T1,), ("safe",), expect_created=bad)) is None, bad
    assert worktrees_job.trash_ask(TrashAsk((T1,), ("work",), expect_created=None)).expect_created is None


def test_put_back_moves_the_folder_back_and_tells_a_refusal() -> None:
    """Put back checks the Trash still holds it, git's registration still names the place, and
    the place is free; then moves it with the mover. One the panel never moved is refused and
    told, with "back" in the line."""
    top = Path(tempfile.mkdtemp(prefix="wtw-putback-")).resolve()
    _TEMPS.append(top)
    landed = top / "Trash" / "lane-a"
    landed.mkdir(parents=True)
    old = top / "work" / "orbit" / ".claude" / "worktrees" / "lane-a"
    old.parent.mkdir(parents=True)
    admin = top / "work" / "orbit" / ".git" / "worktrees" / "lane-a"
    admin.mkdir(parents=True)
    (admin / "gitdir").write_text(str(old / ".git") + "\n")
    engine = _Engine()
    engine.places[T1] = (str(landed), str(old), str(admin))
    moves: list[tuple[str, str]] = []
    worker, _published, _roots = _worker(engine, mover=lambda src, dst: moves.append((src, dst)))
    lines, saved = _capture_log()
    try:
        _started(worker)
        worker._handle_command((app_mod._CMD_WORKTREE_PUT_BACK, T1))
        assert _pump(worker, lambda: engine.put_back == [T1]), "the put back never happened"
        worker._handle_command((app_mod._CMD_WORKTREE_PUT_BACK, T2))
        assert _pump(worker, lambda: any(t.startswith("Could not move") for t in worker._snapshot.wiring_errors))
    finally:
        app_mod._log = saved
        _stop(worker)
    assert moves == [(str(landed), str(old))], moves
    assert "worktrees · orbit · lane-a · moved" in lines
    assert "worktrees · orbit · lane-b · refused · not_in_trash" in lines
    notes = [t for t in worker._snapshot.wiring_errors if t.startswith("Could not move")]
    assert notes == ["Could not move orbit · lane-b back: The panel did not move it to the Trash, "
                     "or no longer remembers where it went."], notes


def test_the_note_stands_300_seconds_and_the_next_move_replaces_it() -> None:
    """Told once and gone: a line about a click from an hour ago is noise. It leaves after
    300 s without a menu rebuild of its own, and the next move's answer replaces it."""
    clock = _Clock(1000.0)
    engine = _Engine()
    engine.refused[T1] = "recent"
    worker, published, _roots = _worker(engine, trasher=lambda path: "/trash/x")
    worker._worktree_monotonic = clock
    try:
        _started(worker)
        worker._handle_command((app_mod._CMD_WORKTREE_TRASH, (T1,)))
        assert _pump(worker, lambda: any(t.startswith("Could not move") for t in worker._snapshot.wiring_errors))
        clock.now = 1000.0 + 299.0
        worker._worktrees_tick()
        assert any(t.startswith("Could not move") for t in worker._snapshot.wiring_errors), "gone before 300 s"
        count = len(published)
        clock.now = 1000.0 + 301.0
        worker._worktrees_tick()
        assert not any(t.startswith("Could not move") for t in worker._snapshot.wiring_errors), "still there after 300 s"
        assert len(published) == count, "the expiry rebuilt the menu on its own"
        # A new refusal is told; then a move with nothing refused replaces it with nothing.
        worker._handle_command((app_mod._CMD_WORKTREE_TRASH, (T1,)))
        assert _pump(worker, lambda: any(t.startswith("Could not move") for t in worker._snapshot.wiring_errors))
        engine.refused.clear()
        worker._handle_command((app_mod._CMD_WORKTREE_TRASH, (T1,)))
        assert _pump(worker, lambda: not any(t.startswith("Could not move") for t in worker._snapshot.wiring_errors)), \
            "a move that went through left the old line standing"
    finally:
        _stop(worker)


def test_a_malformed_payload_is_one_log_line_and_nothing_else() -> None:
    """A payload that is not the promised shape moves nothing, reads nothing, publishes
    nothing, and says so in one short line (no payload text: it could be a path)."""
    moved: list[str] = []
    engine = _Engine()
    worker, published, _roots = _worker(engine, trasher=lambda path: moved.append(path) or "/trash/x")
    try:
        _started(worker)
        calls = list(engine.calls)
        count = len(published)
        bad = [
            (app_mod._CMD_WORKTREE_TRASH, [T1]),
            (app_mod._CMD_WORKTREE_TRASH, ()),
            (app_mod._CMD_WORKTREE_TRASH, (T1, f"/work/{CANARY}")),
            (app_mod._CMD_WORKTREE_TRASH, T1),
            (app_mod._CMD_WORKTREE_PUT_BACK, (T1,)),
            (app_mod._CMD_WORKTREE_REVEAL, 7),
            (app_mod._CMD_WORKTREE_REVEAL, "wt:XYZ"),
        ]
        for command in bad:
            lines, saved = _capture_log()
            try:
                worker._handle_command(command)
            finally:
                app_mod._log = saved
            assert len(lines) == 1 and "malformed" in lines[0], (command, lines)
            assert CANARY not in lines[0]
        time.sleep(0.3)
        assert worker._commands.empty(), "a malformed command reached the job"
        assert engine.calls == calls and moved == [] and len(published) == count
    finally:
        _stop(worker)


def test_with_the_setting_off_the_commands_do_nothing() -> None:
    """Off is off: no engine is built, nothing is judged, moved or published."""
    moved: list[Any] = []
    engine = _Engine()
    worker, published, roots = _worker(engine, settings=_settings(worktrees_enabled=False),
                                       trasher=lambda path: moved.append(path) or "/trash/x",
                                       mover=lambda src, dst: moved.append((src, dst)))
    worker._worktrees_tick()
    for command in ((app_mod._CMD_WORKTREE_TRASH, (T1,)), (app_mod._CMD_WORKTREE_PUT_BACK, T1),
                    (app_mod._CMD_WORKTREE_REVEAL, T1)):
        worker._handle_command(command)
    time.sleep(0.3)
    assert worker._worktree_job is None and roots == [] and engine.calls == [] and moved == []
    assert published == [] and worker._desktop.empty()


def test_an_engine_that_raises_does_not_kill_the_thread() -> None:
    """A failing engine is one log line per failing streak, by type only (its message carries
    a folder), and the thread keeps serving: a trash after it still runs, and a judge that
    raises is a fixed sentence told to the person, never the exception's text."""
    engine = _Engine()
    engine.raise_slices = 3
    engine.raise_judge = True
    news: list[Any] = []
    logs: list[str] = []
    clock = _Clock(0.0)
    job = _job(engine, news, clock, logs)

    def step(t: float) -> float:
        try:
            return job.step(t)
        except Exception as exc:  # the assertion, not the crash, is the test
            raise AssertionError(f"step raised into its caller: {type(exc).__name__}") from None

    for t in (0.0, 60.0, 120.0):
        step(t)
    assert logs == ["worktrees job failed: RuntimeError"], logs
    assert step(130.0) == 180.0, "a failing step must not be retried before the slow cadence"
    step(180.0)
    assert logs[-1] == "worktrees job recovered", logs
    job.handle("trash", (T1,))
    told = news[-1].told
    assert told == ("Could not move orbit · lane-a to the Trash: The panel could not check it again, "
                    "so nothing was moved.",), told
    assert not any(CANARY in line for line in logs + list(told))

    # A request whose engine call raises does not raise into the thread's loop either.
    engine.reveal_path_of = lambda token: (_ for _ in ()).throw(KeyError(f"/work/{CANARY}"))  # type: ignore[assignment]
    try:
        job.handle("reveal", T1)
    except Exception as exc:
        raise AssertionError(f"a request raised into the thread: {type(exc).__name__}") from None
    assert logs[-1] == "worktrees job failed: KeyError", logs

    # An engine that cannot even be built is tried again at the slow cadence, not in a hot loop.
    def broken() -> Any:
        raise OSError(f"no table under {CANARY}")

    failing = worktrees_job.WorktreeJob(engine_factory=broken, hand_off=news.append, process_dirs=lambda: [],
                                        log=logs.append, clock=clock)
    try:
        assert failing.step(500.0) >= 560.0, "an engine that cannot be built is retried at once"
    except AssertionError:
        raise
    except Exception as exc:
        raise AssertionError(f"step raised into its caller: {type(exc).__name__}") from None

    # The same on the real thread: it survives and answers the next request.
    engine2 = _Engine()
    engine2.raise_slices = 1
    engine2.raise_judge = True
    worker, _published, _roots = _worker(engine2, trasher=lambda path: "/trash/x")
    lines, saved = _capture_log()
    try:
        worker._worktrees_sync()
        assert _pump(worker, lambda: any("failed: RuntimeError" in line for line in lines))
        worker._handle_command((app_mod._CMD_WORKTREE_TRASH, (T1,)))
        assert _pump(worker, lambda: any(t.startswith("Could not move") for t in worker._snapshot.wiring_errors)), \
            "the thread died with the engine"
        assert worker._worktree_job.alive
    finally:
        app_mod._log = saved
        _stop(worker)


# ---------------------------------------------------------------------------
# 13-15: Finder, privacy, settings
# ---------------------------------------------------------------------------


def test_reveal_resolves_on_the_job_thread_and_names_no_folder() -> None:
    """A click on a row shows its folder in Finder (SPEC 14.8). The folder is resolved by the
    engine on ITS thread, parked for the AppKit thread, and prints as words: the reveal
    helper's own log line names no folder. A token that names nothing is one log line."""
    engine = _Engine()
    engine.paths[T1] = f"/work/{CANARY}/orbit/.claude/worktrees/lane-a"
    worker, _published, _roots = _worker(engine)
    lines, saved = _capture_log()
    try:
        _started(worker)
        worker._handle_command((app_mod._CMD_WORKTREE_REVEAL, T1))
        got: list[tuple[str, Any]] = []
        assert _pump(worker, lambda: bool(got.extend(worker.take_desktop_requests()) or got))
        worker._handle_command((app_mod._CMD_WORKTREE_REVEAL, "wt:0000000fff"))
        assert _pump(worker, lambda: any("nothing to show" in line for line in lines))
        time.sleep(0.2)
        assert worker.take_desktop_requests() == (), "an unknown token parked a reveal"
        assert len(got) == 1 and got[0][0] == app_mod._DESKTOP_REVEAL
        folder = got[0][1]
        assert str(folder) == engine.paths[T1], "Finder would be handed the wrong folder"
        assert ("reveal_path_of", "cc-usage-worktrees") in engine.calls
        assert not any(name == "reveal_path_of" and thread != "cc-usage-worktrees" for name, thread in engine.calls)
        helper_lines, helper_saved = _capture_log()
        try:
            assert app_mod._reveal_in_finder(folder) is False  # suppressed under the test switch
            # The control: the helper's line names the item by its own short name (SPEC-CAPACITY
            # 18.1), so a folder whose OWN name is the canary does print it. This capture sees the
            # helper's line, and a helper that put the path in its line would fail the check above.
            app_mod._reveal_in_finder(f"/work/elsewhere/{CANARY}")
        finally:
            app_mod._log = helper_saved
        assert CANARY in str(folder), "the canary was not in the folder handed to the helper"
        assert CANARY not in helper_lines[0], helper_lines[0]
        assert "lane-a" in helper_lines[0], ("the helper's line does not name the worktree it shows", helper_lines[0])
        assert CANARY in helper_lines[1], "the control failed: the capture would not see a canary in the helper's line"
        assert not any(CANARY in line for line in lines), lines
    finally:
        app_mod._log = saved
        _stop(worker)


def _git(cwd: Path | str, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, (args, done.stderr)
    return done.stdout


def test_no_path_or_branch_reaches_a_log_line_a_snapshot_or_a_note() -> None:
    """SPEC 14.2: what is published names a worktree by its repository's folder name, its own
    folder name and a token. A canary sits in the folder above the repository, in the folder
    that holds the worktrees, and in the branch names; the real engine reads a throwaway
    repository, a worktree is trashed and put back through recorders that move it inside the
    temporary folder, one is refused, one is revealed. No log line, published field or note
    carries the canary. The control shows the canary is there to be leaked."""
    top = Path(tempfile.mkdtemp(prefix="wtw-privacy-")).resolve()
    _TEMPS.append(top)
    main = top / CANARY / "orbit"
    main.mkdir(parents=True)
    _git(main, "init", "-q", "-b", "main")
    (main / ".gitignore").write_text("node_modules/\n.DS_Store\n")
    (main / "README.md").write_text("orbit\n")
    _git(main, "add", "-A")
    _git(main, "commit", "-q", "-m", "first")
    _git(main, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(main, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
    holder = main / ".claude" / "worktrees"
    holder.mkdir(parents=True)
    _git(main, "worktree", "add", "-q", "-b", f"lane/{CANARY}-a", str(holder / "lane-a"), "main")
    _git(main, "worktree", "add", "-q", "-b", f"lane/{CANARY}-b", str(holder / "lane-b"), "main")
    (holder / "lane-b" / "notes.txt").write_text("work in progress\n")
    trash = top / "Trash"
    trash.mkdir()

    def later() -> float:
        return time.time() + 3 * 3600.0

    built: list[WorktreeEngine] = []

    def factory(root: str) -> WorktreeEngine:
        eng = WorktreeEngine(table=StaticTable({os.getpid(): {"cwd": "/", "start_us": 1}}), clock=later,
                             codex_root=str(top / "codex"), trash_dir=str(trash), root=root)
        built.append(eng)
        return eng

    def trasher(path: str) -> str:
        landed = trash / os.path.basename(path)
        os.rename(path, landed)
        return str(landed)

    published: list[Any] = []
    worker = app_mod.BackgroundWorker(publish=published.append, snapshot=app_mod.UiSnapshot(settings=_settings()),
                                      sources=(), capacity=None)
    worker._worktree_engine_factory = factory
    # The repository is found through a process folder, not a session row: a registry session the
    # stand-in process table does not show keeps every folder under 24 hours old (SPEC 17.6), and
    # this test needs the fixture worktree offered.
    worker._worktree_process_dirs = lambda: [str(main)]
    worker._worktree_trasher = trasher
    worker._worktree_mover = lambda src, dst: os.rename(src, dst)
    lines, saved = _capture_log()
    try:
        worker._worktrees_sync()
        assert _pump(worker, lambda: _shown(worker) is not None and not _shown(worker).partial and
                     len(_shown(worker).items) == 2, within=60.0), "the real engine never finished its first read"
        rows = {w.name: w for w in _shown(worker).items}
        token_a, token_b = rows["lane-a"].token, rows["lane-b"].token
        assert rows["lane-a"].offered, (rows["lane-a"], "the fixture worktree should be offered")
        worker._handle_command((app_mod._CMD_WORKTREE_TRASH, (token_a, token_b)))
        assert _pump(worker, lambda: bool(_shown(worker).trashed), within=30.0), "lane-a never reached the Trash"
        notes = [t for t in worker._snapshot.wiring_errors if t.startswith("Could not move")]
        worker._handle_command((app_mod._CMD_WORKTREE_REVEAL, token_b))
        worker._handle_command((app_mod._CMD_WORKTREE_PUT_BACK, token_a))
        assert _pump(worker, lambda: not _shown(worker).trashed and (holder / "lane-a").is_dir(), within=30.0), \
            "lane-a was not put back"
        parked = worker.take_desktop_requests()
        # The control: the canary is really in the paths and branch names the engine holds.
        control = [built[0].path_of(token_a) or "", _git(holder / "lane-a", "branch", "--show-current")]
    finally:
        app_mod._log = saved
        _stop(worker)
    assert all(CANARY in text for text in control), control
    assert len(parked) == 1 and CANARY in str(parked[0][1]) and CANARY not in f"{parked[0][1]}{parked[0][1]!r}"
    assert any(line == "worktrees · orbit · lane-a · safe · moved" for line in lines), lines
    # lane-b holds work. The menu's bare tuple keeps SPEC 14.5's rule (each folder moves only while it is
    # still offered: clean AND merged, as its sheet said), so lane-b is refused for its changes, by the
    # same sentence as before wave 3, and never read through a tier (a safe folder need not be merged).
    assert any(line == "worktrees · orbit · lane-b · work · refused · changes" for line in lines), lines
    leaked = [line for line in lines if CANARY in line]
    assert leaked == [], leaked
    assert len(notes) == 1 and "lane-b" in notes[0] and CANARY not in notes[0], notes
    for snap in published:
        assert CANARY not in repr(snap.worktrees), "a published snapshot carries a path or a branch"
        assert not any(CANARY in t for t in snap.wiring_errors)


def test_the_two_settings() -> None:
    """worktrees_enabled is on by default; worktree_root is an absolute path read exactly as
    it was stored (a folder's name may end in a space, and a strip would name its sibling) or
    empty, never a guess, and never anything but a string. A hand-written ``~`` is the home
    folder, as in 1.5.0."""
    base = normalize_settings({})
    assert base["worktrees_enabled"] is True and base["worktree_root"] == ""
    assert normalize_settings({"worktrees_enabled": False})["worktrees_enabled"] is False
    cases = {
        "/work/../work/orbit/": "/work/../work/orbit/",
        "/work/orbit ": "/work/orbit ",
        "/work/AI Products /orbit": "/work/AI Products /orbit",
        "  /work/orbit  ": "",
        "work/orbit": "",
        "": "",
        "/work/\norbit": "",
        "/work/\x00orbit": "",
        "/" + "a" * 2000: "",
    }
    for raw, want in cases.items():
        got = normalize_settings({"worktree_root": raw})["worktree_root"]
        assert got == want, (raw, got)
    assert normalize_settings({"worktree_root": 5})["worktree_root"] == ""
    assert normalize_settings({"worktree_root": "~/orbit"})["worktree_root"] == os.path.join(
        os.path.expanduser("~"), "orbit")
    assert normalize_settings({"worktree_root": "~/orbit "})["worktree_root"] == os.path.join(
        os.path.expanduser("~"), "orbit "), "the expansion keeps a trailing space too"
    assert "worktree_roots" not in normalize_settings({"worktree_roots": "/work"}), "unknown keys are dropped"

    # A new root is a new job built with it.
    engine = _Engine()
    worker, _published, roots = _worker(engine)
    try:
        worker._worktrees_sync()
        first = worker._worktree_job
        assert _pump(worker, lambda: roots == [""])
        worker._set_setting("worktree_root", "/work")
        assert worker._worktree_job is not first and not first.alive
        assert _pump(worker, lambda: roots == ["", "/work"]), roots
    finally:
        _stop(worker)


# ---------------------------------------------------------------------------
# 16-21: review round 2 (S5, C18, C22, C21, C26)
# ---------------------------------------------------------------------------

_UNREAD = dict(state="unknown", evidence="not read yet", changes=None, ahead=None)


def _drive(job: Any, engine: Any, until: float, limit: int = 1000) -> list[float]:
    """Run the job as its thread does when no request comes: step, then wait for the time it
    returns. A time that is not later than now is a hot loop: the clock moves 1 ms. Returns
    the clock at every slice."""
    times: list[float] = []
    t = 0.0
    for _ in range(limit):
        if t >= until:
            break
        before = [c for c, _t in engine.calls].count("read_slice")
        due = job.step(t)
        if [c for c, _t in engine.calls].count("read_slice") > before:
            times.append(t)
        t = due if due > t else t + 0.001
    return times


def test_a_partial_slice_that_reads_nothing_more_waits_ten_seconds() -> None:
    """S5: a worktree whose HEAD can never be read stays "not read yet", so every snapshot
    is partial. Slices back to back over it would hold a core at full load for as long as
    that folder exists. A partial slice that read and judged no more rows than the one before
    waits 10 s for the next."""
    stuck = _snap(_row(T1, "lane-a"), _row(T2, "lane-b", **_UNREAD), partial=True)
    engine = _Engine(stuck)
    job = _job(engine, [], _Clock(0.0))
    times = _drive(job, engine, until=60.0)
    assert len(times) <= 8, f"{len(times)} slices in 60 s over a row that is never read"
    assert len(times) == 7, times  # the first two (the second shows no progress), then one per 10 s
    gaps = [round(b - a, 6) for a, b in zip(times[1:], times[2:])]
    assert gaps == [10.0] * 5, gaps


def test_a_partial_slice_that_reads_more_is_followed_at_once() -> None:
    """S5, the other half: a first read that gets further on every slice is not slowed down.
    A row read but not yet judged counts as progress too (it moved from "not read" to "not
    judged"), so the next slice comes at once."""
    snaps = [
        _snap(*[_row(f"wt:{j:010x}", f"lane-{j}", **(_UNREAD if j >= read else {"state": "recent",
                "refusal": "recent"})) for j in range(4)], partial=True)
        for read in range(4)
    ]
    # The last row is read now but not judged: same number of rows left, one step further.
    snaps.append(_snap(*[_row(f"wt:{j:010x}", f"lane-{j}", state="recent", refusal="recent") for j in range(3)],
                       _row("wt:0000000003", "lane-3"), partial=True))
    snaps.append(_snap(*[_row(f"wt:{j:010x}", f"lane-{j}", state="recent", refusal="recent") for j in range(3)],
                       _row("wt:0000000003", "lane-3", offered=True)))
    engine = _Engine(*snaps)
    job = _job(engine, [], _Clock(0.0))
    times = _drive(job, engine, until=1.0)
    assert len(times) == 6, times
    assert times[-1] < 0.01, f"a slice that made progress waited: slices at {times}"


def test_a_request_before_the_first_discovery_is_served_after_one() -> None:
    """C18: a trash queued on a job that has just started (the command started it) reaches an
    engine that has looked nowhere yet, which calls a folder that is there "gone". The job
    discovers first, once, then judges and moves."""
    engine = _Engine()
    real_judge = engine.judge

    def judge(token: str) -> WorktreeVerdict:  # the real engine knows no folder before a discovery
        if not engine.discovered:
            engine._rec("judge")
            repo, name = engine.names.get(token, ("", ""))
            return WorktreeVerdict(token, repo, name, offered=False, refusal="gone")
        return real_judge(token)

    engine.judge = judge  # type: ignore[assignment]
    moved: list[str] = []
    news: list[Any] = []
    job = worktrees_job.WorktreeJob(engine_factory=lambda: engine, hand_off=news.append,
                                    process_dirs=lambda: ["/work/orbit"], log=lambda _m: None,
                                    clock=_Clock(0.0), trasher=lambda path: moved.append(path) or "/trash/1")
    job.request("trash", (T1,))  # queued before the thread's first step
    job.start()
    try:
        deadline = time.monotonic() + 3.0
        while not any(n.told is not None for n in news) and time.monotonic() < deadline:
            time.sleep(0.02)
        job.request("trash", (T2,))
        while sum(n.told is not None for n in news) < 2 and time.monotonic() < deadline:
            time.sleep(0.02)
    finally:
        job.stop(3.0)
    names = [c for c, _t in engine.calls]
    assert "judge" in names and "discover" in names, names
    assert names.index("discover") < names.index("judge"), f"judged before any discovery: {names}"
    assert names.count("discover") == 1, f"discovered {names.count('discover')} times for two requests"
    told = [n.told for n in news if n.told is not None]
    assert told == [(), ()], told
    assert moved == [engine.paths[T1], engine.paths[T2]], moved

    # A click on a row (Finder) on a fresh job: the same, or it shows nothing.
    engine = _Engine()
    shown: list[str] = []
    job = worktrees_job.WorktreeJob(engine_factory=lambda: engine, hand_off=lambda _n: None,
                                    process_dirs=lambda: [], log=lambda _m: None, clock=_Clock(0.0),
                                    reveal=lambda folder: shown.append(str(folder)))
    job.handle("reveal", T1)
    names = [c for c, _t in engine.calls]
    assert "discover" in names and names.index("discover") < names.index("reveal_path_of"), names
    assert shown == [engine.paths[T1]], shown


def test_the_sessions_of_now_reach_the_engine_before_a_move_and_a_slice() -> None:
    """C22: rule 8 at the click reads the live sessions' folders. Discovery runs every ten
    minutes; a session that opened in a folder since then must still stop its move. So the
    job gives the engine the folders it holds now before every move and every slice."""
    engine = _Engine()
    job = _job(engine, [], _Clock(0.0))
    job.set_sessions(["/work/orbit-then"])
    job.step(0.0)
    job.set_sessions(["/work/orbit-now"])
    engine.calls.clear()
    engine.session_dirs.clear()
    job.handle("trash", (T1,))
    names = [c for c, _t in engine.calls]
    assert "judge" in names, names
    before = names[:names.index("judge")]
    assert "set_session_dirs" in before, f"the move was judged on the sessions of the last discovery: {names}"
    assert engine.session_dirs[0] == ("/work/orbit-now",), engine.session_dirs
    job.set_sessions(["/work/orbit-later"])
    engine.calls.clear()
    engine.session_dirs.clear()
    job.step(61.0)
    names = [c for c, _t in engine.calls]
    assert names == ["set_session_dirs", "read_slice"], names
    assert engine.session_dirs == [("/work/orbit-later",)], engine.session_dirs


def test_each_sessions_start_reaches_the_engine_with_its_folder() -> None:
    """SPEC 17.6 reads the session registry as well as the process table: a session sits in the
    main checkout while its agent's worktree has no process inside, and the registry's start is
    what says whether the session predates the folder. The job hands each ``(folder, start)`` on
    to discovery, to the slice and to the move as it was given; a pair with no folder is dropped,
    and a bare folder still passes (a session of unknown start)."""
    engine = _Engine()
    job = _job(engine, [], _Clock(0.0))
    job.set_sessions([("/work/orbit", 1796500000.0), ("/work/comet", 0.0), (None, 1796500000.0), ("", 5.0),
                      "/work/vega", None])
    job.step(0.0)
    sent = (("/work/orbit", 1796500000.0), ("/work/comet", 0.0), "/work/vega")
    assert engine.discovered and engine.discovered[0][0] == sent, engine.discovered
    assert engine.session_dirs and engine.session_dirs[-1] == sent, engine.session_dirs
    engine.session_dirs.clear()
    job.handle("trash", (T1,))
    assert engine.session_dirs and engine.session_dirs[0] == sent, engine.session_dirs


def test_the_worker_hands_the_job_each_fleet_rows_folder_with_its_start() -> None:
    """The panel's one hand-off of the sessions to the worktrees job carries each fleet row's
    ``started_at`` beside its ``cwd``, at the job's start and on every later tick: without the
    start, the registry's session reads as one of unknown start (SPEC 17.6)."""
    row = type("Row", (), {})
    first = row()
    first.cwd, first.started_at = "/work/orbit", 1796500000.0
    later = row()
    later.cwd, later.started_at = "/work/comet", 1796503600.0
    worker, _published, _roots = _worker(_Engine())
    worker._snapshot = app_mod.replace(worker._snapshot, sessions=(first,))
    try:
        worker._worktrees_sync()
        job = worker._worktree_job
        assert job is not None and job._sessions == (("/work/orbit", 1796500000.0),), job and job._sessions
        worker._snapshot = app_mod.replace(worker._snapshot, sessions=(first, later))
        worker._worktrees_sync()
        assert worker._worktree_job is job, "the tick replaced the job"
        assert job._sessions == (("/work/orbit", 1796500000.0), ("/work/comet", 1796503600.0)), job._sessions
    finally:
        _stop(worker)


def test_put_back_outlives_the_job_that_moved_the_folder() -> None:
    """C21: the sheet says Put back works while the panel keeps running. Where the Trash put
    each folder lived only in one job's engine, so the switch off and on, a new root or a job
    that died forgot it. The job hands the engine's records to the worker after every move and
    put back; the next job gives them to its own engine. They hold paths, so none reaches a
    published snapshot, a log line or a problem line."""
    engines: list[_Engine] = []

    def factory(root: str) -> _Engine:
        engine = _Engine()
        engines.append(engine)
        return engine

    worker, published, _roots = _worker(None, trasher=lambda path: f"/Trash/{CANARY}/{os.path.basename(path)}")
    worker._worktree_engine_factory = factory
    worker._worktree_process_dirs = lambda: ["/work/orbit"]
    top = Path(tempfile.mkdtemp(prefix="wtw-carry-")).resolve()
    _TEMPS.append(top)
    lines, saved = _capture_log()
    try:
        _started(worker)
        worker._handle_command((app_mod._CMD_WORKTREE_TRASH, (T1,)))
        assert _pump(worker, lambda: bool(worker._worktree_carry)), "the move's record never reached the worker"
        first = engines[0].export_trashed()
        assert first and CANARY in repr(first), "the control failed: the record holds no path to leak"

        worker._set_setting("worktrees_enabled", False)
        worker._set_setting("worktrees_enabled", True)
        assert _pump(worker, lambda: len(engines) == 2 and bool(engines[1].imported)), "off and on: no carry"
        assert engines[1].imported == [first], engines[1].imported

        worker._set_setting("worktree_root", "/work")
        assert _pump(worker, lambda: len(engines) == 3 and bool(engines[2].imported)), "a new root: no carry"
        assert engines[2].imported == [first], engines[2].imported

        dead = worker._worktree_job
        dead.stop(3.0)
        worker._worktrees_tick()
        assert _pump(worker, lambda: len(engines) == 4 and bool(engines[3].imported)), "a dead job: no carry"
        assert engines[3].imported == [first], engines[3].imported

        # Put back hands the records over too: once the folder is back, none is left to carry.
        landed = top / "Trash" / "lane-a"
        landed.mkdir(parents=True)
        old = top / "work" / "orbit" / ".claude" / "worktrees" / "lane-a"
        old.parent.mkdir(parents=True)
        admin = top / "work" / "orbit" / ".git" / "worktrees" / "lane-a"
        admin.mkdir(parents=True)
        (admin / "gitdir").write_text(str(old / ".git") + "\n")
        engines[3].places[T1] = (str(landed), str(old), str(admin))
        worker._worktree_mover = lambda src, dst: None
        worker._worktree_job._mover = worker._worktree_mover
        worker._handle_command((app_mod._CMD_WORKTREE_PUT_BACK, T1))
        assert _pump(worker, lambda: worker._worktree_carry == ()), "a put back did not hand the records over"
        worker._set_setting("worktrees_enabled", False)
        worker._set_setting("worktrees_enabled", True)
        assert _pump(worker, lambda: len(engines) == 5 and engines[4].imported == [()]), \
            [e.imported for e in engines]
        news = worktrees_job.WorktreeNews(1, None, carry=first)
    finally:
        app_mod._log = saved
        _stop(worker)
    assert CANARY not in repr(news), "a WorktreeNews prints its carry"
    assert not any(CANARY in line for line in lines), [line for line in lines if CANARY in line]
    for snap in published:
        assert CANARY not in repr(snap), "a published snapshot carries the Trash records"
        assert not any(CANARY in t for t in snap.wiring_errors)


def test_a_record_from_a_job_replaced_mid_move_reaches_the_job_that_runs_now() -> None:
    """A job replaced while it was still moving a folder hands its record over with an older
    generation. The folder is in the Trash all the same, so the record joins the kept ones and
    goes to the job that runs now; and a job told to stop moves nothing more."""
    engines: list[_Engine] = []

    def factory(root: str) -> _Engine:
        engine = _Engine()
        engines.append(engine)
        return engine

    worker, _published, _roots = _worker(None)
    worker._worktree_engine_factory = factory
    worker._worktree_process_dirs = lambda: ["/work/orbit"]
    try:
        _started(worker)
        old = worker._worktree_job.generation
        worker._set_setting("worktrees_enabled", False)
        worker._set_setting("worktrees_enabled", True)
        assert _pump(worker, lambda: len(engines) == 2 and bool(engines[1].imported)), "the second job never started"
        # One record in the stand-in's own shape (kind, token, where it landed): a malformed one made
        # the stand-in raise inside the adopt, logging "worktrees job failed" and skipping the publish.
        late = (("record", "wt:00000late", "/trash/late"),)
        worker._worktree_news(worktrees_job.WorktreeNews(old, None, publish=False, carry=late))
        assert worker._worktree_carry == late, worker._worktree_carry
        assert _pump(worker, lambda: late in engines[1].imported), engines[1].imported
        # The same record again changes nothing (no second adopt).
        before_n = len(engines[1].imported)
        worker._worktree_news(worktrees_job.WorktreeNews(old, None, publish=False, carry=late))
        time.sleep(0.3)
        assert worker._worktree_carry == late and len(engines[1].imported) == before_n, engines[1].imported
    finally:
        _stop(worker)
    # A job that was told to stop moves nothing more.
    engine = _Engine()
    news: list[Any] = []
    job = _job(engine, news, _Clock(0.0))
    job._stop.set()
    job.handle("trash", (T1, T2))
    assert not any(name == "judge" for name, _thread in engine.calls), engine.calls


def test_a_size_walk_publishes_only_a_step_the_menu_draws() -> None:
    """C26: the size walk adds bytes on every slice, and a publish is a full menu rebuild. A
    row drawn "at least 1.5 GB" that grows by a few megabytes draws the same words: nothing is
    published. Crossing to 1.6 GB is one publish. The offered rows' total is drawn too, so a
    total that crosses a step while each row does not is one publish as well."""
    def offered(*sizes: int) -> WorktreeSnapshot:
        rows = [_row(t, f"lane-{i}", offered=True, size_min=s, size_partial=True)
                for i, (t, s) in enumerate(zip((T1, T2), sizes))]
        return _snap(*rows)

    gib, mib = 1073741824, 1048576
    snaps = [offered(gib * 3 // 2), offered(gib * 3 // 2 + 3 * mib), offered(gib * 3 // 2 + 6 * mib),
             offered(gib * 3 // 2 + 60 * mib)]
    engine = _Engine(*snaps)
    news: list[Any] = []
    job = _job(engine, news, _Clock(0.0))
    for t in (0.0, 60.0, 120.0, 180.0):
        job.step(t)
    loud = [n.snapshot for n in news if n.publish]
    assert loud == [snaps[0], snaps[3]], f"{len(loud)} publishes for one drawn step"

    # Two rows of 1.52 GB and then 1.53 GB: each draws 1.5 GB, the total goes 3.0 to 3.1 GB.
    pair = [offered(1632087572, 1632087572), offered(1642824990, 1642824990)]
    engine = _Engine(*pair)
    news = []
    job = _job(engine, news, _Clock(0.0))
    job.step(0.0)
    job.step(60.0)
    assert [n.snapshot for n in news if n.publish] == pair, "the total the size line draws moved unseen"


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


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


def _cleanup() -> None:
    import shutil

    for top in _TEMPS:
        shutil.rmtree(top, ignore_errors=True)


def main() -> int:
    failures: list[str] = []
    tests = _tests()
    only = sys.argv[1:]
    if only:  # a name filter, so one test can be judged alone (the mutant runs)
        tests = [(name, func) for name, func in tests if any(part in name for part in only)]
    try:
        for name, func in tests:
            try:
                func()
            except Exception:
                failures.append(name)
                print(f"FAIL  {name}")
                print(traceback.format_exc().rstrip())
            else:
                print(f"pass  {name}")
    finally:
        _cleanup()
    total = len(tests)
    print(f"\n{total - len(failures)} passed, {len(failures)} failed, out of {total}")
    if failures:
        print("failed: " + ", ".join(failures))
    orphans = [] if only else _uncollected_tests(tests)
    if orphans:
        print(
            f"ERROR: {len(orphans)} test(s) are defined in this file but were never "
            f"collected — they sit below the `if __name__` guard: " + ", ".join(orphans)
        )
    return 1 if (failures or orphans) else 0


if __name__ == "__main__":
    raise SystemExit(main())
