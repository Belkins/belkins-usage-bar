"""Worktrees, the state reader and the Trash bookkeeping: :mod:`cc_usage_widget.worktrees`
(``SPEC-CAPACITY.md`` sections 14.3, 14.5, 14.6 and 14.7), round 2's review fixes.

What each test defends, and why it matters to the person whose work sits in those folders:

* a row read clean is read again within the hour, so uncommitted work an agent left in a
  subfolder (which the cache key cannot see) stops reading ``merged`` (S4); the recheck goes
  oldest first and stays inside each slice's budget;
* a worktree whose key cannot be read is ``unknown``, not "not read yet" for ever, so the
  snapshot completes (S5);
* a slice out of time starts no recency walk it would throw away, the walk stops at the
  slice's end, and a size pass counts every entry it lstats (S6, C25): the worker's Trash,
  Put back and Stop wait behind no whole-folder walk;
* a detached HEAD whose "is it on any branch" read failed is ``unknown``, never "not in main",
  which would hide "only this folder holds them" (C13);
* Claude Code's place is compared as spelled: ``.Claude/Worktrees`` is not it (C17);
* an engine built later in the same process keeps Put back for what an earlier one moved,
  and adopts nothing malformed (C21).

SAFETY. Every repository is one this file creates under ``tempfile.mkdtemp`` with its own
identity and no config of the person. The trasher renames into the fixture's own ``Trash``
folder; the module's real trasher and mover are replaced at import by refusers. Nothing is
signalled. Names are synthetic.

Run directly::

    CC_USAGE_WIDGET_NO_REVEAL=1 ~/.local/share/uv/tools/claude-swap/bin/python tests/test_worktrees_read.py
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")  # never open Finder or the Trash from a test

_GIT_HOME = tempfile.mkdtemp(prefix="wtr-gitcfg-")
os.environ.update({
    # Every git process this file starts, and the engine's real runner, reads no config of the person.
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_NOSYSTEM": "1",
    "XDG_CONFIG_HOME": _GIT_HOME,
    "GIT_AUTHOR_NAME": "pat",
    "GIT_AUTHOR_EMAIL": "pat@example.com",
    "GIT_COMMITTER_NAME": "pat",
    "GIT_COMMITTER_EMAIL": "pat@example.com",
    "GIT_TERMINAL_PROMPT": "0",
})

from cc_usage_widget import worktrees, worktrees_trash  # noqa: E402
from cc_usage_widget.procs import StaticTable  # noqa: E402
from cc_usage_widget.worktrees import WorktreeEngine, token_for  # noqa: E402

_REAL_CALLS: list[tuple[str, ...]] = []


def _refuse_real(*args: str) -> str:
    _REAL_CALLS.append(tuple(args))
    raise OSError("a test reached a real effector")


worktrees_trash._ns_trash = _refuse_real  # type: ignore[assignment]
worktrees_trash._rename_exclusive = _refuse_real  # type: ignore[assignment]

LATER = 3 * 3600.0
"""The engine's clock runs three hours ahead, so a fixture made a second ago is not recent."""
_TEMPS: list[Path] = []


