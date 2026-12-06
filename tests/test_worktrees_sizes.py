"""Worktrees, wave 3: sizes for every row, the batch move and the worker's side (SPEC 15.4, 15.5).

What each test defends, and why it matters:

* sizes reach every row, the ``safe`` ones first, at most 2 s of walking in any 10 s, and none
  while the Mac's answer for memory is "no": a walk that competes with a Mac running out of
  memory makes it worse;
* ``worktree_sizes.json`` holds no path, no repository or folder name and no branch: the data
  home is mirrored by backups and read by support tools;
* a size is walked again when its row's key moves or after 24 hours, and a file from an earlier
  run spares the walk;
* a batch moves one folder at a time, says how far it is at most once a second, stops after the
  folder in hand when asked, and honours ``work`` only for one folder;
* the worker reads a :class:`TrashAsk` and a bare tuple of tokens, starts the job with
  ``sizes_path`` in the data home and a ``hold`` that reads the newest Capacity snapshot.

SAFETY. Repositories are made here under ``tempfile.mkdtemp``; engines are stand-ins or run on
those; the trasher records and moves nothing; no signal, no real Trash.

Run directly::

    CC_USAGE_WIDGET_NO_REVEAL=1 ~/.local/share/uv/tools/claude-swap/bin/python tests/test_worktrees_sizes.py
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import traceback
from dataclasses import replace
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")

_GIT_HOME = tempfile.mkdtemp(prefix="wts-gitcfg-")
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

from cc_usage_widget import worktrees, worktrees_job  # noqa: E402
from cc_usage_widget.procs import StaticTable  # noqa: E402
from cc_usage_widget.worktrees import (  # noqa: E402
    Worktree,
    WorktreeEngine,
    WorktreeSnapshot,
    WorktreeVerdict,
    token_for,
)
from cc_usage_widget.worktrees_job import TrashAsk, WorktreeJob, trash_ask  # noqa: E402

CANARY = "WTS_CANARY_7Q2_do_not_leak"
LATER = 3 * 3600.0
_TEMPS: list[Path] = []
T1, T2, T3, T4, T5 = (f"wt:{n:010x}" for n in range(1, 6))


def _git(cwd: Path | str, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, (args, done.stderr)
    return done.stdout


class _Clock:
    def __init__(self, now: float = 0.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


# ---------------------------------------------------------------------------
# A stand-in engine for the job
# ---------------------------------------------------------------------------


def _row(token: str, name: str, **over: Any) -> Worktree:
    base: dict[str, Any] = dict(token=token, repo="orbit", name=name, maker="claude_code", state="merged",
                                evidence="clean, merged into main (as of the last fetch)", changes=0, ahead=0,
                                tier="safe", offered=True)
    base.update(over)
    return Worktree(**base)


class _Engine:
    """Records walks with the job's clock; a verdict per token with the tier given."""

    def __init__(self, clock: _Clock, *, left: int = 3, walk_cost: float = 2.0) -> None:
        self.clock = clock
        self.left = left
        self.walk_cost = walk_cost
        self.walks: list[float] = []
        self.tiers: dict[str, str] = {}
        # Safe folders whose fresh read no longer says merged (or could not read it): still
        # ``safe`` (the tier never reads rule 5), but no longer offered.
        self.unmerged: set[str] = set()
        self.judged: list[str] = []
        self.imported: list[Any] = []
        self.on_judge: Any = None
        self.names = {t: ("orbit", f"lane-{i}") for i, t in enumerate((T1, T2, T3, T4, T5), start=1)}

    def discover(self, *_a: Any, **_k: Any) -> None:
        pass

    def set_session_dirs(self, _dirs: Any) -> None:
        pass

    def read_slice(self, _budget: float = 2.0) -> WorktreeSnapshot:
        rows = tuple(_row(t, self.names[t][1]) for t in (T1, T2, T3, T4, T5))
        return WorktreeSnapshot(read_at=1.0, ok=True, repos=1, items=rows, sizes_left=self.left)

    def walk_sizes(self, budget: float) -> int:
        self.walks.append(self.clock.now)
        self.clock.now += min(budget, self.walk_cost)
        self.left = max(0, self.left - 1)
        return self.left

    def judge(self, token: str) -> WorktreeVerdict:
        self.judged.append(token)
        if self.on_judge is not None:
            self.on_judge(token)
        tier = self.tiers.get(token, "safe")
        repo, name = self.names.get(token, ("", ""))
        offered = tier == "safe" and token not in self.unmerged
        refusal = "" if offered else ("not_merged" if tier else "locked")
        return WorktreeVerdict(token, repo, name, offered=offered, refusal=refusal, tier=tier)

    def names_of(self, token: str) -> tuple[str, str]:
        return self.names.get(token, ("", ""))

    def path_of(self, token: str) -> str:
        return f"/work/orbit/.claude/worktrees/{self.names[token][1]}"

    def note_trashed(self, token: str, landed: str) -> None:
        pass

    def export_trashed(self) -> tuple[Any, ...]:
        return ()

    def import_trashed(self, records: Any) -> None:
        pass

    def import_sizes(self, rows: Any) -> int:
        self.imported.append(rows)
        return 0

    def export_sizes(self) -> dict[str, Any]:
        return {}


