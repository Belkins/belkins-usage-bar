"""Worktrees, wave 6 (SPEC 18.2): what was moved aside earlier, why nothing can go, and the move
of one row from a group's overflow.

What each test defends, and why it matters:

* ``.ccd-trash`` folders beside the repositories are counted and sized read-only, from the
  repositories discovery already holds: a person sees disk an earlier tool still holds, and the
  panel never names, moves or deletes any of it;
* their size is walked by the rules of 15.5: inside the same budget, never while the Mac's
  answer for memory is no (a walk then makes a starving Mac worse), marked partial until the
  walk ends (a figure half-walked is "at least", never a total), and never through a link (a
  link can lead anywhere on the disk, and its target is not what was moved aside);
* ``counts_why`` says why the rows that may not go are kept, the commonest reason first: an
  empty disk card with no reason reads as a broken panel;
* a ``work`` row that sits in a group's overflow moves by its token through the job's own
  command exactly as any row does, on a verdict read again at the move: a row that changed since
  the list was drawn is refused, so the sheet a person agreed to is never stale.

SAFETY. Repositories and folders are made here under ``tempfile.mkdtemp``; the trasher records
and moves nothing; no signal, no real Trash, no network.

Run directly::

    CC_USAGE_WIDGET_NO_REVEAL=1 ~/.local/share/uv/tools/claude-swap/bin/python tests/test_worktrees_aside.py
"""

from __future__ import annotations

import json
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

_GIT_HOME = tempfile.mkdtemp(prefix="wta-gitcfg-")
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
from cc_usage_widget.worktrees import Aside, Worktree, WorktreeEngine, token_for  # noqa: E402
from cc_usage_widget.worktrees_job import TrashAsk, WorktreeJob  # noqa: E402

CANARY = "WTA_CANARY_5K1_do_not_leak"
LATER = 3 * 3600.0
_TEMPS: list[Path] = []


def _later() -> float:
    return time.time() + LATER


