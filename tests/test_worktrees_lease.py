"""Worktrees, SPEC-CAPACITY 17.6: a folder made in a live session of its repository is in use.

An agent of a running Claude Code session makes a worktree with no lock and works in it with no
process of its own inside (it runs its commands from the session's own process, briefly). After
120 quiet minutes a clean, merged folder that session still needs would be offered for the
Trash, and the agent's next command would fail in a folder that is gone. The rule:

* kept, with the reason "made in a live session of this repository", when it was made after a
  live Claude Code session of the same repository (main checkout or any worktree) started, and
  less than 24 hours ago; a session whose own folder holds the repository counts the same way
  (SPEC 17.11);
* a time that cannot be read keeps the folder;
* past 24 hours, a session of another repository, or a session that started after the folder
  was made: the other rules decide alone;
* read at the verdict, and again at the move.

SAFETY. Every repository is one this file creates under ``tempfile.mkdtemp`` with its own git
identity and no config of the person. The Trash is a recording stand-in; nothing moves. The
process table is a fixture: no real process is read for a session. Names are synthetic.

Run directly::

    CC_USAGE_WIDGET_NO_REVEAL=1 ~/.local/share/uv/tools/claude-swap/bin/python tests/test_worktrees_lease.py
"""

from __future__ import annotations

import contextlib
import io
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
_GIT_HOME = tempfile.mkdtemp(prefix="wtl-gitcfg-")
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

from cc_usage_widget import worktrees_trash  # noqa: E402
from cc_usage_widget.procs import StaticTable  # noqa: E402
from cc_usage_widget.worktrees import WorktreeEngine, token_for  # noqa: E402

HOUR = 3600.0
_TEMPS: list[Path] = []