def _job(engine: Any, clock: _Clock, news: list[Any], *, hold: Any = None, trasher: Any = None,
         sizes_path: str | None = None, logs: list[str] | None = None) -> WorktreeJob:
    return WorktreeJob(engine_factory=lambda: engine, hand_off=news.append, process_dirs=lambda: [],
                       log=(logs.append if logs is not None else (lambda _m: None)), clock=clock, hold=hold,
                       trasher=trasher, sizes_path=sizes_path)


# ---------------------------------------------------------------------------
# Pacing and the hold
# ---------------------------------------------------------------------------


def test_at_most_two_seconds_of_walking_in_any_ten_seconds() -> None:
    """15.5: a size walk is the panel's own load; it must leave the Mac to the person's work."""
    clock = _Clock(0.0)
    engine = _Engine(clock, left=100, walk_cost=2.0)
    job = _job(engine, clock, [])
    t = 0.0
    while t < 60.0:
        clock.now = max(clock.now, t)
        due = job.step(clock.now)
        t = max(due, clock.now + 0.5)
    starts = engine.walks
    assert len(starts) >= 5, starts
    gaps = [b - a for a, b in zip(starts, starts[1:])]
    assert min(gaps) >= 10.0, gaps
    # A walk that ends early (0.1 s) still waits for its 10 s from the start.
    clock = _Clock(0.0)
    quick = _Engine(clock, left=100, walk_cost=0.1)
    job = _job(quick, clock, [])
    t = 0.0
    while t < 60.0:
        clock.now = max(clock.now, t)
        t = max(job.step(clock.now), clock.now + 0.5)
    gaps = [b - a for a, b in zip(quick.walks, quick.walks[1:])]
    assert len(gaps) >= 4 and min(gaps) >= 10.0, gaps
    # A walk that overran its budget (3 s) still leaves at least 8 s before the next one.
    clock = _Clock(0.0)
    slow = _Engine(clock, left=100, walk_cost=3.0)
    slow.walk_sizes = lambda budget: (slow.walks.append(clock.now), setattr(clock, "now", clock.now + 3.0), 50)[2]  # type: ignore[method-assign]
    job = _job(slow, clock, [])
    t = 0.0
    while t < 60.0:
        clock.now = max(clock.now, t)
        t = max(job.step(clock.now), clock.now + 0.5)
    gaps = [b - a for a, b in zip(slow.walks, slow.walks[1:])]
    assert gaps and min(gaps) >= 11.0, gaps