def _git(cwd: Path | str, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, (args, done.stderr)
    return done.stdout


def _table() -> StaticTable:
    return StaticTable({os.getpid(): {"cwd": "/", "start_us": 1}})


class _Repo:
    """A throwaway repository at ``<top>/work/orbit`` with ``origin/HEAD`` at main."""

    def __init__(self) -> None:
        self.top = Path(tempfile.mkdtemp(prefix="wta-")).resolve()
        _TEMPS.append(self.top)
        self.main = self.top / "work" / "orbit"
        self.main.mkdir(parents=True)
        _git(self.main, "init", "-q", "-b", "main")
        (self.main / ".gitignore").write_text("node_modules/\n")
        (self.main / "README.md").write_text("orbit\n")
        _git(self.main, "add", "-A")
        _git(self.main, "commit", "-q", "-m", "first")
        _git(self.main, "update-ref", "refs/remotes/origin/main", "HEAD")
        _git(self.main, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
        self.trees = self.main / ".claude" / "worktrees"
        self.trees.mkdir(parents=True)
        (self.top / "Trash").mkdir()  # rule 10 reads the Trash's volume: it must exist
        self._n = 0

    def add(self, name: str) -> Path:
        self._n += 1
        path = self.trees / name
        _git(self.main, "worktree", "add", "-q", "-b", f"lane-{self._n}", str(path), "main")
        return path

    def engine(self, **kw: Any) -> WorktreeEngine:
        kw.setdefault("clock", _later)
        kw.setdefault("codex_root", str(self.top / "codex"))
        kw.setdefault("trash_dir", str(self.top / "Trash"))
        eng = WorktreeEngine(table=_table(), **kw)
        # Found through a process folder, not a session: a registry session the process table does
        # not show keeps every folder under 24 hours old (SPEC 17.6), and these rows must be judged
        # by their own reasons.
        eng.discover([], [str(self.main)])
        return eng


def _fill(folder: Path, files: int, size: int = 40_000) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for i in range(files):
        (folder / f"part-{i}.bin").write_bytes(os.urandom(size))


def _moved_worktree(place: Path, files: int = 2) -> Path:
    """What the earlier tool left: a worktree folder renamed to ``.ccd-trash-<x>``, its ``.git``
    file still inside."""
    place.mkdir(parents=True)
    (place / ".git").write_text("gitdir: /work/orbit/.git/worktrees/gone\n")
    _fill(place / "src", files)
    return place


def _walk_all(eng: WorktreeEngine) -> None:
    for _ in range(200):
        if eng.walk_sizes(100.0) == 0:
            return
    raise AssertionError("the walk never finished")


def _snapshot_of_every_name(top: Path) -> list[tuple[str, int, int]]:
    out = []
    for dirpath, dirnames, filenames in os.walk(top):
        for name in sorted(dirnames + filenames):
            st = os.lstat(os.path.join(dirpath, name))
            out.append((os.path.join(dirpath, name), st.st_size, st.st_mtime_ns))
    return sorted(out)


# ---------------------------------------------------------------------------
# 18.2: the .ccd-trash line
# ---------------------------------------------------------------------------


def test_no_ccd_trash_folder_means_no_line() -> None:
    """None, not Aside(0, ...): with nothing moved aside a surface draws no line at all."""
    repo = _Repo()
    repo.add("lane-a")
    eng = repo.engine()
    _walk_all(eng)
    assert eng.read_slice(1000.0).aside is None
    # Before any discovery the read did not get there: no line either.
    assert WorktreeEngine(table=_table()).read_slice(1.0).aside is None


def test_one_moved_worktree_is_one_folder_whose_size_is_unknown_until_walked() -> None:
    """Before its walk the figure is unknown (None) and partial, never zero; after it, at least
    the bytes it holds, and whole."""
    repo = _Repo()
    repo.add("lane-a")
    _moved_worktree(repo.trees / ".ccd-trash-a1", files=3)
    eng = repo.engine()
    before = eng.read_slice(1000.0).aside
    assert before == Aside(1, None, True), before
    _walk_all(eng)
    after = eng.read_slice(1000.0).aside
    assert after is not None and after.count == 1 and after.partial is False, after
    assert after.size_min is not None and after.size_min >= 3 * 40_000, after


def test_several_folders_are_counted_once_each_and_their_sizes_summed() -> None:
    """A plain ``.ccd-trash`` is a container (each folder inside is one), a ``.ccd-trash-<x>``
    holding ``.git`` is one, and one folder reached by two places counts once."""
    repo = _Repo()
    container = repo.trees / ".ccd-trash"
    for name in ("one", "two", "three"):
        _fill(container / name, 1)
    (container / "loose-file.txt").write_text("x\n")  # a file is not a folder moved aside
    _moved_worktree(repo.main / ".ccd-trash-b2", files=1)
    # .worktrees is a link to .claude/worktrees: the same container listed from two places.
    os.symlink(str(repo.trees), str(repo.main / ".worktrees"))
    eng = repo.engine()
    _walk_all(eng)
    aside = eng.read_slice(1000.0).aside
    assert aside is not None and aside.count == 4 and aside.partial is False, aside
    assert aside.size_min is not None and aside.size_min >= 4 * 40_000, aside
    assert aside.size_min < 2 * 4 * 40_000 + 64 * 1024, ("counted twice?", aside)


def test_a_walk_that_runs_out_of_budget_is_partial_until_it_ends() -> None:
    """15.5's caps hold for these folders too: an entry cap of 3 a call and a deadline. A
    figure from a walk under way is marked partial; only the finished walk is whole."""
    repo = _Repo()
    _moved_worktree(repo.trees / ".ccd-trash-c3", files=12)
    eng = repo.engine(size_files_per_pass=3)
    assert eng.walk_sizes(100.0) == 1, "the folder is still due after one capped call"
    mid = eng.read_slice(1000.0).aside
    assert mid is not None and mid.partial is True, mid
    assert mid.size_min is None or mid.size_min < 12 * 40_000, mid
    calls = 1
    while eng.walk_sizes(100.0):
        calls += 1
        assert calls < 100
    assert calls >= 4, calls
    done = eng.read_slice(1000.0).aside
    assert done is not None and done.partial is False and done.size_min >= 12 * 40_000, done
    # The deadline: a call whose budget is spent walks nothing.
    repo2 = _Repo()
    _moved_worktree(repo2.trees / ".ccd-trash-d4", files=2)
    ticks = [0.0]

    def mono() -> float:
        ticks[0] += 5.0
        return ticks[0]

    eng2 = repo2.engine(monotonic=mono)
    assert eng2.walk_sizes(1.0) == 1
    assert eng2.read_slice(1000.0).aside == Aside(1, None, True)
    # A walk under way that has read only folders, no file yet, has no figure: never "at least 0 B".
    repo3 = _Repo()
    _fill(repo3.trees / ".ccd-trash" / "deep" / "deeper", 2)
    eng3 = repo3.engine(size_files_per_pass=1)
    assert eng3.walk_sizes(100.0) == 1
    assert eng3.read_slice(1000.0).aside == Aside(1, None, True), eng3.read_slice(1000.0).aside


def test_no_size_is_walked_while_the_mac_says_no_for_memory() -> None:
    """Through the job, on a real engine: while the hold says no, slices still come and the line
    shows its count, with its size unknown and partial; once the hold clears, it is walked."""
    repo = _Repo()
    _moved_worktree(repo.trees / ".ccd-trash-e5", files=6)
    eng = WorktreeEngine(table=_table(), clock=_later, codex_root=str(repo.top / "codex"),
                         trash_dir=str(repo.top / "Trash"), root=str(repo.top), size_files_per_pass=3)
    news: list[Any] = []
    held = [True]
    now = [0.0]
    job = WorktreeJob(engine_factory=lambda: eng, hand_off=news.append, process_dirs=lambda: [],
                      log=lambda _m: None, clock=lambda: now[0], hold=lambda: held[0])
    for t in range(0, 300, 10):
        now[0] = float(t)
        job.step(now[0])
    seen = [n.snapshot.aside for n in news if n.snapshot is not None]
    assert seen and all(a == Aside(1, None, True) for a in seen), seen
    held[0] = False
    now[0] = 300.0
    gaps = []
    for _ in range(40):
        due = job.step(now[0])
        if not eng.read_slice(0.0).aside.partial:  # the engine's own state; a size-only hand-off may wait
            break
        gaps.append(due - now[0])
        now[0] = due
    last = eng.read_slice(1000.0).aside
    assert last is not None and last.partial is False and last.size_min >= 6 * 40_000, last
    # While the line was partial the job came back at the walk's pace (10 s), not the slow 60 s.
    assert len(gaps) >= 2 and max(gaps) <= 10.0, gaps


def test_a_link_inside_is_never_followed_out_of_the_folder() -> None:
    """A link in a moved-aside folder points elsewhere on the disk: its target is not counted
    and not sized. A ``.ccd-trash-<x>`` that is itself a link is not one."""
    repo = _Repo()
    outside = repo.top / "elsewhere"
    _fill(outside / "big", 10)
    container = repo.trees / ".ccd-trash"
    _fill(container / "kept", 1)
    os.symlink(str(outside / "big"), str(container / "linked-folder"))
    os.symlink(str(outside / "big" / "part-0.bin"), str(container / "kept" / "linked-file"))
    os.symlink(str(outside), str(repo.trees / ".ccd-trash-link"))
    eng = repo.engine()
    found = eng.read_slice(1000.0).aside  # as discovery found it, before any walk
    assert found == Aside(1, None, True), found
    _walk_all(eng)
    aside = eng.read_slice(1000.0).aside
    assert aside is not None and aside.count == 1, aside
    assert aside.size_min is not None and 40_000 <= aside.size_min < 3 * 40_000, aside


def test_nothing_of_theirs_is_named_moved_or_deleted() -> None:
    """The line holds numbers only; the folders are exactly as they were after discovery, walks
    and the job's slices."""
    repo = _Repo()
    _moved_worktree(repo.trees / f".ccd-trash-{CANARY}", files=1)
    _fill(repo.trees / ".ccd-trash" / f"folder-{CANARY}", 1)
    before = _snapshot_of_every_name(repo.trees)
    eng = repo.engine()
    _walk_all(eng)
    snap = eng.read_slice(1000.0)
    assert snap.aside is not None and snap.aside.count == 2, snap.aside
    assert CANARY not in repr(snap) and str(repo.top) not in repr(snap), "a name or path in the snapshot"
    assert _snapshot_of_every_name(repo.trees) == before


def _settled(eng: WorktreeEngine) -> Any:
    snap = eng.read_slice(1000.0)
    for _ in range(50):
        if not snap.partial:
            return snap
        snap = eng.read_slice(1000.0)
    raise AssertionError("the slices never settled")


def test_a_registered_worktree_under_ccd_trash_is_a_row_and_not_in_the_aside_line() -> None:
    """``git worktree move`` keeps git's registration: a checkout an earlier tool moved under
    ``.ccd-trash`` that way is still a worktree, with its own work in it. It is a row judged by
    the ordinary rules and named as every row is, so its changes keep it, and it is NOT also
    counted or sized in the moved-aside line, which holds only folders git no longer knows: a
    count of 3 there for 1 folder aside would claim disk the line does not mean."""
    repo = _Repo()
    renamed = repo.add("lane-b")
    contained = repo.add("lane-c")
    for folder in (renamed, contained):
        (folder / "draft.txt").write_text("unsaved idea\n")  # untracked work: never offered as clean
        _fill(folder / "blob", 4)
    container = repo.trees / ".ccd-trash"
    container.mkdir()
    _git(repo.main, "worktree", "move", str(renamed), str(repo.trees / ".ccd-trash-b2"))
    _git(repo.main, "worktree", "move", str(contained), str(container / "lane-c"))
    _fill(container / "left-behind", 1)  # a folder git no longer knows: the one thing aside
    eng = repo.engine()
    _walk_all(eng)
    snap = _settled(eng)
    rows = {w.name: w for w in snap.items}
    assert set(rows) == {".ccd-trash-b2", "lane-c"}, sorted(rows)
    for name in (".ccd-trash-b2", "lane-c"):
        row = rows[name]
        assert row.state == "changes" and row.offered is False and row.tier == "work", row
    assert snap.aside is not None and snap.aside.count == 1 and snap.aside.partial is False, snap.aside
    assert snap.aside.size_min is not None and 40_000 <= snap.aside.size_min < 2 * 40_000, (
        "a registered worktree's bytes in the moved-aside figure", snap.aside)
    # Git forgets lane-c (its admin folder goes; the container's own time does not move): it is
    # no longer a row, so it is now something moved aside, counted and walked again.
    shutil.rmtree(repo.main / ".git" / "worktrees" / "lane-c")
    eng.discover([], [str(repo.main)])
    _walk_all(eng)
    after = _settled(eng)
    assert [w.name for w in after.items] == [".ccd-trash-b2"], after.items
    assert after.aside is not None and after.aside.count == 2 and after.aside.partial is False, after.aside
    assert after.aside.size_min >= 5 * 40_000, ("the forgotten worktree's bytes were not walked", after.aside)
    # A .ccd-trash-<x> that is itself the only thing there, and registered: no line at all.
    repo2 = _Repo()
    only = repo2.add("lane-d")
    _git(repo2.main, "worktree", "move", str(only), str(repo2.trees / ".ccd-trash-d4"))
    snap2 = _settled(repo2.engine())
    assert [w.name for w in snap2.items] == [".ccd-trash-d4"], snap2.items
    assert snap2.aside is None or snap2.aside.count == 0, snap2.aside


def test_a_folder_whose_listing_raises_is_not_measured_and_never_zero() -> None:
    """Discovery counted the folder; then its contents could not be listed (here: no read
    permission). Nothing of it was measured: it stays in the count, adds nothing to the figure
    and the line is partial. With no folder measured at all the figure is None, so the line says
    the size was not read, never "0 MB"."""
    repo = _Repo()
    locked = _moved_worktree(repo.trees / ".ccd-trash-u1", files=2)
    eng = repo.engine()
    os.chmod(locked, 0)
    try:
        _walk_all(eng)
        alone = eng.read_slice(1000.0).aside
    finally:
        os.chmod(locked, 0o755)
    assert alone == Aside(1, None, True), alone
    # Beside a folder that was measured: that one's bytes only, at least, partial.
    repo2 = _Repo()
    locked2 = _moved_worktree(repo2.trees / ".ccd-trash-u2", files=2)
    _fill(repo2.trees / ".ccd-trash" / "kept", 1)
    eng2 = repo2.engine()
    os.chmod(locked2, 0)
    try:
        _walk_all(eng2)
        mixed = eng2.read_slice(1000.0).aside
    finally:
        os.chmod(locked2, 0o755)
    assert mixed is not None and mixed.count == 2 and mixed.partial is True, mixed
    assert mixed.size_min is not None and 40_000 <= mixed.size_min < 2 * 40_000, mixed
    # A walk still under way that has already met a listing it could not read: that folder will
    # end unmeasured, so its bytes so far are not drawn either (the control, unread=False, is).
    repo3 = _Repo()
    _moved_worktree(repo3.trees / ".ccd-trash-u3", files=1)
    eng3 = repo3.engine()
    (folder,) = eng3._aside.values()  # noqa: SLF001 - the walk in hand, set to a known state
    for unread, expected in ((False, 80_000), (True, None)):
        folder.walk = worktrees._SizeWalk([str(repo3.top)], 0, files=2, total=80_000, read_any=True,  # noqa: SLF001
                                          key=folder.mark, unread=unread)
        under_way = eng3.read_slice(1000.0).aside
        assert under_way == Aside(1, expected, True), (unread, under_way)


def test_a_finished_walk_with_no_figure_keeps_the_line_partial() -> None:
    """Files seen and none readable (the volume could not say a private size): the finished
    walk has no figure. That folder is not measured, so the line stays partial ("at least"),
    with the measured folder's bytes alone; with it alone, no figure."""
    repo = _Repo()
    _moved_worktree(repo.trees / ".ccd-trash-n1", files=2)
    _fill(repo.trees / ".ccd-trash" / "kept", 1)
    eng = repo.engine()
    real = worktrees.private_size
    worktrees.private_size = lambda path: None if ".ccd-trash-n1" in path else real(path)  # type: ignore[assignment]
    try:
        _walk_all(eng)
    finally:
        worktrees.private_size = real  # type: ignore[assignment]
    aside = eng.read_slice(1000.0).aside
    assert aside is not None and aside.count == 2 and aside.partial is True, aside
    assert aside.size_min is not None and 40_000 <= aside.size_min < 2 * 40_000, aside
    repo2 = _Repo()
    _moved_worktree(repo2.trees / ".ccd-trash-n2", files=2)
    eng2 = repo2.engine()
    worktrees.private_size = lambda path: None  # type: ignore[assignment]
    try:
        _walk_all(eng2)
    finally:
        worktrees.private_size = real  # type: ignore[assignment]
    assert eng2.read_slice(1000.0).aside == Aside(1, None, True), eng2.read_slice(1000.0).aside


def _size_file_round_trip(eng: WorktreeEngine, folder: Path) -> Path:
    """Write what *eng* exports as the job writes ``worktree_sizes.json``, in *folder*."""
    path = folder / worktrees_job.SIZES_FILE
    path.write_text(json.dumps({"schema": worktrees_job.SIZES_SCHEMA, "rows": eng.export_sizes()}, sort_keys=True))
    return path


def test_finished_aside_figures_are_saved_and_loaded_with_the_worktree_sizes() -> None:
    """A panel restart must not walk every moved-aside folder again: their finished figures go
    in ``worktree_sizes.json`` beside the rows' sizes, keyed by the folder's own (device, inode,
    modification time) mark and never by a name or a path. A new engine that loads the file
    shows the figure whole at once and walks nothing; a folder whose mark moved since (a file
    added) is walked again."""
    repo = _Repo()
    folder = _moved_worktree(repo.trees / f".ccd-trash-{CANARY}", files=3)
    first = repo.engine()
    _walk_all(first)
    measured = first.read_slice(1000.0).aside
    assert measured is not None and measured.partial is False and measured.size_min >= 3 * 40_000, measured
    path = _size_file_round_trip(first, repo.top)
    text = path.read_text()
    aside_rows = [k for k in json.loads(text)["rows"] if k.startswith("aside:")]
    assert len(aside_rows) == 1, text
    assert CANARY not in text and str(repo.top) not in text and ".ccd-trash" not in text, text

    def fresh() -> WorktreeEngine:
        eng = WorktreeEngine(table=_table(), clock=_later, codex_root=str(repo.top / "codex"),
                             trash_dir=str(repo.top / "Trash"))
        assert worktrees_job.load_sizes(eng, str(path)), "the file was not understood"
        eng.discover([], [str(repo.main)])
        return eng

    second = fresh()
    assert second.read_slice(1000.0).aside == measured, second.read_slice(1000.0).aside
    sized: list[str] = []
    real = worktrees.private_size
    worktrees.private_size = lambda p: sized.append(p) or real(p)  # type: ignore[assignment]
    try:
        assert second.walk_sizes(100.0) == 0
    finally:
        worktrees.private_size = real  # type: ignore[assignment]
    assert not [p for p in sized if CANARY in p], ("walked again", sized)
    # The mark moved: the saved figure is not adopted as whole, and a walk reads the new one.
    _fill(folder / "more", 2)
    os.utime(folder, None)
    third = fresh()
    stale = third.read_slice(1000.0).aside
    assert stale is not None and stale.partial is True, stale
    _walk_all(third)
    grown = third.read_slice(1000.0).aside
    assert grown is not None and grown.partial is False and grown.size_min >= 5 * 40_000, grown


def test_a_saved_aside_row_whose_key_is_not_its_own_is_dropped() -> None:
    """The file is read from disk and may be broken or edited: an ``aside:`` row whose key does
    not match its own name, or of another shape, is not adopted (a figure for another folder
    would be a guess)."""
    eng = WorktreeEngine(table=_table())
    good = "0123456789abcdef"
    rows = {
        f"aside:{good}": {"key": "fedcba9876543210", "bytes": 5, "entries": 1, "at": 1.0},
        "aside:short": {"key": "short", "bytes": 5, "entries": 1, "at": 1.0},
        f"aside:{good[::-1]}": {"key": good[::-1], "bytes": -1, "entries": 1, "at": 1.0},
    }
    assert eng.import_sizes(rows) == 0
    assert eng.import_sizes({f"aside:{good}": {"key": good, "bytes": None, "entries": 0, "at": 1.0}}) == 1


def test_the_job_publishes_when_the_line_changes() -> None:
    """The line is part of what a person sees: a new count or a new figure is handed over."""
    base = worktrees.WorktreeSnapshot(read_at=1.0)
    one = worktrees.WorktreeSnapshot(read_at=1.0, aside=Aside(1, None, True))
    sized = worktrees.WorktreeSnapshot(read_at=1.0, aside=Aside(1, 5 * 1024 ** 3, False))
    two = worktrees.WorktreeSnapshot(read_at=1.0, aside=Aside(2, 5 * 1024 ** 3, False))
    keys = [worktrees_job.display_key(s) for s in (base, one, sized, two)]
    assert len(set(keys)) == 4, keys
    assert keys[2][0] == keys[1][0] and keys[3][0] != keys[2][0], "a count is a main change, a figure a size one"


# ---------------------------------------------------------------------------
# 18.2: why nothing can go
# ---------------------------------------------------------------------------


def _w(n: int, *, state: str = "changes", refusal: str = "", offered: bool = False) -> Worktree:
    return Worktree(token=f"wt:{n:010x}", repo="orbit", name=f"lane-{n}", maker="claude_code", state=state,
                    evidence="x", offered=offered, refusal=refusal)


def test_counts_why_puts_the_commonest_reason_first_and_ties_by_code() -> None:
    rows = [_w(1, state="recent"), _w(2, state="in_use"), _w(3, state="recent"), _w(4, state="locked"),
            _w(5, state="recent"), _w(6, state="in_use"), _w(7, state="locked"), _w(8, refusal="changes")]
    assert worktrees._counts_why(rows) == (  # noqa: SLF001
        ("recent", 3), ("in_use", 2), ("locked", 2), ("changes", 1))
    assert worktrees._counts_why(list(reversed(rows))) == worktrees._counts_why(rows)  # noqa: SLF001


def test_counts_why_skips_offered_rows_and_rows_not_judged_yet() -> None:
    """An offered row can go: counting it as a reason would contradict the offer. A judged state
    with no verdict yet has no reason, only a wait."""
    rows = [_w(1, state="merged", offered=True), _w(2, state="merged"), _w(3, state="unknown"),
            _w(4, state="gone"), _w(5, state="merged", offered=True, refusal="")]
    assert worktrees._counts_why(rows) == (("gone", 1), ("status_unreadable", 1))  # noqa: SLF001
    # The offer decides: an offered row is never a reason, whatever else a row built elsewhere
    # (a stand-in, a replace()) still carries.
    assert worktrees._counts_why([_w(9, state="recent", offered=True, refusal="recent")]) == ()  # noqa: SLF001
    assert worktrees._counts_why([]) == ()  # noqa: SLF001
    for code, _n in worktrees._counts_why(rows):  # noqa: SLF001
        assert code in worktrees.TRASH_REFUSALS, code


def test_a_mixed_fleet_publishes_its_reasons_from_the_verdicts_in_hand() -> None:
    """A real engine: two folders with changes, one locked, one ahead on its branch (safe, not
    merged), one clean and merged (offered, not counted)."""
    repo = _Repo()
    dirty_a, dirty_b = repo.add("dirty-a"), repo.add("dirty-b")
    locked, ahead = repo.add("locked"), repo.add("ahead")
    repo.add("clean")
    for folder in (dirty_a, dirty_b):
        (folder / "README.md").write_text("orbit, edited\n")
    _git(repo.main, "worktree", "lock", str(locked))
    (ahead / "README.md").write_text("orbit, ahead\n")
    _git(ahead, "commit", "-q", "-am", "ahead")
    eng = repo.engine()
    snap = eng.read_slice(1000.0)
    while snap.partial:
        snap = eng.read_slice(1000.0)
    assert [w.name for w in snap.items if w.offered] == ["clean"], [(w.name, w.refusal) for w in snap.items]
    assert snap.counts_why == (("changes", 2), ("locked", 1), ("not_merged", 1)), snap.counts_why
    # Empty fleet: nothing to say.
    empty = _Repo().engine().read_slice(1000.0)
    assert empty.items == () and empty.counts_why == (), empty


# ---------------------------------------------------------------------------
# 18.2: the overflow's Move… is the existing single-folder move
# ---------------------------------------------------------------------------


class _Trasher:
    """A recording trasher: the folders it was asked to move. It moves nothing."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def __call__(self, path: str) -> str:
        self.calls.append(path)
        return os.path.join("/nowhere/Trash", os.path.basename(path))


def _overflow_fixture() -> tuple[_Repo, list[Path], WorktreeJob, _Trasher, list[Any], list[str]]:
    repo = _Repo()
    folders = [repo.add(f"work-{i}") for i in range(6)]
    for folder in folders:
        (folder / "draft.txt").write_text("unsaved idea\n")  # untracked: work
    eng = WorktreeEngine(table=_table(), clock=_later, codex_root=str(repo.top / "codex"),
                         trash_dir=str(repo.top / "Trash"), root=str(repo.top))
    news: list[Any] = []
    logs: list[str] = []
    trasher = _Trasher()
    now = [0.0]
    job = WorktreeJob(engine_factory=lambda: eng, hand_off=news.append, process_dirs=lambda: [],
                      log=logs.append, clock=lambda: now[0], trasher=trasher)
    for t in range(0, 200, 10):
        now[0] = float(t)
        job.step(now[0])
        last = news[-1].snapshot if news else None
        if last is not None and not last.partial:
            break
    return repo, folders, job, trasher, news, logs


def _ask_through_the_job(job: WorktreeJob, token: str) -> None:
    """The worker's path: ``request`` queues it, the job's thread runs what it queued."""
    job.request("trash", TrashAsk((token,), ("work",)))
    name, payload = job._requests.get_nowait()  # noqa: SLF001 - the thread's own next item
    job.handle(name, payload)


def test_a_work_row_from_the_overflow_moves_by_its_token_like_any_other() -> None:
    repo, folders, job, trasher, news, _logs = _overflow_fixture()
    drawn = news[-1].snapshot
    work = [w for w in drawn.items if w.tier == "work"]
    assert len(work) == 6, [(w.name, w.tier, w.refusal) for w in drawn.items]
    last = work[-1]  # beyond the first rows a group draws: in its "Show N more"
    target = next(f for f in folders if f.name == last.name)
    assert last.token == token_for(os.path.normpath(os.path.join(
        str(target), (target / ".git").read_text().strip()[len("gitdir:"):].strip())))
    _ask_through_the_job(job, last.token)
    assert trasher.calls == [str(target)], trasher.calls  # one folder, that one
    assert news[-1].told == (), news[-1].told


def test_an_overflow_row_that_changed_since_the_list_was_drawn_is_refused() -> None:
    """The list said work; since then its draft was committed on its branch, so it is safe now
    and no longer what the person agreed to. The verdict read at the move refuses it."""
    repo, folders, job, trasher, news, logs = _overflow_fixture()
    drawn = news[-1].snapshot
    last = [w for w in drawn.items if w.tier == "work"][-1]
    target = next(f for f in folders if f.name == last.name)
    _git(target, "add", "draft.txt")
    _git(target, "commit", "-q", "-m", "keep the idea")
    _ask_through_the_job(job, last.token)
    assert trasher.calls == [], trasher.calls
    assert news[-1].told and "orbit" in news[-1].told[0], news[-1].told
    assert any(line.endswith("refused · tier_changed") for line in logs), logs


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