def _git(cwd: Path | str, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, (args, done.stderr)
    return done.stdout


class _Repo:
    """A throwaway repository with ``origin/HEAD`` at main and one Claude Code worktree that
    every other rule would offer (clean, merged, caches only, untouched once the clock moves)."""

    def __init__(self, name: str = "orbit") -> None:
        self.top = Path(tempfile.mkdtemp(prefix="wtl-")).resolve()
        _TEMPS.append(self.top)
        self.main = self.top / "work" / name
        self.main.mkdir(parents=True)
        _git(self.main, "init", "-q", "-b", "main")
        (self.main / ".gitignore").write_text("node_modules/\n")
        (self.main / "README.md").write_text("orbit\n")
        _git(self.main, "add", "-A")
        _git(self.main, "commit", "-q", "-m", "first")
        _git(self.main, "update-ref", "refs/remotes/origin/main", "HEAD")
        _git(self.main, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
        self.trash = self.top / "Trash"
        self.trash.mkdir()
        self._n = 0

    def add(self) -> Path:
        self._n += 1
        path = self.main / ".claude" / "worktrees" / f"lane-{self._n}"
        path.parent.mkdir(parents=True, exist_ok=True)
        _git(self.main, "worktree", "add", "-q", "-b", f"lane-{self._n}", str(path), "main")
        return path

    def engine(self, table: StaticTable, *, after: float, **kw: Any) -> WorktreeEngine:
        """An engine whose clock reads *after* seconds past now."""
        kw.setdefault("trash_dir", str(self.trash))
        eng = WorktreeEngine(table=table, clock=lambda: time.time() + after, codex_root=str(self.top / "codex"),
                             app_registry=lambda: ((), ()), **kw)
        eng.discover([], [str(self.main)])  # found through a process folder: no session given
        return eng


def _admin(path: Path) -> str:
    text = (path / ".git").read_text().strip()
    return os.path.normpath(os.path.join(str(path), text[len("gitdir:"):].strip()))


def _created(path: Path) -> float:
    return float(os.stat(_admin(path)).st_birthtime)


def _table(*sessions: tuple[Path | str, float | None], other: tuple[Path | str, ...] = ()) -> StaticTable:
    """This panel (cwd ``/``), a Claude Code process per session ``(folder, start)`` (``None``:
    its start cannot be read), and plain processes in *other* folders."""
    rows: dict[int, dict[str, Any]] = {os.getpid(): {"cwd": "/", "start_us": 1}}
    for n, (folder, start) in enumerate(sessions):
        rows[7000 + n] = {"cwd": str(folder), "argv": ("claude", "--resume"), "path": "/opt/claude/versions/2.1.0",
                          "start_us": 0 if start is None else int(start * 1e6)}
    for n, folder in enumerate(other):
        rows[8000 + n] = {"cwd": str(folder), "argv": ("node", "server.js"), "path": "/opt/node/bin/node",
                          "start_us": 1}
    return StaticTable(rows)


def _fixture() -> tuple[_Repo, Path, str, float]:
    repo = _Repo()
    lane = repo.add()
    return repo, lane, token_for(_admin(lane)), _created(lane)


def test_a_folder_made_in_a_live_session_is_kept_inside_the_lease() -> None:
    """The case the rule is for: the session started, then its agent made the worktree, three
    hours ago (past the two quiet hours of rule 9). Kept, with no tier, with that reason."""
    repo, lane, token, made = _fixture()
    control = repo.engine(_table(), after=3 * HOUR).judge(token)
    assert control.offered and control.tier == "safe", control  # every other rule would let it go
    verdict = repo.engine(_table((repo.main, made - 60)), after=3 * HOUR).judge(token)
    assert (verdict.offered, verdict.tier, verdict.refusal) == (False, "", "live_session"), verdict
    sibling = repo.add()  # a session working in another worktree of the same repository counts
    verdict = repo.engine(_table((sibling, made - 60)), after=3 * HOUR).judge(token)
    assert verdict.refusal == "live_session", verdict


def test_the_lease_ends_after_24_hours() -> None:
    """A lease with no end would keep every folder a long session ever made: after 24 hours
    the other rules decide alone."""
    repo, lane, token, made = _fixture()
    table = _table((repo.main, made - 60))
    assert repo.engine(table, after=23 * HOUR).judge(token).refusal == "live_session"
    verdict = repo.engine(table, after=25 * HOUR).judge(token)
    assert verdict.offered and verdict.tier == "safe", verdict


def test_a_session_of_another_repository_does_not_keep_it() -> None:
    """Only the folder's own repository's sessions count: a session elsewhere says nothing about
    who needs this folder. A plain process in the repository is not a session either."""
    repo, lane, token, made = _fixture()
    elsewhere = _Repo("comet")
    verdict = repo.engine(_table((elsewhere.main, made - 60), other=(repo.main,)), after=3 * HOUR).judge(token)
    assert verdict.offered and verdict.tier == "safe", verdict


def test_a_session_that_started_after_the_folder_was_made_does_not_keep_it() -> None:
    """A session that began after the worktree existed did not make it."""
    repo, lane, token, made = _fixture()
    verdict = repo.engine(_table((repo.main, made + 60)), after=3 * HOUR).judge(token)
    assert verdict.offered and verdict.tier == "safe", verdict


def test_a_time_that_cannot_be_read_keeps_the_folder() -> None:
    """Unknown is never "not made in a session": a creation time that cannot be read, while a
    session of the repository lives, keeps the folder; so does a session whose start is unread."""
    repo, lane, token, made = _fixture()
    admin = _admin(lane)

    def no_birth(path: str) -> os.stat_result:
        st = os.lstat(path)
        if path == admin:
            return os.stat_result(tuple(st)[:10])  # the ten POSIX fields: no birth time
        return st

    verdict = repo.engine(_table((repo.main, made - 60)), after=3 * HOUR, lstat=no_birth).judge(token)
    assert verdict.refusal == "live_session", verdict
    verdict = repo.engine(_table((repo.main, made - 60)), after=30 * HOUR, lstat=no_birth).judge(token)
    assert verdict.refusal == "live_session", f"an unread creation time has no 24 hours to count: {verdict}"
    assert repo.engine(_table(), after=3 * HOUR, lstat=no_birth).judge(token).offered, "no session: no lease"
    verdict = repo.engine(_table((repo.main, None)), after=3 * HOUR).judge(token)
    assert verdict.refusal == "live_session", verdict


def test_the_move_reads_the_lease_again() -> None:
    """The move judges afresh: a folder a slice offered is refused when a session that made it
    is seen at the click, and the Trash stand-in is never called. Refused in every tier."""
    repo, lane, token, made = _fixture()
    table = _table()
    eng = repo.engine(table, after=3 * HOUR)
    assert eng.judge(token).offered
    table._procs[7000] = {"cwd": str(repo.main), "argv": ("claude",), "path": "/opt/claude/versions/2.1.0",  # noqa: SLF001
                          "start_us": int((made - 60) * 1e6)}
    moved: list[str] = []
    for allow in (None, ("safe", "yours", "local", "work")):
        result = worktrees_trash.trash(token, engine=eng, allow=allow, trasher=lambda p: moved.append(p) or p)
        assert (result.outcome, result.refusal, moved) == ("refused", "live_session", []), (allow, result)
        assert "made in a live session of this repository" in result.message, result.message


class _CountingTable(StaticTable):
    """A fixture table that counts how often it is listed (``pids``) and how many processes'
    paths are read (only the session scan of SPEC 17.6 reads a path; rule 8 reads folders)."""

    def __init__(self, procs: dict[int, dict[str, Any]]) -> None:
        super().__init__(procs)
        self.listed = 0
        self.paths = 0

    def pids(self) -> Any:
        self.listed += 1
        return super().pids()

    def path(self, pid: int) -> Any:
        self.paths += 1
        return super().path(pid)


def _counting(*sessions: tuple[Path | str, float | None], other: tuple[Path | str, ...] = ()) -> _CountingTable:
    return _CountingTable(_table(*sessions, other=other)._procs)  # noqa: SLF001


def _session(table: StaticTable, folder: Path, start: float, pid: int = 7100) -> None:
    table._procs[pid] = {"cwd": str(folder), "argv": ("claude",), "path": "/opt/claude/versions/2.1.0",  # noqa: SLF001
                         "start_us": int(start * 1e6)}


def _lanes(n: int) -> tuple[_Repo, list[str], float]:
    """A repository with *n* worktrees every other rule would offer; their tokens and the
    earliest creation time."""
    repo = _Repo()
    lanes = [repo.add() for _ in range(n)]
    return repo, [token_for(_admin(lane)) for lane in lanes], min(_created(lane) for lane in lanes)


def test_a_slice_lists_the_process_table_once_for_all_its_verdicts() -> None:
    """A slice judges every row (SPEC 15.2); walking the whole table (path, argv and folder of
    about 800 processes) for each of 50 worktrees cost 50 walks per slice. The sessions are read
    once and shared: with five worktrees of one repository the table is listed once per verdict
    for rule 8 (read fresh, last, at each verdict) plus ONE session scan, where it was twice per
    verdict before, and each process's path is read once, not once per worktree."""
    repo, tokens, made = _lanes(5)
    table = _counting((repo.main, made + 60), other=(repo.main,))
    eng = repo.engine(table, after=3 * HOUR, monotonic=lambda: 100.0)
    table.listed = table.paths = 0
    snap = eng.read_slice(600.0)
    assert sum(1 for w in snap.items if w.token in tokens and w.offered) == 5, snap.items  # all judged
    processes = len(table.pids())
    assert table.paths == processes, f"the table's paths were read {table.paths} times for {processes} processes"
    assert table.listed - 1 == 5 + 1, f"listed {table.listed - 1} times for 5 verdicts"


def test_a_process_that_cannot_be_read_keeps_every_folder_in_a_shared_scan() -> None:
    """A process whose path cannot be read could be a session of any repository: in the slice's
    shared scan it still counts as a session of unknown start for every folder, as it did when each
    verdict walked the table itself. The control: the same table with it readable offers both."""
    repo, tokens, _made = _lanes(2)

    class _Unreadable(_CountingTable):
        def path(self, pid: int) -> Any:
            if pid == 8000:
                raise OSError("gone")
            return super().path(pid)

    procs = _table(other=("/",))._procs  # noqa: SLF001
    for table, kept in ((_CountingTable(procs), False), (_Unreadable(procs), True)):
        snap = repo.engine(table, after=3 * HOUR, monotonic=lambda: 100.0).read_slice(600.0)
        refusals = [w.refusal for w in snap.items if w.token in tokens]
        assert refusals == (["live_session"] * 2 if kept else ["", ""]), (kept, refusals)


def test_the_moves_own_judge_sees_a_session_that_appears_after_the_slice() -> None:
    """The slice offered the folder with no session alive; a session that made it is seen at the
    click, because the move judges with a fresh walk of the table, never the slice's answer."""
    repo, tokens, made = _lanes(2)
    table = _counting()
    eng = repo.engine(table, after=3 * HOUR, monotonic=lambda: 100.0)  # the slice's answer would still be young
    snap = eng.read_slice(600.0)
    assert all(w.offered for w in snap.items if w.token in tokens), snap.items
    _session(table, repo.main, made - 60)
    moved: list[str] = []
    result = worktrees_trash.trash(tokens[0], engine=eng, allow=None, trasher=lambda p: moved.append(p) or p)
    assert (result.outcome, result.refusal, moved) == ("refused", "live_session", []), result


def test_the_shared_answer_does_not_outlive_the_slice_or_five_seconds() -> None:
    """Inside the slice a verdict reuses the walk under 5 s old and walks again past it; after the
    slice nothing is shared, so a judge on the same thread and the same clock reads afresh."""
    for advance, kept in ((1.0, False), (6.0, True)):
        repo, tokens, made = _lanes(2)
        table = _counting()
        mono = [100.0]
        eng = repo.engine(table, after=3 * HOUR, monotonic=lambda: mono[0])
        real = eng._judge_and_keep  # noqa: SLF001
        seen: list[str] = []

        def judged(token: str, key: Any, real: Any = real, seen: list[str] = seen, table: Any = table,
                   mono: list[float] = mono, made: float = made, repo: _Repo = repo, advance: float = advance) -> Any:
            verdict = real(token, key)
            if not seen:  # after the first verdict: a session that made both folders appears
                _session(table, repo.main, made - 60)
                mono[0] += advance
            seen.append(verdict.refusal)
            return verdict

        eng._judge_and_keep = judged  # type: ignore[method-assign]  # noqa: SLF001
        eng.read_slice(1000.0)
        assert len(seen) == 2 and seen[0] == "", seen
        assert (seen[1] == "live_session") is kept, (advance, seen)
        assert eng._session_share is None  # noqa: SLF001
        # After the slice, with the clock where it was: the judge walks the table again.
        assert eng.judge(tokens[0]).refusal == "live_session"


def test_an_exception_inside_the_slices_loop_still_drops_the_shared_answer() -> None:
    """A verdict loop that raises must not leave its answer behind: the next judge on that thread
    would read sessions as they were, and a folder a new session made would be offered."""
    repo, tokens, made = _lanes(2)
    table = _counting()
    eng = repo.engine(table, after=3 * HOUR, monotonic=lambda: 100.0)
    real = eng._judge_and_keep  # noqa: SLF001

    def boom(token: str, key: Any) -> Any:
        real(token, key)
        raise RuntimeError("planted")

    eng._judge_and_keep = boom  # type: ignore[method-assign]  # noqa: SLF001
    try:
        eng.read_slice(600.0)
    except RuntimeError:
        pass
    else:
        raise AssertionError("the planted failure did not reach the slice")
    assert eng._session_share is None  # noqa: SLF001
    _session(table, repo.main, made - 60)
    assert eng.judge(tokens[0]).refusal == "live_session"


def test_the_reason_reaches_bswap_worktrees_why() -> None:
    """The person asks the command line why a folder stays; the answer names the session rule in
    its own words, and the row's reason words exist in this lane's modules for every surface."""
    from cc_usage_widget import bswap_cli, worktrees

    repo, lane, token, made = _fixture()
    eng = repo.engine(_table((repo.main, made - 60)), after=3 * HOUR)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = bswap_cli._cmd_worktrees_why([token], engine_factory=lambda: eng)  # noqa: SLF001
    assert rc == 0, out.getvalue()
    assert "made in a live session of this repository" in out.getvalue(), out.getvalue()
    assert worktrees.EVIDENCE_LIVE_SESSION == "made in a live session of this repository"
    assert str(repo.top) not in out.getvalue(), "a path reached the why output"


# -- the session registry is the second source (review finding F3) -----------------------------
#
# The process table alone is no proof: a live session can sit in the main checkout while its
# agent's worktree has no process inside, and the process walk can miss that session (its folder
# unreadable, the walk failed or came back empty). The registry the panel already reads (the fleet
# rows) names each live session's folder and start, so the rule reads both and keeps on either.


def _with_sessions(repo: _Repo, table: StaticTable, sessions: list[Any], *, after: float) -> WorktreeEngine:
    eng = repo.engine(table, after=after)
    eng.set_session_dirs(sessions)
    return eng


def test_a_registry_session_keeps_the_folder_that_no_process_shows() -> None:
    """The finding's case: the session is in the main checkout and listed in the registry with
    its start; the process table shows a Claude Code session elsewhere and none of this
    repository. Kept, because the registry's session started before the folder was made. A
    registry session that started after it does not keep it, nor does one of another
    repository, and after 24 hours the other rules decide alone."""
    repo, lane, token, made = _fixture()
    elsewhere = _Repo("comet")
    table = _table((elsewhere.main, made - 60))  # the scan is not empty: only the registry speaks
    verdict = _with_sessions(repo, table, [(str(repo.main), made - 60)], after=3 * HOUR).judge(token)
    assert (verdict.offered, verdict.tier, verdict.refusal) == (False, "", "live_session"), verdict
    verdict = _with_sessions(repo, table, [(str(repo.main), made + 60)], after=3 * HOUR).judge(token)
    assert verdict.offered and verdict.tier == "safe", f"a session that began later did not make it: {verdict}"
    verdict = _with_sessions(repo, table, [(str(elsewhere.main), made - 60)], after=3 * HOUR).judge(token)
    assert verdict.offered, f"a session of another repository says nothing about this one: {verdict}"
    verdict = _with_sessions(repo, table, [(str(repo.main), made - 60)], after=25 * HOUR).judge(token)
    assert verdict.offered and verdict.tier == "safe", f"the lease ends after 24 hours: {verdict}"
    # Through discovery as well as set_session_dirs: the worker hands the sessions to both.
    eng = repo.engine(table, after=3 * HOUR)
    eng.discover([(str(repo.main), made - 60)], [str(repo.main)])
    assert eng.judge(token).refusal == "live_session"


def test_a_registry_session_with_no_start_keeps_the_folder() -> None:
    """A start that was not read is unknown, never "after": the registry row's start is 0 when
    the record had none, and a bare folder (the old hand-off) carries no start at all. Both keep
    a folder of their repository inside the 24 hours."""
    repo, lane, token, made = _fixture()
    elsewhere = _Repo("comet")
    table = _table((elsewhere.main, made - 60))
    for sessions in ([(str(repo.main), 0.0)], [(str(repo.main), None)], [str(repo.main)], [(str(lane.parent), 0.0)]):
        verdict = _with_sessions(repo, table, list(sessions), after=3 * HOUR).judge(token)
        assert verdict.refusal == "live_session", (sessions, verdict)
    assert _with_sessions(repo, table, [str(repo.main)], after=25 * HOUR).judge(token).offered


def test_a_claude_process_whose_folder_cannot_be_read_keeps_every_young_folder() -> None:
    """A Claude Code process whose folder is unreadable could be a session of any repository, of
    unknown start: every worktree under 24 hours old is kept. The control: the same process with
    its folder in another repository keeps nothing."""
    repo, lane, token, made = _fixture()
    elsewhere = _Repo("comet")
    table = _table((elsewhere.main, made - 60))
    assert repo.engine(table, after=3 * HOUR).judge(token).offered, "the control"
    table._procs[7000]["cwd"] = None  # noqa: SLF001
    verdict = repo.engine(table, after=3 * HOUR).judge(token)
    assert verdict.refusal == "live_session", verdict
    assert repo.engine(table, after=25 * HOUR).judge(token).offered, "past 24 hours the other rules decide"


class _ScanFails(StaticTable):
    """Rule 8's walk lists the table; the session scan's own listing fails."""

    def pids(self) -> Any:
        if sys._getframe(1).f_code.co_name == "_scan_live_sessions":  # noqa: SLF001
            raise OSError("planted")
        return super().pids()


def test_a_scan_that_fails_or_is_empty_while_the_registry_lists_a_session_keeps_young_folders() -> None:
    """The registry lists a live session, of another repository and with a known start, but the
    process scan fails or shows no Claude Code process at all: the scan is wrong about what
    lives, so every worktree under 24 hours old is kept. The controls: the scan seeing that
    session keeps nothing, and with no registry session an empty scan keeps nothing."""
    repo, lane, token, made = _fixture()
    elsewhere = _Repo("comet")
    sessions = [(str(elsewhere.main), made - 60)]
    verdict = _with_sessions(repo, _table(), sessions, after=3 * HOUR).judge(token)
    assert verdict.refusal == "live_session", f"an empty scan: {verdict}"
    verdict = _with_sessions(repo, _ScanFails(_table()._procs), sessions, after=3 * HOUR).judge(token)  # noqa: SLF001
    assert verdict.refusal == "live_session", f"a failed scan: {verdict}"
    verdict = _with_sessions(repo, _table((elsewhere.main, made - 60)), sessions, after=3 * HOUR).judge(token)
    assert verdict.offered, f"the control: the scan sees the registry's session: {verdict}"
    assert _with_sessions(repo, _table(), [], after=3 * HOUR).judge(token).offered, "the control: no session at all"
    assert _with_sessions(repo, _table(), sessions, after=25 * HOUR).judge(token).offered, "past 24 hours"


def test_the_registry_session_keeps_the_folder_at_the_move() -> None:
    """The Trash callback runs only on the fresh verdict at the move: the sessions handed in
    just before it keep the folder, and the stand-in Trash is never called."""
    repo, lane, token, made = _fixture()
    elsewhere = _Repo("comet")
    eng = repo.engine(_table((elsewhere.main, made - 60)), after=3 * HOUR)
    assert eng.judge(token).offered
    eng.set_session_dirs([(str(repo.main), made - 60)])
    moved: list[str] = []
    for allow in (None, ("safe", "yours", "local", "work")):
        result = worktrees_trash.trash(token, engine=eng, allow=allow, trasher=lambda p: moved.append(p) or p)
        assert (result.outcome, result.refusal, moved) == ("refused", "live_session", []), (allow, result)


def test_a_session_folder_that_is_the_worktree_is_still_in_use() -> None:
    """The session folders keep their other meaning: a registry session whose folder IS the
    worktree marks it in use (rule 8), with or without a start."""
    repo, lane, token, made = _fixture()
    for session in ((str(lane), made + 60), str(lane)):
        eng = repo.engine(_table(), after=30 * HOUR)
        eng.discover([session], [str(repo.main)])
        verdict = eng.judge(token)
        assert not verdict.offered and dict(verdict.checks).get("no_process") is False, (session, verdict)


# -- a session above the repository (SPEC 17.11) ------------------------------------------------
#
# A session started in a folder that holds the repository is in no repository itself, or in
# another one, so "of the same repository" did not see it. Yet it makes worktrees here with
# ``git -C`` and its agents work in them with no process inside. Its folder holding the
# repository is what ties it to the repository: the acceptance check of 6 December 2026 found
# that the case the rule was asked for (an agent whose session's folder is elsewhere) was the
# one it did not cover.


def test_a_session_in_a_folder_above_the_repository_keeps_the_folder() -> None:
    """The process table's side: a Claude Code process whose folder holds the repository and
    that started before the worktree was made. Kept, with the session rule's reason, from the
    folder right above the main checkout, from two levels up and from the root. A folder that
    is itself another repository and holds this one counts the same way."""
    repo, lane, token, made = _fixture()
    control = repo.engine(_table(), after=3 * HOUR).judge(token)
    assert control.offered and control.tier == "safe", control  # every other rule would let it go
    for above in (repo.main.parent, repo.top, Path("/")):
        verdict = repo.engine(_table((above, made - 60)), after=3 * HOUR).judge(token)
        assert (verdict.offered, verdict.tier, verdict.refusal) == (False, "", "live_session"), (str(above)[-12:], verdict)
    verdict = repo.engine(_table((repo.main.parent, None)), after=3 * HOUR).judge(token)
    assert verdict.refusal == "live_session", f"a start that was not read is unknown, never after: {verdict}"
    _git(repo.top, "init", "-q", "-b", "main")  # the folder above is now a repository of its own
    verdict = repo.engine(_table((repo.top, made - 60)), after=3 * HOUR).judge(token)
    assert verdict.refusal == "live_session", f"a session of an outer repository that holds this one: {verdict}"


def test_a_registry_session_above_the_repository_keeps_the_folder() -> None:
    """The registry's side, while the process table shows a session elsewhere and none here: a
    registry session whose folder holds the repository keeps the folder inside the 24 hours,
    with a start that was read or not; one that started later does not keep it, and after 24
    hours the other rules decide alone."""
    repo, lane, token, made = _fixture()
    elsewhere = _Repo("comet")
    table = _table((elsewhere.main, made - 60))  # the scan is not empty: only the registry speaks
    above = str(repo.main.parent)
    verdict = _with_sessions(repo, table, [(above, made - 60)], after=3 * HOUR).judge(token)
    assert (verdict.offered, verdict.tier, verdict.refusal) == (False, "", "live_session"), verdict
    verdict = _with_sessions(repo, table, [above], after=3 * HOUR).judge(token)
    assert verdict.refusal == "live_session", f"a start that was not read is unknown, never after: {verdict}"
    verdict = _with_sessions(repo, table, [(above, made + 60)], after=3 * HOUR).judge(token)
    assert verdict.offered and verdict.tier == "safe", f"a session that began later did not make it: {verdict}"
    verdict = _with_sessions(repo, table, [(above, made - 60)], after=25 * HOUR).judge(token)
    assert verdict.offered and verdict.tier == "safe", f"the lease ends after 24 hours: {verdict}"


def test_a_session_above_that_started_after_the_folder_was_made_does_not_keep_it() -> None:
    """The start counts for a session above as for one inside: a process that began after the
    worktree existed did not make it."""
    repo, lane, token, made = _fixture()
    verdict = repo.engine(_table((repo.main.parent, made + 60)), after=3 * HOUR).judge(token)
    assert verdict.offered and verdict.tier == "safe", verdict


def test_a_folder_beside_the_repository_is_not_above_it() -> None:
    """Above is upward only and on a path boundary. A session in a folder beside the one that
    holds the repository, in a folder whose name that one begins with, in a folder beside the
    main checkout whose name the checkout's begins with, in another repository or in the folder
    above that other repository holds nothing of this one. Each is tried in both sources."""
    repo, lane, token, made = _fixture()
    beside = repo.top / "work-notes"   # beside "work", which holds the repository
    prefix = repo.top / "wor"          # "work" begins with it: not on a path boundary
    cousin = repo.main.parent / "orb"  # beside the main checkout "orbit", which begins with it
    for folder in (beside, prefix, cousin):
        folder.mkdir(parents=True, exist_ok=True)
    elsewhere = _Repo("comet")
    table = _table((elsewhere.main, made - 60))
    for folder in (beside, prefix, cousin, elsewhere.main, elsewhere.main.parent):
        verdict = repo.engine(_table((folder, made - 60)), after=3 * HOUR).judge(token)
        assert verdict.offered and verdict.tier == "safe", (folder.name, "process", verdict)
        verdict = _with_sessions(repo, table, [(str(folder), made - 60)], after=3 * HOUR).judge(token)
        assert verdict.offered and verdict.tier == "safe", (folder.name, "registry", verdict)


def _outside_lane(repo: _Repo) -> tuple[Path, str, float]:
    """A worktree of *repo* in a folder of its own, outside the folder that holds the repository."""
    outside = Path(tempfile.mkdtemp(prefix="wtl-out-")).resolve()
    _TEMPS.append(outside)
    lane = outside / "lane-out"
    _git(repo.main, "worktree", "add", "-q", "-b", "lane-out", str(lane), "main")
    return lane, token_for(_admin(lane)), _created(lane)


def test_a_session_that_holds_the_worktree_or_the_repository_keeps_a_worktree_placed_outside() -> None:
    """The two things a session's folder can hold are read apart. The worktree lies in a folder
    of its own, outside the one that holds the repository: a session in that folder holds the
    worktree and not the repository, a session above the main checkout holds the repository and
    not the worktree, and each keeps it, in both sources. A session in a third folder holds
    neither and says nothing."""
    repo = _Repo()
    lane, token, made = _outside_lane(repo)
    elsewhere = _Repo("comet")
    quiet = _table((elsewhere.main, made - 60))  # the scan is not empty: only the registry speaks
    control = repo.engine(_table(), after=3 * HOUR).judge(token)
    assert control.tier and control.refusal != "live_session", f"it could go but for the session rule: {control}"
    for holder in (lane.parent, repo.main.parent):
        verdict = repo.engine(_table((holder, made - 60)), after=3 * HOUR).judge(token)
        assert (verdict.tier, verdict.refusal) == ("", "live_session"), (holder.name, "process", verdict)
        verdict = _with_sessions(repo, quiet, [(str(holder), made - 60)], after=3 * HOUR).judge(token)
        assert (verdict.tier, verdict.refusal) == ("", "live_session"), (holder.name, "registry", verdict)
    third = elsewhere.main.parent
    verdict = repo.engine(_table((third, made - 60)), after=3 * HOUR).judge(token)
    assert verdict.tier == control.tier and verdict.refusal == control.refusal, verdict
    verdict = _with_sessions(repo, quiet, [(str(third), made - 60)], after=3 * HOUR).judge(token)
    assert verdict.tier == control.tier and verdict.refusal == control.refusal, verdict


def test_a_registry_folder_given_through_a_link_is_read_where_it_leads() -> None:
    """The registry records a session's folder as it was typed: a link to the folder that holds
    the repository is that folder."""
    repo, lane, token, made = _fixture()
    elsewhere = _Repo("comet")
    link = repo.top / "link-to-work"
    os.symlink(str(repo.main.parent), str(link))
    verdict = _with_sessions(repo, _table((elsewhere.main, made - 60)), [(str(link), made - 60)], after=3 * HOUR).judge(token)
    assert (verdict.offered, verdict.tier, verdict.refusal) == (False, "", "live_session"), verdict


def test_a_registry_session_of_an_outer_repository_keeps_the_folder() -> None:
    """The registry's side of the outer repository: the folder above is a repository of its own,
    so the session is "of another repository", and its folder still holds this one."""
    repo, lane, token, made = _fixture()
    elsewhere = _Repo("comet")
    _git(repo.top, "init", "-q", "-b", "main")
    verdict = _with_sessions(repo, _table((elsewhere.main, made - 60)), [(str(repo.top), made - 60)], after=3 * HOUR).judge(token)
    assert (verdict.offered, verdict.tier, verdict.refusal) == (False, "", "live_session"), verdict


def test_every_session_of_the_walk_is_read_not_only_the_last() -> None:
    """Two Claude Code processes, one above the repository and one elsewhere, in both orders of
    the process list: the one above decides, by its own start."""
    repo, lane, token, made = _fixture()
    elsewhere = _Repo("comet")
    early, late = (repo.main.parent, made - 60), (elsewhere.main, made + 60)
    for order in ((early, late), (late, early)):
        verdict = repo.engine(_table(*order), after=3 * HOUR).judge(token)
        assert verdict.refusal == "live_session", ([f.name for f, _ in order], verdict)
    early, late = (elsewhere.main, made - 60), (repo.main.parent, made + 60)
    for order in ((early, late), (late, early)):
        verdict = repo.engine(_table(*order), after=3 * HOUR).judge(token)
        assert verdict.offered and verdict.tier == "safe", ([f.name for f, _ in order], verdict)


class _ShortSecondList:
    """A table whose first listing answers and whose later ones come back short, as a reader
    that failed without raising: *later* is what they hold (nothing by default). Everything
    else is the table it wraps."""

    def __init__(self, inner: StaticTable, later: tuple[int, ...] = ()) -> None:
        self._inner = inner
        self._later = later
        self.listed = 0

    def pids(self) -> Any:
        self.listed += 1
        return self._inner.pids() if self.listed == 1 else self._later

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


def test_a_process_list_that_comes_back_short_at_the_session_walk_keeps_the_folder() -> None:
    """Rule 8's listing answered and the session walk's own came back short: empty, or with
    other processes in it and neither the panel's own nor the session's. A list without the
    panel's own process is a walk that failed, so a session of unknown repository and start,
    never "no session at all": whatever its length."""
    repo, lane, token, made = _fixture()
    for later in ((), (8000,), (8000, 8001)):  # 8000 and 8001 are the plain processes of the fixture table
        table = _ShortSecondList(_table((repo.main.parent, made - 60), other=(repo.trash, repo.trash)), later)
        assert {8000, 8001} <= set(table._inner.pids()) and os.getpid() not in later  # noqa: SLF001
        eng = repo.engine(table, after=3 * HOUR)  # type: ignore[arg-type]
        table.listed = 0  # count from the judge: its first listing is rule 8's, its second the walk's
        verdict = eng.judge(token)
        assert table.listed == 2, (later, table.listed)
        assert (verdict.offered, verdict.tier, verdict.refusal) == (False, "", "live_session"), (later, verdict)


def test_two_spellings_of_one_name_are_one_folder() -> None:
    """APFS takes the composed and the decomposed spelling of a name for one folder, and a path
    keeps whichever spelling was typed: both fold to one. An engine on such a folder keeps a
    worktree for a registry session that names the repository in the other spelling."""
    import unicodedata

    from cc_usage_widget import worktrees

    decomposed = "Cafe" + chr(0x301)  # e and a combining acute accent
    composed = unicodedata.normalize("NFC", decomposed)
    assert composed != decomposed and len(composed) == len(decomposed) - 1
    assert worktrees._fold(f"/p/{composed}/r") == worktrees._fold(f"/p/{decomposed}/r")  # noqa: SLF001
    assert worktrees._fold("/p/Cafe/r") != worktrees._fold(f"/p/{composed}/r")  # noqa: SLF001
    assert worktrees._fold("/P/Work/R") == worktrees._fold("/p/work/r")  # noqa: SLF001  (case, on the plain-letter path)
    assert worktrees._fold(f"/p/{composed.upper()}/r") == worktrees._fold(f"/p/{decomposed}/r")  # noqa: SLF001  (case, with an accent)
    marks = "a" + chr(0x345) + chr(0x301)  # two marks whose order the composed spelling changes
    recomposed = unicodedata.normalize("NFC", marks)
    assert recomposed != marks
    assert worktrees._fold(f"/p/{marks}/r") == worktrees._fold(f"/p/{recomposed}/r")  # noqa: SLF001
    repo = _Repo(composed)
    lane = repo.add()
    token, made = token_for(_admin(lane)), _created(lane)
    other_spelling = str(repo.main.parent / decomposed)
    if not os.path.isdir(other_spelling):  # a volume that tells the two spellings apart: nothing to read
        print("note: this volume tells the two spellings apart: the registry half was not read")
        return
    elsewhere = _Repo("comet")
    verdict = _with_sessions(repo, _table((elsewhere.main, made - 60)), [(other_spelling, made - 60)],
                             after=3 * HOUR).judge(token)
    assert verdict.refusal == "live_session", verdict


def test_a_session_folder_typed_in_another_case_is_the_same_folder() -> None:
    """APFS is case-insensitive by default and a path keeps the case that was typed: a registry
    session above the repository whose folder is spelled in the other case holds it all the
    same. On a volume that tells the two spellings apart there is nothing to read."""
    repo, lane, token, made = _fixture()
    typed = str(repo.main.parent)
    other_case = typed.swapcase()
    if other_case == typed or not os.path.isdir(other_case):
        print("note: this volume tells the two cases apart, or the path has no letters: nothing was read")
        return
    elsewhere = _Repo("comet")
    verdict = _with_sessions(repo, _table((elsewhere.main, made - 60)), [(other_case, made - 60)], after=3 * HOUR).judge(token)
    assert (verdict.offered, verdict.tier, verdict.refusal) == (False, "", "live_session"), verdict


def test_the_sentence_at_the_move_names_a_session_above_too() -> None:
    """The person asks why a folder stays that no session of its repository made: the sentence
    says the session may be one of a folder above, and no path is printed."""
    from cc_usage_widget import bswap_cli

    repo, lane, token, made = _fixture()
    eng = repo.engine(_table((repo.main.parent, made - 60)), after=3 * HOUR)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = bswap_cli._cmd_worktrees_why([token], engine_factory=lambda: eng)  # noqa: SLF001
    said = " ".join(out.getvalue().split())
    assert rc == 0, out.getvalue()
    assert ("It was made in a live session of this repository, or of a folder that holds the repository or this "
            "folder, less than 24 hours ago, and that session may still need it.") in said, said
    assert str(repo.top) not in out.getvalue(), "a path reached the why output"


# ---------------------------------------------------------------------------------------------


def _tests() -> list[tuple[str, Any]]:
    items = [(name, obj) for name, obj in globals().items() if name.startswith("test_") and callable(obj)]
    return sorted(items, key=lambda pair: pair[1].__code__.co_firstlineno)


def _uncollected_tests(collected: list[tuple[str, Any]]) -> list[str]:
    try:
        source = Path(__file__).read_text(encoding="utf-8")
    except OSError:  # pragma: no cover
        return []
    declared = re.findall(r"^def (test_\w+)", source, re.MULTILINE)
    found = {name for name, _ in collected}
    return [name for name in declared if name not in found]


def main() -> int:
    failures: list[str] = []
    tests = _tests()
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
        for top in _TEMPS:
            shutil.rmtree(top, ignore_errors=True)
        shutil.rmtree(_GIT_HOME, ignore_errors=True)
    total = len(tests)
    print(f"\n{total - len(failures)} passed, {len(failures)} failed, out of {total}")
    if failures:
        print("failed: " + ", ".join(failures))
    orphans = _uncollected_tests(tests)
    if orphans:
        print("ERROR: tests never collected: " + ", ".join(orphans))
    return 1 if (failures or orphans) else 0


if __name__ == "__main__":
    raise SystemExit(main())