def test_no_size_is_walked_while_the_mac_says_no_for_memory() -> None:
    """A hold that is true, or that fails, walks nothing; slices go on. Once it clears, walks resume."""
    clock = _Clock(0.0)
    engine = _Engine(clock, left=5)
    held = [True]
    job = _job(engine, clock, [], hold=lambda: held[0])
    for t in range(0, 300, 10):
        clock.now = float(t)
        job.step(clock.now)
    assert engine.walks == [], engine.walks
    broken = _job(_Engine(clock, left=5), clock, [], hold=lambda: 1 / 0)
    broken.step(clock.now)
    assert broken._engine.walks == []  # noqa: SLF001
    held[0] = False
    clock.now = 400.0
    job.step(clock.now)
    assert engine.walks == [400.0], engine.walks


def test_slices_come_every_ten_seconds_while_sizes_are_left_and_slowly_after() -> None:
    clock = _Clock(0.0)
    engine = _Engine(clock, left=2, walk_cost=0.1)
    job = _job(engine, clock, [])
    due = job.step(0.0)
    assert due <= 10.0, due
    clock.now = due
    due = job.step(due)  # the second walk: none left after it
    assert len(engine.walks) == 2 and engine.left == 0, engine.walks
    assert due - clock.now >= worktrees_job.SLICE_SECONDS - 1.0, due


# ---------------------------------------------------------------------------
# The size file, on a real engine over a throwaway repository
# ---------------------------------------------------------------------------