def _git(cwd: Path | str, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, (args, done.stderr)
    return done.stdout


class _Table(StaticTable):
    """A process table of invented pids; this process's own folder is readable."""

    def __init__(self) -> None:
        super().__init__({os.getpid(): {"cwd": "/", "start_us": 1}})


class _Clock:
    """A clock a test moves by hand: the wall clock, or the monotonic one for budgets."""

    def __init__(self, t: float = 1000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


class _Repo:
    """A throwaway repository with ``origin/HEAD`` at main, under a fresh temporary folder.
    *files* are committed to main (and so to every worktree) besides the README."""

    def __init__(self, *, files: dict[str, str] | None = None) -> None:
        self.top = Path(tempfile.mkdtemp(prefix="wtr-")).resolve()
        _TEMPS.append(self.top)
        self.main = self.top / "work" / "orbit"
        self.main.mkdir(parents=True)
        _git(self.main, "init", "-q", "-b", "main")
        (self.main / ".gitignore").write_text("node_modules/\n.env\n*.log\n.DS_Store\n__pycache__/\n")
        (self.main / "README.md").write_text("orbit\n")
        for rel, text in (files or {}).items():
            (self.main / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.main / rel).write_text(text)
        _git(self.main, "add", "-A")
        _git(self.main, "commit", "-q", "-m", "first")
        _git(self.main, "update-ref", "refs/remotes/origin/main", "HEAD")
        _git(self.main, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
        self.trash = self.top / "Trash"
        self.trash.mkdir()
        self.codex = self.top / "codex"
        self._n = 0

    def add(self, rel: str, *, detach: bool = False, caches: bool = True) -> Path:
        self._n += 1
        path = self.main / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if detach:
            _git(self.main, "worktree", "add", "-q", "--detach", str(path), "main")
        else:
            _git(self.main, "worktree", "add", "-q", "-b", f"lane-{self._n}", str(path), "main")
        if caches:
            (path / "node_modules" / "pkg").mkdir(parents=True)
            (path / "node_modules" / "pkg" / "index.js").write_text("x\n")
            (path / ".DS_Store").write_bytes(b"\0")
        return path

    def engine(self, **kw: Any) -> WorktreeEngine:
        kw.setdefault("clock", _Clock(time.time() + LATER))
        kw.setdefault("codex_root", str(self.codex))
        kw.setdefault("trash_dir", str(self.trash))
        kw.setdefault("table", _Table())
        eng = WorktreeEngine(**kw)
        # Found through a process folder, not a session: a registry session the process table does
        # not show keeps every folder under 24 hours old (SPEC 17.6).
        eng.discover([], [str(self.main)])
        return eng


def _admin(path: Path) -> str:
    text = (path / ".git").read_text().strip()
    assert text.startswith("gitdir:"), text
    return os.path.normpath(os.path.join(str(path), text[len("gitdir:"):].strip()))


def _token(path: Path) -> str:
    return token_for(_admin(path))


def _item(snapshot: worktrees.WorktreeSnapshot, name: str) -> worktrees.Worktree:
    found = [w for w in snapshot.items if w.name == name]
    assert len(found) == 1, (name, [w.name for w in snapshot.items])
    return found[0]


def _status_runner(seen: list[str], clock: _Clock | None = None, cost: float = 0.0) -> Any:
    """The real git, recording the folder of every status call; with *clock*, each call costs
    *cost* seconds of it, and a call given less than that is a time-out."""

    def runner(args: Any, cwd: str, timeout: float) -> Any:
        if "status" in args:
            seen.append(cwd)
        if clock is not None:
            clock.t += min(cost, timeout)
            if timeout < cost:
                return None
        return worktrees.default_runner(args, cwd, timeout)

    return runner


# ---------------------------------------------------------------------------
# S4: a reading older than an hour is read again, oldest first, inside the slice budget
# ---------------------------------------------------------------------------


def _no_judge(token: str) -> worktrees.WorktreeVerdict:
    """A judge that reads nothing. Since wave 3 every merged, unmerged or changed row is judged for
    its tier (SPEC 15.2), and a judge runs git status too: the tests of the state reader count the
    reader's own calls and budget, so they put this one in its place."""
    return worktrees.WorktreeVerdict(token, refusal="status_unreadable")


def test_an_edit_in_a_subfolder_is_seen_once_the_reading_is_an_hour_old() -> None:
    """The key (HEAD, index time, top-folder time) cannot see an edit to a tracked file in a
    subfolder. Without a recheck the row would say ``merged`` for ever over uncommitted work."""
    repo = _Repo(files={"src/app.py": "print('orbit')\n"})
    path = repo.add(".worktrees/lane-a", caches=False)
    wall = _Clock(time.time() + LATER)
    seen: list[str] = []
    eng = repo.engine(clock=wall, runner=_status_runner(seen))
    eng.judge = _no_judge  # type: ignore[method-assign]  # the state reader is measured here, not the judge
    assert _item(eng.read_slice(100.0), "lane-a").state == "merged"
    entry = eng._entries[_token(path)]  # noqa: SLF001
    key = eng._key(entry)  # noqa: SLF001
    (path / "src" / "app.py").write_text("print('orbit, edited')\n")
    assert eng._key(entry) == key, "the fixture must leave the key as it was, or it tests nothing"  # noqa: SLF001
    before = len(seen)
    wall.t += 3599.0
    item = _item(eng.read_slice(100.0), "lane-a")
    assert item.state == "merged" and len(seen) == before, ("not read again inside the hour", item, seen[before:])
    wall.t += 2.0
    item = _item(eng.read_slice(100.0), "lane-a")
    assert (item.state, item.evidence) == ("changes", "1 uncommitted or untracked"), item
    assert len(seen) == before + 1, seen[before:]


def test_the_hourly_recheck_goes_oldest_first_inside_the_slice_budget() -> None:
    """When every reading turns an hour old at once, the rereads are spread over slices: each
    slice stays inside its budget, the oldest go first, a row waiting for its reread keeps its
    last state (never unknown for want of time), and a reading under an hour old is left."""
    repo = _Repo()
    paths = [repo.add(f".worktrees/lane-{n}", caches=False) for n in range(4)]
    wall = _Clock(time.time() + LATER)
    mono = _Clock()
    seen: list[str] = []
    eng = repo.engine(clock=wall, monotonic=mono, runner=_status_runner(seen, mono, 0.4))
    eng.judge = _no_judge  # type: ignore[method-assign]  # the state reader is measured here, not the judge
    start = wall.t

    def read_all() -> None:
        for _ in range(20):
            if not eng.read_slice(1.0).partial:
                return
        raise AssertionError("the read never completed")

    read_all()
    assert {_item(eng.read_slice(1.0), p.name).state for p in paths} == {"merged"}
    # lane-3 is read again 10 s later and lane-2 600 s later: their keys move (a file comes
    # and goes at the top, which changes the folder's time).
    for path, at in ((paths[3], 10.0), (paths[2], 600.0)):
        wall.t = start + at
        (path / "tmp.txt").write_text("x\n")
        (path / "tmp.txt").unlink()
        read_all()
    wall.t = start + 3615.0  # lanes 0 and 1 (read at the start) and 3 (+10 s) are stale; 2 is not
    first = len(seen)
    for _ in range(20):
        began = mono.t
        calls = len(seen)
        snap = eng.read_slice(1.0)
        assert mono.t - began <= 1.0 + 1e-9, ("the slice overran its budget", mono.t - began)
        assert len(seen) - calls <= 2, ("a burst of rereads in one slice", seen[calls:])
        states = {w.name: w.state for w in snap.items}
        assert set(states.values()) == {"merged"}, ("a row waiting for its reread changed state", states)
        if not snap.partial:
            break
    reread = list(dict.fromkeys(seen[first:]))
    assert sorted(reread) == sorted(str(p) for p in (paths[0], paths[1], paths[3])), reread
    assert reread[-1] == str(paths[3]), ("the oldest go first", reread)


# ---------------------------------------------------------------------------
# S5: a key that cannot be read is unknown, and the snapshot completes
# ---------------------------------------------------------------------------


def test_a_worktree_whose_admin_head_is_unreadable_reads_unknown_and_the_read_completes() -> None:
    """Its key cannot be read, so it can never be read: "not read yet" would keep every
    snapshot partial for ever, and the worker would spin on it."""
    repo = _Repo()
    broken = repo.add(".worktrees/lane-a", caches=False)
    repo.add(".worktrees/lane-b", caches=False)
    os.remove(os.path.join(_admin(broken), "HEAD"))
    eng = repo.engine()
    for _ in range(2):
        snap = eng.read_slice(100.0)
        item = _item(snap, "lane-a")
        assert (item.state, item.evidence) == ("unknown", "could not be read"), item
        assert _item(snap, "lane-b").state == "merged", snap
        assert snap.partial is False and not any("not read" in n for n in snap.notes), (snap.partial, snap.notes)


# ---------------------------------------------------------------------------
# S6 and C25: no walk after a cut call, the walk stops at the deadline, sizes count every entry
# ---------------------------------------------------------------------------


class _CountingLstat:
    """``os.lstat`` that counts its calls; with a clock, each call costs *cost* seconds."""

    def __init__(self, clock: _Clock | None = None, cost: float = 0.0) -> None:
        self.calls = 0
        self.clock = clock
        self.cost = cost

    def __call__(self, path: str) -> os.stat_result:
        self.calls += 1
        if self.clock is not None:
            self.clock.t += self.cost
        return os.lstat(path)


def _tree(top: Path, folders: int, files: int, links: int) -> int:
    """*folders* folders under *top*, each with *files* small files and *links* symlinks; the
    number of entries made."""
    made = 0
    for i in range(folders):
        folder = top / f"d{i}"
        folder.mkdir(parents=True)
        made += 1
        for j in range(files):
            (folder / f"f{j}.txt").write_text("0123456789")
        for j in range(links):
            os.symlink("../nowhere", folder / f"l{j}")
        made += files + links
    return made


def test_a_slice_whose_git_call_was_cut_starts_no_recency_walk() -> None:
    """A git call that came back unanswered with less than 10 s left is a cut: the reading is
    thrown away and retried, so a walk of the whole folder would be work for nothing."""
    repo = _Repo()
    path = repo.add(".worktrees/lane-a", caches=False)
    _tree(path / "src", 5, 5, 5)
    lstat = _CountingLstat()

    def runner(args: Any, cwd: str, timeout: float) -> Any:
        if "status" in args:
            return None
        return worktrees.default_runner(args, cwd, timeout)

    eng = repo.engine(runner=runner, lstat=lstat)
    lstat.calls = 0
    for _ in range(2):  # cut once (retried), cut again (kept)
        snap = eng.read_slice(2.0)
    item = _item(snap, "lane-a")
    assert lstat.calls == 0, ("a walk ran after a cut call", lstat.calls)
    assert (item.state, item.age_seconds) == ("unknown", None), item


def test_the_recency_walk_stops_at_the_slice_deadline_and_resumes() -> None:
    """Each lstat costs 10 ms of the injected clock; a 2 s slice may lstat about 200 entries,
    never a whole walk of a tree of folders and symlinks. The cut reading leads the next slice,
    which finishes it, and its age is read, not guessed from a part of the walk."""
    repo = _Repo()
    path = repo.add(".worktrees/lane-a", caches=False)
    made = _tree(path / "src", 30, 5, 20)
    assert made >= 750
    mono = _Clock()
    lstat = _CountingLstat(mono, 0.01)
    eng = repo.engine(monotonic=mono, lstat=lstat)
    lstat.calls = 0
    first = eng.read_slice(2.0)
    assert lstat.calls <= 210, ("the walk overran the slice", lstat.calls)
    item = _item(first, "lane-a")
    assert first.partial and item.evidence == "not read yet" and item.age_seconds is None, (first.partial, item)
    lstat.calls = 0
    item = _item(eng.read_slice(100.0), "lane-a")
    assert lstat.calls >= 30 * 25, ("the resumed reading walks the whole tree", lstat.calls)
    assert item.age_seconds is not None and item.age_seconds >= LATER - 600, item


def test_a_size_pass_counts_every_entry_it_lstats_and_still_reaches_the_size() -> None:
    """A pnpm ``node_modules`` is mostly symlinks: counting only regular files against the pass
    budget would walk the whole tree in one pass. Every lstat counts, the pass stops at the
    slice's deadline, and the size is still reached over several passes."""
    top = Path(tempfile.mkdtemp(prefix="wtr-size-")).resolve()
    _TEMPS.append(top)
    _tree(top / "w", 20, 2, 30)
    saved = worktrees.private_size
    worktrees.private_size = lambda path: 100  # type: ignore[assignment]
    try:
        walk = worktrees._SizeWalk([str(top / "w")], os.lstat(top).st_dev)  # noqa: SLF001
        passes = 0
        while not walk.done and passes < 200:
            lstat = _CountingLstat()
            worktrees._size_step(walk, 50, lstat)  # noqa: SLF001
            assert lstat.calls <= 50, ("a pass lstat'd past its budget", lstat.calls)
            passes += 1
        assert walk.done and passes > 5, (walk.done, passes)
        assert (walk.files, walk.figure()) == (40, 4000), (walk.files, walk.figure())
        mono = _Clock()
        timed = worktrees._SizeWalk([str(top / "w")], os.lstat(top).st_dev)  # noqa: SLF001
        lstat = _CountingLstat(mono, 0.01)
        worktrees._size_step(timed, 10_000, lstat, mono.t + 0.5, mono)  # noqa: SLF001
        assert 40 <= lstat.calls <= 51 and not timed.done, ("the pass ran past the deadline", lstat.calls)
    finally:
        worktrees.private_size = saved  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# C13: a failed contains-read on a detached HEAD is unknown, never "not in main"
# ---------------------------------------------------------------------------


def test_a_reading_whose_age_was_not_read_is_never_called_merged() -> None:
    """A recency walk cut twice by its slices is stored with no age. With nothing else found,
    "merged" would call the folder finished on a guess; it reads unknown, could not be read."""
    repo = _Repo()
    path = repo.add(".claude/worktrees/lane-a")
    eng = repo.engine()
    snap = eng.read_slice(100.0)
    assert _item(snap, "lane-a").state == "merged", "the control: a complete reading is merged"
    token = _token(path)
    reading = eng._cache[token]  # noqa: SLF001
    eng._cache[token] = type(reading)(**{**{f: getattr(reading, f) for f in reading.__dataclass_fields__}, "newest": None})  # noqa: SLF001
    row = _item(eng.read_slice(100.0), "lane-a")
    assert (row.state, row.evidence, row.offered) == ("unknown", worktrees.EVIDENCE_UNKNOWN, False), row


def test_a_failed_branch_read_on_a_detached_head_is_unknown() -> None:
    repo = _Repo()
    detached = repo.add(".worktrees/lane-d", detach=True, caches=False)
    branch = repo.add(".worktrees/lane-b", caches=False)
    for path in (detached, branch):  # two different commits: the same one would share a hash
        (path / "README.md").write_text(f"orbit, more in {path.name}\n")
        _git(path, "commit", "-q", "-am", f"more in {path.name}")
    control = repo.engine().read_slice(100.0)
    assert _item(control, "lane-d").state == "only_here" and _item(control, "lane-b").state == "unmerged"
    for answer in ((128, ""), None):
        def runner(args: Any, cwd: str, timeout: float, answer: Any = answer) -> Any:
            if "for-each-ref" in args and "--contains" in args:
                return answer
            return worktrees.default_runner(args, cwd, timeout)

        snap = repo.engine(runner=runner).read_slice(100.0)
        d, b = _item(snap, "lane-d"), _item(snap, "lane-b")
        assert (d.state, d.evidence) == ("unknown", "could not be read"), (answer, d)
        assert (b.state, b.evidence) == ("unmerged", "1 commit not in main"), (answer, b)


# ---------------------------------------------------------------------------
# C17: the maker's place is compared as spelled
# ---------------------------------------------------------------------------


def test_claude_codes_place_is_compared_without_case_folding() -> None:
    """A match grants rule 2, so it must not be loosened by folding. On a case-sensitive
    volume ``.Claude/Worktrees`` is another folder; git records the place as it was spelled,
    so the test needs no case-sensitive disk."""
    repo = _Repo()
    capital = repo.add(".Claude/Worktrees/lane-c")
    lower = repo.add(".claude/worktrees/lane-l")
    eng = repo.engine()
    snap = eng.read_slice(100.0)
    assert _item(snap, "lane-l").maker == "claude_code", _item(snap, "lane-l")
    assert _item(snap, "lane-c").maker == "unknown", _item(snap, "lane-c")
    assert eng.judge(_token(capital)).refusal == "maker"
    assert eng.judge(_token(lower)).offered, eng.judge(_token(lower)).checks


# ---------------------------------------------------------------------------
# C21: Put back survives a new engine in the same process
# ---------------------------------------------------------------------------


class _Trasher:
    def __init__(self, trash_dir: Path) -> None:
        self.trash_dir = trash_dir
        self.calls: list[str] = []

    def __call__(self, path: str) -> str:
        self.calls.append(path)
        landed = self.trash_dir / f"{Path(path).name} {len(self.calls)}"
        os.rename(path, landed)
        return str(landed)


def test_an_engine_built_later_keeps_put_back_for_what_an_earlier_one_moved() -> None:
    """The worktree settings change or the job restarts while the panel runs: the new engine
    adopts the old one's records, offers Put back, and drops anything malformed."""
    repo = _Repo()
    path = repo.add(".claude/worktrees/lane-a")
    repo.add(".claude/worktrees/lane-b")
    token = _token(path)
    first = repo.engine()
    assert _item(first.read_slice(100.0), "lane-a").offered
    assert worktrees_trash.trash(token, engine=first, trasher=_Trasher(repo.trash)).outcome == "moved"
    records = first.export_trashed()
    assert len(records) == 1
    good = records[0]
    bad_token = worktrees._Trashed("wt:0000000000", good.landed, good.moved_at, good.entry, good.ident)  # noqa: SLF001
    bad_landed = worktrees._Trashed(good.token, 42, good.moved_at, good.entry, good.ident)  # type: ignore[arg-type]  # noqa: SLF001
    later = repo.engine(root=str(repo.top))
    later.import_trashed(None)
    later.import_trashed(5)
    later.import_trashed(("junk", None, bad_token, bad_landed))
    assert later.read_slice(100.0).trashed == (), "a malformed record was adopted"
    assert later.trashed_place("wt:0000000000") is None and later.trashed_place(token) is None
    later.import_trashed(records)
    snap = later.read_slice(100.0)
    assert [t.name for t in snap.trashed] == ["lane-a"] and [w.name for w in snap.items] == ["lane-b"], snap
    assert later.put_back_check(token) == ""
    moves: list[tuple[str, str]] = []

    def mover(source: str, destination: str) -> None:
        moves.append((source, destination))
        os.rename(source, destination)

    result = worktrees_trash.put_back(token, engine=later, mover=mover)
    assert (result.outcome, result.name) == ("moved", "lane-a") and path.is_dir(), result
    assert moves == [(good.landed, str(path))], moves
    assert later.read_slice(100.0).trashed == ()


def test_a_trash_record_outlives_an_engine_whose_sources_no_longer_reach_the_repository() -> None:
    """A new worktree_root can leave a repository out of what the next engine searches. The
    folder is still in the Trash and git's record still names its place, so Put back must keep
    working. The record is dropped only when the Trash no longer holds the folder, or git's
    record of it is gone."""
    repo = _Repo()
    path = repo.add(".claude/worktrees/lane-a")
    token, admin = _token(path), _admin(path)
    first = repo.engine()
    assert _item(first.read_slice(100.0), "lane-a").offered
    assert worktrees_trash.trash(token, engine=first, trasher=_Trasher(repo.trash)).outcome == "moved"
    records = first.export_trashed()
    landed = Path(records[0].landed)
    elsewhere = Path(tempfile.mkdtemp(prefix="wtr-")).resolve()
    _TEMPS.append(elsewhere)

    def unreaching() -> WorktreeEngine:
        eng = WorktreeEngine(clock=_Clock(time.time() + LATER), codex_root=str(repo.codex), trash_dir=str(repo.trash),
                             table=_Table(), root=str(elsewhere))
        eng.import_trashed(records)
        eng.discover([], [])  # no source leads to the repository
        return eng

    later = unreaching()
    snap = later.read_slice(100.0)
    assert snap.items == () and [t.name for t in snap.trashed] == ["lane-a"], snap
    assert later.put_back_check(token) == ""
    # The Trash no longer holds it: dropped.
    away = landed.with_name("emptied")
    os.rename(landed, away)
    assert unreaching().read_slice(100.0).trashed == ()
    os.rename(away, landed)
    assert [t.name for t in unreaching().read_slice(100.0).trashed] == ["lane-a"], "the control: it is back"
    # Git's record of the folder is gone (a prune): dropped.
    os.rename(admin, admin + ".pruned")
    assert unreaching().read_slice(100.0).trashed == ()


# ---------------------------------------------------------------------------


def _tests() -> list[tuple[str, Any]]:
    """Every test, or those whose name holds one of the comma-separated words in
    ``WORKTREE_TESTS`` (for planting bugs one group at a time; the suite runs them all)."""
    words = [w for w in os.environ.get("WORKTREE_TESTS", "").split(",") if w]
    items = [(name, obj) for name, obj in globals().items() if name.startswith("test_") and callable(obj)
             and (not words or any(w in name for w in words))]
    return sorted(items, key=lambda pair: pair[1].__code__.co_firstlineno)


def _uncollected_tests(collected: list[tuple[str, Any]]) -> list[str]:
    """Test names in the SOURCE that never reached ``globals()``."""
    try:
        source = Path(__file__).read_text(encoding="utf-8")
    except OSError:  # pragma: no cover - the file is right there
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
    if _REAL_CALLS:
        print(f"ERROR: a real effector was reached {len(_REAL_CALLS)} time(s)")
    orphans = _uncollected_tests(tests)
    if orphans:
        print(
            f"ERROR: {len(orphans)} test(s) are defined in this file but were never "
            f"collected — they sit below the `if __name__` guard: " + ", ".join(orphans)
        )
    return 1 if (failures or orphans or _REAL_CALLS) else 0


if __name__ == "__main__":
    raise SystemExit(main())