def _canary_repo() -> tuple[Path, Path, Path]:
    """A repository whose path, folder name and branch carry the canary; two worktrees."""
    top = Path(tempfile.mkdtemp(prefix="wts-")).resolve()
    _TEMPS.append(top)
    main = top / f"home-{CANARY}" / f"repo-{CANARY}"
    main.mkdir(parents=True)
    _git(main, "init", "-q", "-b", "main")
    (main / ".gitignore").write_text("node_modules/\n")
    (main / "README.md").write_text("orbit\n")
    _git(main, "add", "-A")
    _git(main, "commit", "-q", "-m", "first")
    _git(main, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(main, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
    a = main / ".claude" / "worktrees" / f"lane-{CANARY}"
    a.parent.mkdir(parents=True)
    _git(main, "worktree", "add", "-q", "-b", f"feat/{CANARY}", str(a), "main")
    (a / "node_modules").mkdir()
    (a / "node_modules" / "x.bin").write_bytes(os.urandom(40_000))
    b = main / ".worktrees" / "plain"
    b.parent.mkdir(parents=True)
    _git(main, "worktree", "add", "-q", "-b", "lane-b", str(b), "main")
    return top, main, a


def _engine(top: Path, main: Path, now: list[float]) -> WorktreeEngine:
    eng = WorktreeEngine(table=StaticTable({os.getpid(): {"cwd": "/", "start_us": 1}}), clock=lambda: now[0],
                         codex_root=str(top / "codex"), trash_dir=str(top))
    eng.discover([str(main)], [])
    return eng


def test_the_size_file_holds_no_path_no_name_and_no_branch_and_spares_the_next_walk() -> None:
    top, main, _a = _canary_repo()
    path = top / "home" / "worktree_sizes.json"
    path.parent.mkdir()
    now = [time.time() + LATER]
    clock = _Clock(0.0)
    eng = _engine(top, main, now)
    job = _job(eng, clock, [], sizes_path=str(path))
    job.set_sessions([str(main)])  # the job discovers again, from the sessions it is given
    for t in range(0, 200, 10):
        clock.now = float(t)
        job.step(clock.now)
        if path.exists():
            break
    job._save_sizes(eng, clock.now, force=True)  # noqa: SLF001 - the write at the job's end
    text = path.read_text(encoding="utf-8")
    data = json.loads(text)
    assert data["schema"] == "cc-usage.worktree-sizes/1" and len(data["rows"]) == 2, data
    for needle in (CANARY, str(top), "lane-", "orbit", "plain", "feat/", "worktrees"):
        assert needle not in text, needle
    for token, row in data["rows"].items():
        assert re.fullmatch(r"wt:[0-9a-f]{10}", token) and set(row) == {"key", "bytes", "entries", "at"}, row
    assert stat.S_IMODE(path.stat().st_mode) == 0o600, oct(path.stat().st_mode)
    # The next run reads it: nothing is due, so nothing is walked.
    fresh = _engine(top, main, now)
    job2 = _job(fresh, _Clock(0.0), [], sizes_path=str(path))
    job2._ensure_engine()  # noqa: SLF001
    assert fresh.read_slice(1000.0).sizes_left == 0
    # Control: without the file both rows are due.
    assert _engine(top, main, now).read_slice(1000.0).sizes_left == 2


def test_a_size_is_walked_again_when_its_key_moves_or_after_24_hours() -> None:
    top, main, a = _canary_repo()
    now = [time.time() + LATER]
    eng = _engine(top, main, now)
    for _ in range(20):
        if eng.walk_sizes(100.0) == 0:
            break
    assert eng.read_slice(1000.0).sizes_left == 0
    now[0] += 86400.0 - 60.0
    assert eng.read_slice(1000.0).sizes_left == 0, "due again before 24 hours"
    now[0] += 120.0
    assert eng.read_slice(1000.0).sizes_left == 2, "not due again after 24 hours"
    for _ in range(20):
        if eng.walk_sizes(100.0) == 0:
            break
    (a / "README.md").write_text("orbit, moved\n")
    _git(a, "commit", "-q", "-am", "moved")
    snap = eng.read_slice(1000.0)
    assert snap.sizes_left == 1, snap.sizes_left
    row = [w for w in snap.items if w.name == a.name][0]
    assert row.size_min is not None and row.size_partial, row  # the old figure, marked partial


def test_a_row_with_a_folder_that_could_not_be_listed_has_no_size_never_a_part_or_zero() -> None:
    """A finished walk that met a listing it could not read measured part of the folder or none
    of it. The row's size is then unknown: a part drawn as the whole would total its group as
    exact, and a folder nobody could list would read 0. The row beside it, read whole, keeps
    its figure (the control)."""
    top, main, a = _canary_repo()
    now = [time.time() + LATER]
    eng = _engine(top, main, now)
    real_scandir = os.scandir
    blocked = str(a / "node_modules")

    def scandir(path: Any = ".") -> Any:
        if str(path) == blocked:
            raise PermissionError(13, "Permission denied")
        return real_scandir(path)

    os.scandir = scandir  # type: ignore[assignment]
    try:
        for _ in range(20):
            if eng.walk_sizes(100.0) == 0:
                break
    finally:
        os.scandir = real_scandir  # type: ignore[assignment]
    snap = eng.read_slice(1000.0)
    assert snap.sizes_left == 0, snap.sizes_left
    rows = {w.name: w for w in snap.items}
    assert rows[a.name].size_min is None, rows[a.name]
    assert rows["plain"].size_min is not None and rows["plain"].size_min > 0, rows["plain"]


def test_walk_sizes_walks_only_the_rows_asked_for_and_counts_without_a_second_pass() -> None:
    """``bswap worktrees trash --tier`` sizes only the group it lists; the other rows stay due.
    The count a walk returns comes from the queue it started with: a second pass over every row
    after the budget is spent (a HEAD read, two stats and a hash each) is work nobody uses."""
    top, main, a = _canary_repo()
    now = [time.time() + LATER]
    eng = _engine(top, main, now)
    rows = {w.name: w for w in eng.read_slice(1000.0).items}
    assert len(rows) == 2 and rows[a.name].size_min is None, rows
    passes: list[Any] = []
    real = eng._size_queue  # noqa: SLF001

    def counting(now_: float, only: Any = None) -> list[str]:
        passes.append(only)
        return real(now_, only)

    eng._size_queue = counting  # type: ignore[method-assign]  # noqa: SLF001
    assert eng.walk_sizes(100.0, tokens=[rows[a.name].token]) == 0
    assert len(passes) == 1, ("one pass over the rows per walk", passes)
    snap = eng.read_slice(1000.0)
    sized = {w.name: w.size_min for w in snap.items}
    assert sized[a.name] is not None and sized["plain"] is None and snap.sizes_left == 1, (sized, snap.sizes_left)
    del passes[:]
    assert eng.walk_sizes(0.0) == 1 and len(passes) == 1, passes  # nothing walked: what is due, counted once


def test_a_broken_size_file_is_one_log_line_and_every_size_is_walked_again() -> None:
    top = Path(tempfile.mkdtemp(prefix="wts-bad-")).resolve()
    _TEMPS.append(top)
    clock = _Clock(0.0)
    for body in ("{not json", json.dumps({"schema": "other/1", "rows": {}}), json.dumps([1, 2])):
        path = top / "worktree_sizes.json"
        path.write_text(body)
        engine = _Engine(clock)
        logs: list[str] = []
        _job(engine, clock, [], sizes_path=str(path), logs=logs)._ensure_engine()  # noqa: SLF001
        assert engine.imported == [] and len(logs) == 1 and "size file" in logs[0], (body, logs)
        assert str(top) not in logs[0]
    eng = WorktreeEngine(table=StaticTable({}), codex_root=str(top), trash_dir=str(top))
    good = {"key": "0123456789abcdef", "bytes": 10, "entries": 1, "at": 5.0}
    rows = {T1: good, T2: {**good, "bytes": -1}, T3: {**good, "key": "x"}, "nope": good, T4: {**good, "at": "x"},
            T5: {**good, "bytes": None}}
    assert eng.import_sizes(rows) == 2 and eng.import_sizes("junk") == 0
    assert set(eng.export_sizes()) == {T1, T5}, eng.export_sizes()


# ---------------------------------------------------------------------------
# The batch move
# ---------------------------------------------------------------------------


def test_trash_ask_reads_a_bare_tuple_as_the_rule_of_14_5_and_work_only_for_one_token() -> None:
    """A bare tuple is the menu's "move what may go": its sheet told the person each folder is
    clean AND merged, so it keeps SPEC 14.5's rule (``allow=None``: offered only), never a tier.
    Only an explicit ask carries tiers, and its default stays ``safe``."""
    assert trash_ask((T1, T2, T1)) == TrashAsk((T1, T2), None)
    assert TrashAsk((T1,)).allow == ("safe",)
    assert trash_ask(TrashAsk((T1,), ("work", "safe"))) == TrashAsk((T1,), ("safe", "work"))
    assert trash_ask(TrashAsk((T1, T2), ("work", "yours"))) == TrashAsk((T1, T2), ("yours",))
    for bad in (TrashAsk((T1, T2), ("work",)), TrashAsk((), ("safe",)), TrashAsk((T1,), ("kept",)),
                TrashAsk((T1,), ()), [T1], T1, (), (T1, 7), None):
        assert trash_ask(bad) is None, bad


def test_work_is_honoured_for_one_folder_and_never_for_a_batch() -> None:
    clock = _Clock(0.0)
    engine = _Engine(clock)
    engine.tiers = {T1: "work", T2: "work"}
    moved: list[str] = []
    news: list[Any] = []
    job = _job(engine, clock, news, trasher=lambda p: moved.append(p) or "/trash/x")
    job.request("trash", TrashAsk((T1, T2), ("work",)))
    job.handle(*job._requests.get_nowait())  # noqa: SLF001
    assert moved == [] and engine.judged == [], (moved, engine.judged)
    job.request("trash", TrashAsk((T1,), ("work",)))
    job.handle(*job._requests.get_nowait())  # noqa: SLF001
    assert moved == [engine.path_of(T1)], moved
    job.request("trash", TrashAsk((T2, T3), ("safe",)))
    job.handle(*job._requests.get_nowait())  # noqa: SLF001
    assert moved == [engine.path_of(T1), engine.path_of(T3)], moved  # T2 holds work: tier_changed


def test_a_bare_tuple_moves_only_what_is_still_offered() -> None:
    """The menu's batch shows a sheet that says each folder is "clean, merged into the default
    branch as last fetched". A ``safe`` folder need not be merged (the tier never reads rule 5),
    so a folder whose fresh read no longer says merged must stay, with the not-merged sentence,
    and a folder that now holds work stays with its own reason, not as "changed group"."""
    clock = _Clock(0.0)
    engine = _Engine(clock)
    engine.unmerged = {T2}
    engine.tiers = {T3: "work"}
    moved: list[str] = []
    logs: list[str] = []
    job = _job(engine, clock, [], logs=logs, trasher=lambda p: moved.append(p) or "/trash/x")
    job.request("trash", (T1, T2, T3))
    job.handle(*job._requests.get_nowait())  # noqa: SLF001
    assert moved == [engine.path_of(T1)], moved
    assert any(line.endswith("lane-2 · safe · refused · not_merged") for line in logs), logs
    assert not any("tier_changed" in line for line in logs), logs
    # The same folder asked for by its group (an explicit ask) goes: that sheet said "safe", not "merged".
    job.request("trash", TrashAsk((T2,), ("safe",)))
    job.handle(*job._requests.get_nowait())  # noqa: SLF001
    assert moved == [engine.path_of(T1), engine.path_of(T2)], moved


def test_a_batch_says_how_far_it_is_at_most_once_a_second() -> None:
    clock = _Clock(0.0)
    engine = _Engine(clock)
    engine.on_judge = lambda _t: setattr(clock, "now", clock.now + 0.4)
    news: list[Any] = []
    job = _job(engine, clock, news, trasher=lambda p: "/trash/x")
    job.step(0.0)  # a first snapshot in hand
    before = len(news)
    job.handle("trash", (T1, T2, T3, T4, T5))
    progress = [n for n in news[before:] if n.snapshot is not None and n.snapshot.moving is not None]
    assert progress[0].snapshot.moving == (0, 5), [n.snapshot.moving for n in progress]
    assert 2 <= len(progress) <= 3, [n.snapshot.moving for n in progress]
    assert all(b.snapshot.moving[0] > a.snapshot.moving[0] for a, b in zip(progress, progress[1:]))
    assert news[-1].snapshot.moving is None and news[-1].told == (), news[-1]


def test_a_batch_publishes_its_group_while_it_moves_and_its_folders_after() -> None:
    """The group a batch moves (SPEC 15.4) is in the data, so every surface draws the progress and
    Moved N under the same group: a view that remembered the group on the click drew a declined
    ask's group under a batch started elsewhere (review of 5 Dec 2026, SHOULD 1 and 4). The tokens
    stay on every later snapshot, also after the next slice."""
    from cc_usage_widget.worktrees_job import TrashAsk, batch_tier

    assert (batch_tier(None), batch_tier(("local",)), batch_tier(("safe", "yours"))) == ("safe", "local", "")
    clock = _Clock(0.0)
    engine = _Engine(clock)
    engine.on_judge = lambda _t: setattr(clock, "now", clock.now + 0.4)
    news: list[Any] = []
    job = _job(engine, clock, news, trasher=lambda p: "/trash/x")
    job.step(0.0)
    before = len(news)
    job.handle("trash", TrashAsk((T1, T2, T3), allow=("yours",)))
    moving = [n.snapshot for n in news[before:] if n.snapshot is not None and n.snapshot.moving is not None]
    assert moving and all(s.moving_tier == "yours" for s in moving), [(s.moving, s.moving_tier) for s in moving]
    after = news[-1].snapshot
    assert (after.last_batch, after.last_batch_tier, after.moving_tier) == ((T1, T2, T3), "yours", ""), after
    clock.now += 30.0
    job.step(clock.now)
    later = [n.snapshot for n in news if n.snapshot is not None][-1]
    assert (later.last_batch, later.last_batch_tier) == ((T1, T2, T3), "yours"), "the batch must outlive a slice"
    job.handle("trash", (T4, T5))
    assert news[-1].snapshot.last_batch_tier == "safe", "a bare tuple keeps 14.5's rule: offered folders, all safe"


def test_after_a_batch_an_unchanged_slice_is_not_published_again() -> None:
    """The job compares the slice it would hand over, with the last batch stamped on it. Keyed
    raw, every slice after a batch differed from the stamped one handed before and each was
    published, rebuilding every Mac page every minute (the re-read of 5 Dec 2026)."""
    from cc_usage_widget.worktrees_job import TrashAsk

    clock = _Clock(0.0)
    engine = _Engine(clock, left=0)  # no size left to walk: every later slice is the same
    news: list[Any] = []
    job = _job(engine, clock, news, trasher=lambda p: "/trash/x")
    job.step(0.0)
    job.handle("trash", TrashAsk((T1, T2), allow=("safe",)))
    after_batch = len(news)
    for k in range(1, 5):
        clock.now = 61.0 * k + 200.0
        job.step(clock.now)
    published = [n for n in news[after_batch:] if n.publish]
    assert not published, [(n.publish, getattr(n.snapshot, "last_batch", None)) for n in news[after_batch:]]


def test_trash_stop_ends_a_batch_after_the_folder_in_hand() -> None:
    clock = _Clock(0.0)
    engine = _Engine(clock)
    moved: list[str] = []
    logs: list[str] = []
    news: list[Any] = []
    job = _job(engine, clock, news, logs=logs, trasher=lambda p: moved.append(p) or "/trash/x")

    def stop_on_second(token: str) -> None:
        if token == T2:
            job.request("trash_stop", None)

    engine.on_judge = stop_on_second
    job.request("trash", (T1, T2, T3, T4))
    job.handle(*job._requests.get_nowait())  # noqa: SLF001
    assert moved == [engine.path_of(T1), engine.path_of(T2)], moved
    assert any("stopped after 2 of 4" in line for line in logs), logs
    # A stop applies to the batches asked for until then, not to the next one.
    job.request("trash", (T3,))
    job.handle(*job._requests.get_nowait())  # noqa: SLF001
    assert moved[-1] == engine.path_of(T3), moved


def test_trash_stop_also_ends_a_batch_queued_before_it_that_has_not_started() -> None:
    """Stop means "no more folders to the Trash from what I asked for": a batch the person asked
    for before pressing Stop, still waiting behind the one in hand, must not start moving folders
    once the first ends. A batch asked for after the Stop is a new yes and runs."""
    clock = _Clock(0.0)
    engine = _Engine(clock)
    moved: list[str] = []
    logs: list[str] = []
    job = _job(engine, clock, [], logs=logs, trasher=lambda p: moved.append(p) or "/trash/x")

    def stop_on_first(token: str) -> None:
        if token == T1:
            job.request("trash_stop", None)

    engine.on_judge = stop_on_first
    job.request("trash", (T1, T2))
    job.request("trash", (T3, T4))  # queued behind the first, not started when Stop comes
    job.handle(*job._requests.get_nowait())  # noqa: SLF001
    assert moved == [engine.path_of(T1)], moved
    job.handle(*job._requests.get_nowait())  # noqa: SLF001
    assert moved == [engine.path_of(T1)], ("a batch queued before the Stop moved folders", moved)
    assert any("stopped after 0 of 2" in line for line in logs), logs
    engine.on_judge = None
    job.request("trash", (T5,))
    job.handle(*job._requests.get_nowait())  # noqa: SLF001
    assert moved == [engine.path_of(T1), engine.path_of(T5)], moved


# ---------------------------------------------------------------------------
# The worker in app.py
# ---------------------------------------------------------------------------


def test_the_worker_reads_a_trash_ask_and_a_bare_tuple_of_tokens() -> None:
    from cc_usage_widget import app as app_mod

    name = app_mod._CMD_WORKTREE_TRASH
    assert app_mod._worktree_tokens(name, (T1, T2, T1)) == (T1, T2)
    assert app_mod._worktree_trash_ask((T1,)) == TrashAsk((T1,), None)  # 14.5's rule, not a tier
    assert app_mod._worktree_trash_ask(TrashAsk((T1,), ("work",))) == TrashAsk((T1,), ("work",))
    for bad in (TrashAsk((T1, "/work/x"), ("safe",)), TrashAsk((T1, T2), ("work",)), TrashAsk((T1,), ("x",)), [T1]):
        assert app_mod._worktree_tokens(name, bad) is None, bad
    assert app_mod._worktree_tokens(app_mod._CMD_WORKTREE_TRASH_STOP, None) == ()
    assert app_mod._worktree_tokens(app_mod._CMD_WORKTREE_TRASH_STOP, T1) is None
    assert app_mod._CMD_WORKTREE_TRASH_STOP in app_mod._WORKTREE_COMMANDS


def test_the_job_starts_with_its_size_file_in_the_data_home_and_a_hold_on_memory() -> None:
    from cc_usage_widget import app as app_mod
    from cc_usage_widget.contracts import SETTINGS_DEFAULTS, normalize_settings

    top = Path(tempfile.mkdtemp(prefix="wts-home-")).resolve()
    _TEMPS.append(top)
    worker = app_mod.BackgroundWorker(publish=lambda _s: None,
                                      snapshot=app_mod.UiSnapshot(settings=normalize_settings(dict(SETTINGS_DEFAULTS))),
                                      sources=())
    worker._state_home = lambda: str(top)  # type: ignore[method-assign]
    worker._worktree_engine_factory = lambda _root: _Engine(_Clock())
    worker._worktree_process_dirs = lambda: []
    job = worker._start_worktree_job("")
    try:
        assert job._sizes_path == str(top / "worktree_sizes.json"), job._sizes_path  # noqa: SLF001
        hold = job._hold  # noqa: SLF001
        assert hold() is False  # no Capacity snapshot: nothing holds
        for state, want in (("critical", True), ("swapping", True), ("calm", False), ("heat", False)):
            worker._snapshot = replace(worker._snapshot, capacity=type("C", (), {"state": state})())
            assert hold() is want, state
    finally:
        worker._stop_worktree_job()
        job.stop(3.0)


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


def _tests() -> list[tuple[str, Any]]:
    words = [w for w in os.environ.get("WORKTREE_TESTS", "").split(",") if w]
    items = [(name, obj) for name, obj in globals().items() if name.startswith("test_") and callable(obj)
             and (not words or any(w in name for w in words))]
    return sorted(items, key=lambda pair: pair[1].__code__.co_firstlineno)


def _uncollected_tests(collected: list[tuple[str, Any]]) -> list[str]:
    try:
        source = Path(__file__).read_text(encoding="utf-8")
    except OSError:  # pragma: no cover
        return []
    declared = re.findall(r"^def (test_\w+)", source, re.MULTILINE)
    found = {name for name, _ in collected}
    if os.environ.get("WORKTREE_TESTS"):
        return [name for name in declared if name not in found and name not in globals()]
    return [name for name in declared if name not in found]


def _cleanup() -> None:
    for top in _TEMPS:
        shutil.rmtree(top, ignore_errors=True)
    shutil.rmtree(_GIT_HOME, ignore_errors=True)


def main() -> int:
    failures: list[str] = []
    tests = _tests()
    try:
        for name, func in tests:
            began = time.monotonic()
            try:
                func()
            except Exception:
                failures.append(name)
                print(f"FAIL  {name}")
                print(traceback.format_exc().rstrip())
            else:
                print(f"pass  {name}  ({time.monotonic() - began:.1f} s)")
    finally:
        _cleanup()
    total = len(tests)
    print(f"\n{total - len(failures)} passed, {len(failures)} failed, out of {total}")
    if failures:
        print("failed: " + ", ".join(failures))
    orphans = _uncollected_tests(tests)
    if orphans:
        print(f"ERROR: {len(orphans)} test(s) are defined in this file but were never collected: " + ", ".join(orphans))
    return 1 if (failures or orphans) else 0


if __name__ == "__main__":
    raise SystemExit(main())
