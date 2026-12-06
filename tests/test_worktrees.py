"""Worktrees, the engine: :mod:`cc_usage_widget.worktrees` (``SPEC-CAPACITY.md`` section 14).

What each test defends, and why it matters to the person whose work sits in those folders:

* discovery finds every layout from git's own files and never lists a main checkout, so the
  view counts what exists and not what one app remembers (14.2);
* each state reads its own phrase, in the order of 14.3, so the rows say what could be lost;
* the state reader stays inside its budget, treats a time-out as unknown, reads a worktree
  again only when its key moved, and keeps no memory of worktrees that are gone (14.6);
* the rule for the Trash (14.4): one fixture per rule, each broken ALONE, and each refused
  with its own code. The check covers the whole folder, because the move reaches the whole
  folder;
* sizes count a clone as 0 and a copy as its size (14.7);
* no path, branch name, lock text or file name reaches anything published (14.2).

SAFETY. Every repository here is one this file creates under ``tempfile.mkdtemp`` with its
own identity and no config of the person (``GIT_CONFIG_GLOBAL=/dev/null``,
``GIT_CONFIG_NOSYSTEM=1``). The process table is a :class:`~cc_usage_widget.procs.StaticTable`
with invented pids; nothing is signalled and nothing moves. Names are synthetic.

Run directly::

    CC_USAGE_WIDGET_NO_REVEAL=1 ~/.local/share/uv/tools/claude-swap/bin/python tests/test_worktrees.py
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
from dataclasses import fields, is_dataclass, replace
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")  # never open Finder or the Trash from a test

_GIT_HOME = tempfile.mkdtemp(prefix="wt-gitcfg-")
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

from cc_usage_widget import worktrees  # noqa: E402
from cc_usage_widget.procs import StaticTable  # noqa: E402
from cc_usage_widget.worktrees import WorktreeEngine, token_for  # noqa: E402

LATER = 3 * 3600.0
"""The engine's clock runs three hours ahead, so a fixture made a second ago is not recent."""
CANARY = "WT_CANARY_4K9_do_not_leak"
_TEMPS: list[Path] = []


def _later() -> float:
    return time.time() + LATER


def _git(cwd: Path | str, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, (args, done.stderr)
    return done.stdout


class _Table(StaticTable):
    """A process table of invented pids; this process's own folder is readable unless asked."""

    def __init__(self, dirs: dict[int, str] | None = None, *, blind: bool = False) -> None:
        procs: dict[int, dict[str, Any]] = {} if blind else {os.getpid(): {"cwd": "/", "start_us": 1}}
        for pid, folder in (dirs or {}).items():
            procs[pid] = {"cwd": folder, "start_us": 1}
        super().__init__(procs)

    def add(self, pid: int, folder: str) -> None:
        self._procs[int(pid)] = {"cwd": folder, "start_us": 1}


class _Repo:
    """A throwaway repository with ``origin/HEAD`` at main, under a fresh temporary folder."""

    def __init__(self, *, parent: str = "work", name: str = "orbit") -> None:
        self.top = Path(tempfile.mkdtemp(prefix="wt-")).resolve()
        _TEMPS.append(self.top)
        self.main = self.top / parent / name
        self.main.mkdir(parents=True)
        _git(self.main, "init", "-q", "-b", "main")
        (self.main / ".gitignore").write_text("node_modules/\n.env\n*.log\n.DS_Store\n__pycache__/\n")
        (self.main / "README.md").write_text("orbit\n")
        _git(self.main, "add", "-A")
        _git(self.main, "commit", "-q", "-m", "first")
        _git(self.main, "update-ref", "refs/remotes/origin/main", "HEAD")
        _git(self.main, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
        self.trash = self.top / "Trash"
        self.trash.mkdir()
        self.codex = self.top / "codex"
        self._n = 0

    def add(self, rel: str, *, branch: str | None = None, detach: bool = False, caches: bool = True) -> Path:
        """A worktree at *rel* (under the main checkout, or absolute), merged into main, holding
        only regenerable caches among its ignored files."""
        self._n += 1
        path = Path(rel) if rel.startswith("/") else self.main / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if detach:
            _git(self.main, "worktree", "add", "-q", "--detach", str(path), "main")
        else:
            _git(self.main, "worktree", "add", "-q", "-b", branch or f"lane-{self._n}", str(path), "main")
        if caches:
            (path / "node_modules" / "pkg").mkdir(parents=True)
            (path / "node_modules" / "pkg" / "index.js").write_text("x\n")
            (path / ".DS_Store").write_bytes(b"\0")
        return path

    def engine(self, *, table: Any = None, sessions: tuple[str, ...] | None = None,
               processes: tuple[str, ...] = (), leased: tuple[str, ...] = (), **kw: Any) -> WorktreeEngine:
        kw.setdefault("clock", _later)
        kw.setdefault("codex_root", str(self.codex))
        kw.setdefault("trash_dir", str(self.trash))
        eng = WorktreeEngine(table=table if table is not None else _Table(), **kw)
        # With no sessions named, the repository is found through a process folder: a registry
        # session the process table does not show keeps every folder under 24 hours old (SPEC 17.6).
        if sessions is None:
            eng.discover([], [str(self.main), *processes], app_leased=leased)
        else:
            eng.discover(list(sessions), list(processes), app_leased=leased)
        return eng


def _admin(path: Path) -> str:
    text = (path / ".git").read_text().strip()
    assert text.startswith("gitdir:"), text
    return os.path.normpath(os.path.join(str(path), text[len("gitdir:"):].strip()))


def _token(path: Path) -> str:
    return token_for(_admin(path))


def _failing(verdict: worktrees.WorktreeVerdict) -> list[str]:
    return [rule for rule, outcome in verdict.checks if outcome is not True]


def _item(snapshot: worktrees.WorktreeSnapshot, name: str) -> worktrees.Worktree:
    found = [w for w in snapshot.items if w.name == name]
    assert len(found) == 1, (name, [w.name for w in snapshot.items])
    return found[0]


def _set_mtime(path: Path, when: float) -> None:
    os.utime(path, (when, when))


# ---------------------------------------------------------------------------
# One shared repository for the rule tests: a worktree per rule, each broken one way.
# ---------------------------------------------------------------------------

_RULES: dict[str, Any] = {}


def _rules() -> dict[str, Any]:
    if _RULES:
        return _RULES
    repo = _Repo()
    wt = {name: repo.add(f".claude/worktrees/{name}") for name in (
        "control", "symlink", "elsewhere", "locked", "leased", "dirty", "untracked", "status", "ahead",
        "env", "notes", "nested", "nestrepo", "nestbare", "mount", "inproc", "b1", "b10", "touched", "admin",
        "volume",
    )}
    wt["detached"] = repo.add(".claude/worktrees/detached", detach=True)
    wt["hand"] = repo.add(".worktrees/hand")
    tok = {name: _token(path) for name, path in wt.items()}  # before any .git is rewritten
    # 1. a symlink where the folder was
    real = repo.top / "moved" / "symlink-real"
    real.parent.mkdir()
    os.rename(wt["symlink"], real)
    os.symlink(real, wt["symlink"])
    # 1. a .git that names another worktree's admin folder
    (wt["elsewhere"] / ".git").write_text(f"gitdir: {_admin(wt['control'])}\n")
    _git(repo.main, "worktree", "lock", "--reason", "kept for a reason", str(wt["locked"]))
    (wt["dirty"] / "README.md").write_text("orbit, edited\n")
    (wt["untracked"] / "draft.txt").write_text("new\n")
    (wt["ahead"] / "README.md").write_text("orbit, ahead\n")
    _git(wt["ahead"], "commit", "-q", "-am", "ahead")
    (wt["detached"] / "README.md").write_text("orbit, detached\n")
    _git(wt["detached"], "commit", "-q", "-am", "detached")
    (wt["env"] / ".env").write_text("TOKEN=x\n")
    (wt["notes"] / "build.log").write_text("work\n")
    repo.add(str(wt["nested"] / "node_modules" / "inner"), caches=False)
    _git(repo.main, "init", "-q", str(wt["nestrepo"] / "node_modules" / "vendored"))
    inner = repo.add(str(wt["nestbare"] / "node_modules" / "inner"), caches=False)
    (inner / ".git").unlink()  # still registered, but no .git for the walk to see
    (wt["inproc"] / "src").mkdir()
    _RULES.update(repo=repo, wt=wt, tok=tok)
    return _RULES


def _judge_one(name: str, **kw: Any) -> worktrees.WorktreeVerdict:
    fx = _rules()
    eng = fx["repo"].engine(**kw)
    return eng.judge(fx["tok"][name])


def test_the_control_is_offered_with_every_rule_holding() -> None:
    """Without it, every refusal below could come from a fixture that is broken in more than
    one way: the control passes all ten rules, caches (node_modules, .DS_Store) and all."""
    verdict = _judge_one("control")
    assert verdict.offered and verdict.refusal == "", verdict
    assert [rule for rule, _ in verdict.checks] == list(worktrees.TRASH_RULES), verdict.checks
    assert _failing(verdict) == [], verdict.checks
    assert (verdict.repo, verdict.name) == ("orbit", "control"), verdict


def test_rule1_a_symlink_where_the_folder_was_is_refused() -> None:
    """A move through a link would take the link's target: whatever that is, nobody judged it."""
    verdict = _judge_one("symlink")
    assert (verdict.offered, verdict.refusal) == (False, "not_a_worktree"), verdict
    assert verdict.check("registered") is False, verdict.checks


def test_rule1_a_git_file_that_points_elsewhere_is_refused() -> None:
    """Every other rule reads git through this folder's .git: pointing at another worktree's
    admin folder, they would describe that one."""
    verdict = _judge_one("elsewhere")
    assert (verdict.offered, verdict.refusal) == (False, "not_a_worktree"), verdict
    assert verdict.check("registered") is False, verdict.checks


def test_rule2_a_worktree_made_by_hand_is_refused() -> None:
    """``.worktrees/`` is the owner's own place (SPEC 14.3): only Claude Code's folder counts."""
    verdict = _judge_one("hand")
    assert (verdict.offered, verdict.refusal) == (False, "maker"), verdict
    assert _failing(verdict) == ["maker"], verdict.checks


def test_rule3_a_locked_worktree_is_refused() -> None:
    verdict = _judge_one("locked")
    assert (verdict.offered, verdict.refusal) == (False, "locked"), verdict
    assert _failing(verdict) == ["unlocked"], verdict.checks


def test_rule3_a_leased_worktree_is_refused() -> None:
    """The desktop app keeps it for a session that may come back to it."""
    fx = _rules()
    verdict = _judge_one("leased", leased=(str(fx["wt"]["leased"]),))
    assert (verdict.offered, verdict.refusal) == (False, "leased"), verdict
    assert _failing(verdict) == ["unlocked"], verdict.checks


def test_rule4_an_edited_file_is_refused() -> None:
    verdict = _judge_one("dirty")
    assert (verdict.offered, verdict.refusal) == (False, "changes"), verdict
    assert _failing(verdict) == ["status_clean"], verdict.checks


def test_rule4_an_untracked_file_is_refused() -> None:
    """A new file nobody added is the newest work there is; ``--untracked-files=all`` sees it
    even inside a new folder."""
    verdict = _judge_one("untracked")
    assert (verdict.offered, verdict.refusal) == (False, "changes"), verdict
    assert _failing(verdict) == ["status_clean"], verdict.checks


def test_rule4_a_status_that_exits_non_zero_is_unknown_not_clean() -> None:
    """The plugin's one check passed an unreadable status as clean (SPEC 14.1)."""
    fx = _rules()
    target = str(fx["wt"]["status"])

    def runner(args: Any, cwd: str, timeout: float) -> Any:
        if cwd == target and "status" in args and "--ignored=matching" not in args:
            return 128, ""
        return worktrees.default_runner(args, cwd, timeout)

    verdict = _judge_one("status", runner=runner)
    assert (verdict.offered, verdict.refusal) == (False, "status_unreadable"), verdict
    assert _failing(verdict) == ["status_clean"] and verdict.check("status_clean") is None, verdict.checks


def test_rule4_a_corrupted_git_file_is_never_offered() -> None:
    """A .git file that names nothing: git cannot read it, and neither does the rule."""
    repo = _Repo()
    path = repo.add(".claude/worktrees/broken")
    token = _token(path)
    (path / ".git").write_text("gitdir: \n")
    eng = repo.engine()
    verdict = eng.judge(token)
    assert verdict.offered is False and verdict.refusal == "not_a_worktree", verdict
    assert _item(eng.read_slice(100.0), "broken").state == "unknown"


def test_rule5_commits_not_in_main_are_refused() -> None:
    verdict = _judge_one("ahead")
    assert (verdict.offered, verdict.refusal) == (False, "not_merged"), verdict
    assert _failing(verdict) == ["merged"], verdict.checks


def test_rule5_a_detached_head_with_its_own_commit_is_refused() -> None:
    """Its commit is on no branch: the folder's registration is the only thing that keeps it."""
    verdict = _judge_one("detached")
    assert (verdict.offered, verdict.refusal) == (False, "not_merged"), verdict
    assert _failing(verdict) == ["merged"], verdict.checks


def test_rule6_an_ignored_env_file_is_refused() -> None:
    """Emptying the Trash would take a secret nobody can regenerate."""
    verdict = _judge_one("env")
    assert (verdict.offered, verdict.refusal) == (False, "ignored_files"), verdict
    assert _failing(verdict) == ["ignored_caches"], verdict.checks


def test_rule6_an_ignored_file_that_is_not_a_cache_is_refused() -> None:
    verdict = _judge_one("notes")
    assert (verdict.offered, verdict.refusal) == (False, "ignored_files"), verdict
    assert _failing(verdict) == ["ignored_caches"], verdict.checks


def test_rule7_a_worktree_nested_inside_is_refused() -> None:
    """Hidden in an ignored cache folder, where status and the ignored list both pass: the move
    would take the inner worktree with it."""
    verdict = _judge_one("nested")
    assert (verdict.offered, verdict.refusal) == (False, "nested"), verdict
    assert _failing(verdict) == ["not_nested"], verdict.checks


def test_rule7_a_repository_nested_inside_is_refused() -> None:
    """A plain repository vendored inside an ignored cache folder: its own history would go."""
    verdict = _judge_one("nestrepo")
    assert (verdict.offered, verdict.refusal) == (False, "nested"), verdict
    assert _failing(verdict) == ["not_nested"], verdict.checks


def test_rule7_a_registered_folder_inside_without_its_git_file_is_refused() -> None:
    """Git still lists a worktree whose folder sits inside this one: the walk sees no .git, the
    registration does."""
    verdict = _judge_one("nestbare")
    assert (verdict.offered, verdict.refusal) == (False, "nested"), verdict
    assert _failing(verdict) == ["not_nested"], verdict.checks


def test_rule7_a_mount_point_inside_is_refused() -> None:
    """A disk mounted inside would go along, or fail halfway through."""
    fx = _rules()
    mounted = str(fx["wt"]["mount"] / "node_modules")

    def lstat(path: str) -> os.stat_result:
        st = os.lstat(path)
        if path == mounted:
            values = list(st)
            values[2] = st.st_dev + 1
            return os.stat_result(values)
        return st

    verdict = _judge_one("mount", lstat=lstat)
    assert (verdict.offered, verdict.refusal) == (False, "nested"), verdict
    assert _failing(verdict) == ["not_nested"], verdict.checks


def test_rule8_a_process_working_inside_is_refused() -> None:
    fx = _rules()
    table = _Table({424242: str(fx["wt"]["inproc"] / "src")})
    verdict = _judge_one("inproc", table=table)
    assert (verdict.offered, verdict.refusal) == (False, "in_use"), verdict
    assert _failing(verdict) == ["no_process"], verdict.checks


def test_rule8_compares_on_a_path_boundary() -> None:
    """A process in ``b10`` is not inside ``b1``: a prefix test would keep b1 for nothing, and
    the reverse mistake would offer b10 while someone works in it."""
    fx = _rules()
    table = _Table({424243: str(fx["wt"]["b10"])})
    eng = fx["repo"].engine(table=table)
    near = eng.judge(_token(fx["wt"]["b1"]))
    held = eng.judge(_token(fx["wt"]["b10"]))
    assert near.offered, near.checks
    assert (held.offered, held.refusal) == (False, "in_use"), held


def test_rule8_a_panel_that_cannot_read_its_own_folder_offers_nothing() -> None:
    """Without its own folder in the table, an empty list of processes inside is a guess."""
    fx = _rules()
    eng = fx["repo"].engine(table=_Table(blind=True))
    verdict = eng.judge(_token(fx["wt"]["control"]))
    assert (verdict.offered, verdict.refusal) == (False, "panel_blind"), verdict
    snapshot = eng.read_slice(100.0)
    assert not any(w.offered for w in snapshot.items), [w for w in snapshot.items if w.offered]


def test_rule9_a_file_touched_just_now_is_refused() -> None:
    """Deep inside, where the folder's own time does not move: the walk covers the whole folder."""
    fx = _rules()
    deep = fx["wt"]["touched"] / "node_modules" / "pkg" / "index.js"
    _set_mtime(deep, _later() - 60)
    verdict = _judge_one("touched")
    assert (verdict.offered, verdict.refusal) == (False, "recent"), verdict
    assert _failing(verdict) == ["untouched"], verdict.checks


def test_rule9_a_fresh_change_in_the_admin_folder_is_refused() -> None:
    """A checkout or a commit writes HEAD and the index there, not in the folder."""
    fx = _rules()
    _set_mtime(Path(_admin(fx["wt"]["admin"])) / "HEAD", _later() - 60)
    verdict = _judge_one("admin")
    assert (verdict.offered, verdict.refusal) == (False, "recent"), verdict
    assert _failing(verdict) == ["untouched"], verdict.checks


def test_rule10_a_folder_on_another_volume_is_refused() -> None:
    """A move across volumes is a copy and a delete, not one rename."""
    fx = _rules()
    top = str(fx["wt"]["volume"])

    def lstat(path: str) -> os.stat_result:
        st = os.lstat(path)
        if path == top or path.startswith(top + "/"):
            values = list(st)
            values[2] = st.st_dev + 7
            return os.stat_result(values)
        return st

    verdict = _judge_one("volume", lstat=lstat)
    assert (verdict.offered, verdict.refusal) == (False, "other_volume"), verdict
    assert _failing(verdict) == ["same_volume"], verdict.checks


def test_an_unknown_token_is_refused_as_gone() -> None:
    fx = _rules()
    verdict = fx["repo"].engine().judge("wt:0000000000")
    assert (verdict.offered, verdict.refusal) == (False, "gone"), verdict


def test_a_worktree_moved_since_discovery_is_refused_as_changed() -> None:
    """``git worktree move`` after the panel found the folder: git's record now names another
    place, so the folder the panel would move is no longer the one it judged."""
    repo = _Repo()
    path = repo.add(".claude/worktrees/lane-a")
    token = _token(path)
    eng = repo.engine()
    assert eng.judge(token).offered, "the control: offered before the move"
    _git(repo.main, "worktree", "move", str(path), str(repo.main / ".claude" / "worktrees" / "lane-z"))
    verdict = eng.judge(token)
    assert (verdict.offered, verdict.refusal) == (False, "changed"), verdict
    assert verdict.check("registered") is False, verdict.checks


# -- the folder walk (rules 7 and 9): every route it cannot finish refuses ----------------


def _assert_walk_unread(verdict: worktrees.WorktreeVerdict) -> None:
    assert (verdict.offered, verdict.refusal) == (False, "status_unreadable"), verdict
    assert verdict.check("not_nested") is None and verdict.check("untouched") is None, verdict.checks


def test_walk_a_subfolder_that_cannot_be_listed_is_unread_not_clean() -> None:
    """Git only warns about a folder it cannot open and exits 0, so the walk is the one thing
    that keeps work inside such a folder out of the Trash. A rename needs no read permission
    inside: skipping the folder would move what nobody could look at."""
    if os.geteuid() == 0:
        print("  skipped: running as root, which lists a folder of mode 000 anyway")
        return
    repo = _Repo()
    path = repo.add(".claude/worktrees/lane-a")
    sealed = path / "node_modules" / "sealed"
    sealed.mkdir()
    (sealed / "work.js").write_text("x\n")
    eng = repo.engine()
    assert eng.judge(_token(path)).offered, "the control: offered while the folder can be listed"
    os.chmod(sealed, 0)
    try:
        verdict = eng.judge(_token(path))
    finally:
        os.chmod(sealed, 0o755)
    _assert_walk_unread(verdict)


def test_walk_an_entry_whose_lstat_fails_is_unread_not_clean() -> None:
    """One file the walk cannot stat could be the newest work in the folder, or a mount."""
    repo = _Repo()
    path = repo.add(".claude/worktrees/lane-a")
    blocked = str(path / "README.md")

    def lstat(p: str) -> os.stat_result:
        if p == blocked:
            raise PermissionError(13, "injected")
        return os.lstat(p)

    _assert_walk_unread(repo.engine(lstat=lstat).judge(_token(path)))
    assert repo.engine().judge(_token(path)).offered, "the control: the same folder with a working lstat"


def test_walk_the_folder_itself_unreadable_after_the_walk_is_unread() -> None:
    """The folder's own time is the last thing the walk reads; failing there, it knows nothing."""
    repo = _Repo()
    path = repo.add(".claude/worktrees/lane-a")
    top = str(path)
    seen = [0]

    def lstat(p: str) -> os.stat_result:
        if p == top:
            seen[0] += 1
            if seen[0] >= 2:  # the judge's first read of the folder works, the walk's last fails
                raise PermissionError(13, "injected")
        return os.lstat(p)

    _assert_walk_unread(repo.engine(lstat=lstat).judge(_token(path)))


def test_walk_past_its_entry_budget_is_unread_not_clean() -> None:
    """A walk cut short has not seen the rest of the folder: what it did not see is unknown."""
    fx = _rules()
    _assert_walk_unread(_judge_one("control", walk_entry_budget=3))


# -- rule 3: the desktop app's registry, read at discovery and again at the judge ---------


def _registry(listed: tuple[str, ...] = (), leased: tuple[str, ...] = ()) -> Any:
    return lambda: (tuple(listed), tuple(leased))


def test_rule3_no_registry_is_a_reading_and_the_control_is_offered() -> None:
    verdict = _judge_one("control", app_registry=_registry())
    assert verdict.offered and verdict.check("unlocked") is True, verdict


def test_rule3_the_registry_leases_one_folder_and_lists_another() -> None:
    """A leased folder is kept for a session that may come back. One the app only lists is kept
    too: the app tracks it (in use, archived, or waiting in its pool for a new session), and a
    pooled folder is clean, merged and idle, exactly what the other rules would let go."""
    fx = _rules()
    leased, listed = str(fx["wt"]["leased"]), str(fx["wt"]["control"])
    eng = fx["repo"].engine(app_registry=_registry((listed, leased), (leased,)))
    held = eng.judge(fx["tok"]["leased"])
    assert (held.offered, held.refusal) == (False, "leased"), held
    assert _failing(held) == ["unlocked"], held.checks
    pooled = eng.judge(fx["tok"]["control"])
    assert (pooled.offered, pooled.refusal) == (False, "leased"), pooled
    assert _failing(pooled) == ["unlocked"], pooled.checks
    snapshot = eng.read_slice(100.0)
    assert _item(snapshot, "leased").state == "leased", _item(snapshot, "leased")
    assert _item(snapshot, "control").maker == "claude_code", "listed by the app, made where Claude Code makes them"


def test_rule3_the_registry_leads_discovery_to_a_repository_nobody_else_does() -> None:
    repo = _Repo()
    path = repo.add(".claude/worktrees/lane-a")
    eng = repo.engine(sessions=(), app_registry=_registry((str(path),)))
    snapshot = eng.read_slice(100.0)
    assert [w.name for w in snapshot.items] == ["lane-a"] and snapshot.sources == ("app",), snapshot


def test_rule3_a_folder_the_app_lists_is_the_apps_with_or_without_a_lease() -> None:
    """The desktop app keeps a pool of worktrees for new sessions under the same
    .claude/worktrees as Claude Code's own. A pooled folder is clean, merged and idle: exactly
    what the rules would let go, and rule 2 (the place) cannot tell it from Claude Code's. So a
    folder the app's registry lists at all is kept by the app, lease or no lease, and one listed
    only after discovery is refused at the judge."""
    repo = _Repo()
    pooled = repo.add(".claude/worktrees/lane-pool")
    later = repo.add(".claude/worktrees/lane-later")
    control = repo.add(".claude/worktrees/lane-free")
    listed: list[str] = [str(pooled)]
    eng = repo.engine(app_registry=lambda: (tuple(listed), ()))
    snap = eng.read_slice(100.0)
    assert not _item(snap, "lane-pool").offered and _item(snap, "lane-pool").refusal == "leased", _item(snap, "lane-pool")
    verdict = eng.judge(_token(pooled))
    assert (verdict.offered, verdict.refusal) == (False, "leased"), verdict
    assert _item(snap, "lane-later").offered, "the control: not listed yet, it is offered"
    listed.append(str(later))  # the app takes it into its list after this engine's discovery
    verdict = eng.judge(_token(later))
    assert (verdict.offered, verdict.refusal) == (False, "leased"), verdict
    assert eng.judge(_token(control)).offered, "a folder the app does not list is still Claude Code's"


def test_rule3_a_registry_that_cannot_be_understood_offers_nothing() -> None:
    """A lease that could not be read is unknown, never "not leased" (S8)."""
    fx = _rules()
    for reader in (lambda: None, lambda: 1 / 0, lambda: ("x",)):
        eng = fx["repo"].engine(app_registry=reader)
        verdict = eng.judge(fx["tok"]["control"])
        assert (verdict.offered, verdict.refusal) == (False, "status_unreadable"), verdict
        assert _failing(verdict) == ["unlocked"] and verdict.check("unlocked") is None, verdict.checks
        snapshot = eng.read_slice(100.0)
        assert not any(w.offered for w in snapshot.items), [w.name for w in snapshot.items if w.offered]
        assert "the desktop app's list of worktrees could not be read" in snapshot.notes, snapshot.notes
    # A lock is a definite refusal: it wins over the unread lease half.
    locked = fx["repo"].engine(app_registry=lambda: None).judge(fx["tok"]["locked"])
    assert (locked.refusal, locked.check("unlocked")) == ("locked", False), locked


def test_rule3_a_lease_taken_after_discovery_is_seen_at_the_judge() -> None:
    """Discovery runs every 10 minutes; the click comes whenever it comes."""
    fx = _rules()
    leases: list[str] = []
    eng = fx["repo"].engine(app_registry=lambda: ((), tuple(leases)))
    assert eng.judge(fx["tok"]["control"]).offered, "the control: offered before the lease"
    leases.append(str(fx["wt"]["control"]))
    verdict = eng.judge(fx["tok"]["control"])
    assert (verdict.offered, verdict.refusal) == (False, "leased"), verdict


def test_the_default_registry_reader_follows_the_test_switch() -> None:
    """Under the test switch no engine reads the person's file; without it, the real reader."""
    assert os.environ.get("CC_USAGE_WIDGET_NO_REVEAL")
    eng = WorktreeEngine(table=_Table())
    assert eng._app_registry is not worktrees.read_app_registry and eng._app_registry() == ((), ())  # noqa: SLF001
    saved_env, saved_reader = os.environ.pop("CC_USAGE_WIDGET_NO_REVEAL"), worktrees.read_app_registry
    worktrees.read_app_registry = lambda path=None: (("/work/orbit-7c",), ())  # type: ignore[assignment]
    try:
        live = WorktreeEngine(table=_Table())
    finally:
        os.environ["CC_USAGE_WIDGET_NO_REVEAL"] = saved_env
        worktrees.read_app_registry = saved_reader  # type: ignore[assignment]
    assert live._app_registry() == (("/work/orbit-7c",), ()), "without the switch the real reader is the default"  # noqa: SLF001


def test_read_app_registry_reads_the_shapes_and_refuses_the_rest() -> None:
    top = Path(tempfile.mkdtemp(prefix="wt-reg-")).resolve()
    _TEMPS.append(top)

    def read(text: str | bytes | None) -> Any:
        target = top / "git-worktrees.json"
        if target.exists():
            target.unlink()
        if text is not None:
            target.write_bytes(text if isinstance(text, bytes) else text.encode())
        return worktrees.read_app_registry(str(target))

    assert read(None) == ((), ()), "no file: no registry, which is a reading"
    assert read('{"schemaVersion": 1, "worktrees": {}, "other": []}') == ((), ()), "the shape seen on a Mac"
    entries = ('{"worktrees": {"a": {"path": "/work/orbit/.claude/worktrees/lane-a", "leasedBy": "s-1"},'
               ' "b": {"path": "/work/orbit/.claude/worktrees/lane-b"},'
               ' "c": {"path": "/work/orbit/.claude/worktrees/lane-c", "leasedBy": null},'
               ' "d": {"path": "/work/orbit/.claude/worktrees/lane-d", "leasedBy": ""}}}')
    a, b, c, d = (f"/work/orbit/.claude/worktrees/lane-{x}" for x in "abcd")
    assert read(entries) == ((a, b, c, d), (a,)), read(entries)
    assert read('{"worktrees": [{"path": "/work/vega/wt", "leasedBy": "s-2"}]}') == (("/work/vega/wt",), ("/work/vega/wt",))
    for broken in ('{"worktrees": {', "[]", '{"other": 1}', '{"worktrees": 3}', '{"worktrees": [{"leasedBy": "s"}]}',
                   '{"worktrees": [{"path": ""}]}', '{"worktrees": [{"path": 7}]}', '{"worktrees": ["/work/x"]}',
                   '{"worktrees": [{"path": "/work/x", "leasedBy": 5}]}', b"\xff\xfe"):
        assert read(broken) is None, broken
    os.chmod(top / "git-worktrees.json", 0)
    try:
        if os.geteuid() != 0:
            assert worktrees.read_app_registry(str(top / "git-worktrees.json")) is None, "exists, cannot be read"
    finally:
        os.chmod(top / "git-worktrees.json", 0o644)


# -- rule 4: edits git status cannot see -------------------------------------------------


def test_rule4_edits_hidden_by_assume_unchanged_or_skip_worktree_are_refused() -> None:
    """Git status never reports an edited file flagged either way: a clean status proves
    nothing while one is flagged (S3)."""
    repo = _Repo()
    control = repo.add(".claude/worktrees/control")
    assumed = repo.add(".claude/worktrees/assumed")
    skipped = repo.add(".claude/worktrees/skipped")
    _git(assumed, "update-index", "--assume-unchanged", "README.md")
    (assumed / "README.md").write_text("orbit, hidden edit\n")
    _git(skipped, "update-index", "--skip-worktree", "README.md")
    (skipped / "README.md").write_text("orbit, hidden edit\n")
    assert _git(assumed, "status", "--porcelain") == "" == _git(skipped, "status", "--porcelain"), "status sees nothing"
    eng = repo.engine()
    for path in (assumed, skipped):
        verdict = eng.judge(_token(path))
        assert (verdict.offered, verdict.refusal) == (False, "status_unreadable"), (path.name, verdict)
        assert _failing(verdict) == ["status_clean"] and verdict.check("status_clean") is None, verdict.checks
    assert eng.judge(_token(control)).offered, "the control is still offered"


def test_rule4_a_flag_list_that_cannot_be_read_is_unknown_not_clean() -> None:
    for answer in ((128, ""), None):
        def runner(args: Any, cwd: str, timeout: float, answer: Any = answer) -> Any:
            if "ls-files" in args:
                return answer
            return worktrees.default_runner(args, cwd, timeout)

        verdict = _judge_one("control", runner=runner)
        assert (verdict.offered, verdict.refusal) == (False, "status_unreadable"), (answer, verdict)
        assert _failing(verdict) == ["status_clean"] and verdict.check("status_clean") is None, verdict.checks


# -- the caller's GIT_ variables never reach git ------------------------------------------


def test_the_callers_git_variables_never_point_the_judge_at_another_tree() -> None:
    """Started from a git hook, ``bswap worktrees trash`` inherits GIT_DIR, GIT_WORK_TREE and
    GIT_INDEX_FILE. Here they name a clean clone of the same repository, where status is
    empty and HEAD is merged: read through them, a folder with an untracked file would be
    offered (S7)."""
    fx = _rules()
    other = Path(tempfile.mkdtemp(prefix="wt-other-")).resolve()
    _TEMPS.append(other)
    _git(other, "clone", "-q", str(fx["repo"].main), "clone")
    clone = other / "clone"
    names = {"GIT_DIR": str(clone / ".git"), "GIT_WORK_TREE": str(clone),
             "GIT_INDEX_FILE": str(clone / ".git" / "index")}
    saved = {name: os.environ.get(name) for name in names}
    os.environ.update(names)
    try:
        env = worktrees._git_env()  # noqa: SLF001
        dirty = _judge_one("untracked")
        control = _judge_one("control")
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
    assert (dirty.offered, dirty.refusal) == (False, "changes"), dirty
    assert control.offered, control.checks
    leaked = [n for n in env if n.startswith("GIT_") and n not in ("GIT_OPTIONAL_LOCKS", "GIT_TERMINAL_PROMPT")]
    assert not leaked and (env["GIT_OPTIONAL_LOCKS"], env["GIT_TERMINAL_PROMPT"]) == ("0", "0"), leaked


# -- rules 5, 6 and 10: every read that fails is unknown, never a pass ---------------------


def _unread(rule: str, *, runner: Any = None, lstat: Any = None) -> None:
    kw: dict[str, Any] = {}
    if runner is not None:
        kw["runner"] = runner
    if lstat is not None:
        kw["lstat"] = lstat
    verdict = _judge_one("control", **kw)
    assert (verdict.offered, verdict.refusal) == (False, "status_unreadable"), (rule, verdict)
    assert _failing(verdict) == [rule] and verdict.check(rule) is None, (rule, verdict.checks)


def _answering(match: Any, answer: Any) -> Any:
    def runner(args: Any, cwd: str, timeout: float) -> Any:
        if match(list(args)):
            return answer
        return worktrees.default_runner(args, cwd, timeout)
    return runner


def test_rule5_no_default_branch_is_unknown_not_merged() -> None:
    """No origin/HEAD, no main, no master: there is nothing to be merged into."""
    _unread("merged", runner=_answering(lambda a: "for-each-ref" in a and "--git-dir" in a, (0, "")))


def test_rule5_a_merge_base_that_errs_is_unknown() -> None:
    _unread("merged", runner=_answering(lambda a: "merge-base" in a, (128, "")))


def test_rule5_a_merge_base_that_times_out_is_unknown() -> None:
    _unread("merged", runner=_answering(lambda a: "merge-base" in a, None))


def test_rule6_an_ignored_list_that_fails_is_unknown() -> None:
    _unread("ignored_caches", runner=_answering(lambda a: "--ignored=matching" in a, (128, "")))


def test_rule6_an_ignored_list_that_times_out_is_unknown() -> None:
    _unread("ignored_caches", runner=_answering(lambda a: "--ignored=matching" in a, None))


def test_rule10_a_trash_folder_that_cannot_be_read_is_unknown() -> None:
    fx = _rules()
    trash = str(fx["repo"].trash)

    def lstat(p: str) -> os.stat_result:
        if p == trash:
            raise PermissionError(13, "injected")
        return os.lstat(p)

    _unread("same_volume", lstat=lstat)


# -- rule 8: read last, with every input current -------------------------------------------


def test_rule8_a_process_that_enters_while_the_judge_runs_is_seen() -> None:
    """The git calls and the walk can take tens of seconds; the process table is read after
    them, immediately before the verdict (S2)."""
    fx = _rules()
    table = _Table()
    armed = [False]

    def runner(args: Any, cwd: str, timeout: float) -> Any:
        if armed[0]:
            armed[0] = False
            table.add(424244, str(fx["wt"]["control"] / "node_modules"))  # during the first git call
        return worktrees.default_runner(args, cwd, timeout)

    eng = fx["repo"].engine(table=table, runner=runner)
    armed[0] = True
    verdict = eng.judge(fx["tok"]["control"])
    assert (verdict.offered, verdict.refusal) == (False, "in_use"), verdict
    assert _failing(verdict) == ["no_process"], verdict.checks


def test_rule8_a_pid_list_without_the_panel_itself_is_blind() -> None:
    """The panel is always running: a list that lacks it failed or came back short, and a
    folder nobody was found in is then a guess (C16)."""

    class _Short(_Table):
        def pids(self) -> Any:
            return tuple(p for p in super().pids() if p != os.getpid())

    verdict = _judge_one("control", table=_Short())
    assert (verdict.offered, verdict.refusal) == (False, "panel_blind"), verdict
    assert verdict.check("no_process") is None, verdict.checks
    empty = _judge_one("control", table=type("_Empty", (_Table,), {"pids": lambda self: ()})())
    assert (empty.offered, empty.refusal) == (False, "panel_blind"), empty


def test_rule8_a_session_folder_inside_is_refused_with_no_process_there() -> None:
    """The process table skips any pid whose folder it cannot read; the session list is the
    other half of rule 8 (S10)."""
    fx = _rules()
    verdict = _judge_one("control", sessions=(str(fx["wt"]["control"]),))
    assert (verdict.offered, verdict.refusal) == (False, "in_use"), verdict
    assert _failing(verdict) == ["no_process"], verdict.checks


def test_rule8_sessions_set_after_discovery_refuse_the_next_judge() -> None:
    """The worker learns the sessions on every pass, discovery runs every 10 minutes (C22)."""
    fx = _rules()
    eng = fx["repo"].engine()
    token = fx["tok"]["control"]
    assert eng.judge(token).offered, "the control: offered with no session inside"
    eng.set_session_dirs([str(fx["wt"]["control"] / "node_modules"), None, ""])
    held = eng.judge(token)
    assert (held.offered, held.refusal) == (False, "in_use"), held
    # Replaced by none: any registry session the stand-in table does not show would keep the
    # folder by SPEC 17.6, so "replaced, not added to" is read with the list emptied.
    eng.set_session_dirs([])
    assert eng.judge(token).offered, "replaced, not added to"


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------


def test_discovery_finds_every_layout_from_git_files() -> None:
    """``.claude/worktrees``, ``.worktrees``, a sibling folder, a name with a space and a
    non-ASCII letter, and a Codex folder found from the Codex root alone. The main checkout
    is never a row."""
    repo = _Repo()
    repo.add(".claude/worktrees/lane-a")
    repo.add(".worktrees/lane-b")
    repo.add(str(repo.top / "work" / "orbit-side"))
    spaced = repo.add(".claude/worktrees/lane é b")
    repo.add(str(repo.codex / "a1b2" / "orbit-c"))
    eng = repo.engine()
    snapshot = eng.read_slice(100.0)
    makers = {w.name: w.maker for w in snapshot.items}
    assert makers == {"lane-a": "claude_code", "lane-b": "unknown", "orbit-side": "unknown",
                      "lane é b": "claude_code", "orbit-c": "codex"}, makers
    assert {w.repo for w in snapshot.items} == {"orbit"} and snapshot.repos == 1, snapshot
    assert "orbit" not in makers, "the main checkout is never listed"
    assert snapshot.sources == ("processes", "codex"), snapshot.sources
    assert eng.judge(_token(spaced)).offered, eng.judge(_token(spaced)).checks
    alone = repo.engine(sessions=())
    assert {w.name for w in alone.read_slice(100.0).items} == set(makers), "the Codex root leads to the repo"
    assert alone.read_slice(100.0).sources == ("codex",)


def test_a_process_folder_inside_a_worktree_leads_to_its_repository() -> None:
    """A ``.git`` FILE leads through ``gitdir`` and ``commondir`` to the repository."""
    repo = _Repo()
    path = repo.add(".claude/worktrees/lane-a")
    (path / "src" / "deep").mkdir(parents=True)
    eng = repo.engine(sessions=(), processes=(str(path / "src" / "deep"),))
    snapshot = eng.read_slice(100.0)
    item = _item(snapshot, "lane-a")
    assert (item.state, item.evidence) == ("in_use", "a process works here"), item
    assert snapshot.sources == ("processes",), snapshot.sources


def test_a_symlinked_folder_leads_to_the_same_repository_once() -> None:
    repo = _Repo()
    repo.add(".claude/worktrees/lane-a")
    link = repo.top / "link-to-orbit"
    os.symlink(repo.main, link)
    eng = repo.engine(sessions=(str(link), str(repo.main)))
    snapshot = eng.read_slice(100.0)
    assert snapshot.repos == 1 and [w.name for w in snapshot.items] == ["lane-a"], snapshot


def test_a_registration_whose_folder_is_gone_reads_gone() -> None:
    repo = _Repo()
    path = repo.add(".claude/worktrees/lane-a")
    token = _token(path)
    shutil.rmtree(path)
    eng = repo.engine()
    item = _item(eng.read_slice(100.0), "lane-a")
    assert (item.state, item.evidence, item.offered) == ("gone", "git still lists it; the folder is gone", False)
    assert eng.judge(token).refusal == "gone"


def test_the_root_is_walked_at_most_once_an_hour() -> None:
    """Four levels deep, and not again inside the hour: a walk of a large folder costs seconds."""
    repo = _Repo()
    repo.add(".worktrees/lane-a")
    now = [time.time() + LATER]
    eng = WorktreeEngine(table=_Table(), clock=lambda: now[0], codex_root=str(repo.codex),
                         trash_dir=str(repo.trash), root=str(repo.top))
    eng.discover([], [])
    assert [w.name for w in eng.read_slice(100.0).items] == ["lane-a"]
    other = _Repo()
    target = repo.top / "work" / "later"
    shutil.move(str(other.main), str(target))
    _git(target, "worktree", "add", "-q", "-b", "x", str(repo.top / "work" / "later-wt"), "main")
    eng.discover([], [])
    assert [w.name for w in eng.read_slice(100.0).items] == ["lane-a"], "walked again inside the hour"
    now[0] += 3600
    eng.discover([], [])
    assert sorted(w.name for w in eng.read_slice(100.0).items) == ["lane-a", "later-wt"]


def test_tokens_are_short_stable_and_hold_no_path() -> None:
    repo = _Repo()
    path = repo.add(".claude/worktrees/lane-a")
    first = _item(repo.engine().read_slice(100.0), "lane-a").token
    again = _item(repo.engine().read_slice(100.0), "lane-a").token
    assert re.fullmatch(r"wt:[0-9a-f]{10}", first) and first == again == _token(path), (first, again)


# ---------------------------------------------------------------------------
# States and the reader
# ---------------------------------------------------------------------------


def test_each_state_reads_its_own_phrase() -> None:
    repo = _Repo()
    wt = {name: repo.add(f".claude/worktrees/{name}") for name in (
        "inuse", "leased", "locked", "recent", "changes", "unmerged", "merged", "gone", "unknown")}
    wt["onlyhere"] = repo.add(".claude/worktrees/onlyhere", detach=True)
    _git(repo.main, "worktree", "lock", str(wt["locked"]))
    _set_mtime(wt["recent"] / "README.md", _later() - 34 * 60 - 5)
    (wt["changes"] / "a.txt").write_text("a\n")
    (wt["changes"] / "b.txt").write_text("b\n")
    for n in (1, 2):
        (wt["unmerged"] / "README.md").write_text(f"orbit {n}\n")
        _git(wt["unmerged"], "commit", "-q", "-am", f"c{n}")
    (wt["onlyhere"] / "README.md").write_text("only here\n")
    _git(wt["onlyhere"], "commit", "-q", "-am", "only")
    shutil.rmtree(wt["gone"])
    target = str(wt["unknown"])

    def runner(args: Any, cwd: str, timeout: float) -> Any:
        if cwd == target and "status" in args:
            return None
        return worktrees.default_runner(args, cwd, timeout)

    eng = repo.engine(runner=runner, processes=(str(wt["inuse"]),), leased=(str(wt["leased"]),))
    snapshot = eng.read_slice(100.0)
    got = {w.name: (w.state, w.evidence) for w in snapshot.items}
    assert got == {
        "inuse": ("in_use", "a process works here"),
        "leased": ("leased", "the app keeps it for a session"),
        "locked": ("locked", "locked"),
        "recent": ("recent", "changed 34 min ago"),
        "changes": ("changes", "2 uncommitted or untracked"),
        "onlyhere": ("only_here", "1 commit on no branch: only this folder holds them"),
        "unmerged": ("unmerged", "2 commits not in main"),
        "merged": ("merged", "clean, merged into main (as of the last fetch)"),
        "gone": ("gone", "git still lists it; the folder is gone"),
        "unknown": ("unknown", "could not be read"),
    }, got
    assert [w.state for w in snapshot.items] == [s for s in worktrees.WORKTREE_STATES], "sorted in the order of 14.3"
    assert _item(snapshot, "unmerged").ahead == 2 and _item(snapshot, "changes").changes == 2
    assert _item(snapshot, "merged").offered and not _item(snapshot, "unmerged").offered
    assert snapshot.partial is False and snapshot.ok, snapshot


def test_merged_means_in_the_default_branch_as_last_fetched() -> None:
    """A commit on a local main that was never pushed is not in main yet: ``origin/HEAD``
    decides, so a worktree standing on that commit is kept (SPEC 14.4 rule 5)."""
    repo = _Repo()
    (repo.main / "README.md").write_text("local only\n")
    _git(repo.main, "commit", "-q", "-am", "local only")
    path = repo.add(".claude/worktrees/lane-a")
    eng = repo.engine()
    item = _item(eng.read_slice(100.0), "lane-a")
    assert (item.state, item.evidence) == ("unmerged", "1 commit not in main"), item
    assert eng.judge(_token(path)).refusal == "not_merged"


def test_a_session_folder_reads_a_session_works_here() -> None:
    repo = _Repo()
    path = repo.add(".claude/worktrees/lane-a")
    item = _item(repo.engine(sessions=(str(path),)).read_slice(100.0), "lane-a")
    assert (item.state, item.evidence) == ("in_use", "a session works here"), item


def test_every_git_call_runs_without_optional_locks_or_fsmonitor_and_at_most_10s() -> None:
    """A read must not take an agent's index.lock, start a daemon inside the folder, or hang."""
    repo = _Repo()
    repo.add(".claude/worktrees/lane-a")
    calls: list[tuple[list[str], float]] = []

    def runner(args: Any, cwd: str, timeout: float) -> Any:
        calls.append((list(args), timeout))
        return worktrees.default_runner(args, cwd, timeout)

    eng = repo.engine(runner=runner)
    eng.read_slice(100.0)
    eng.judge(_item(eng.read_slice(100.0), "lane-a").token)
    assert calls
    for args, timeout in calls:
        assert args[:3] == ["--no-optional-locks", "-c", "core.fsmonitor=false"], args
        assert 0 < timeout <= 10.0, timeout


def test_the_repository_count_says_how_many_hold_a_worktree() -> None:
    """Read-only on a real Mac the engine found 281 worktrees after searching 85 repositories,
    most of which hold none: "281 worktrees in 85 repositories" would be wrong. The snapshot
    carries both counts and one phrase serves the tab and the command line."""
    holds, empty = _Repo(name="orbit"), _Repo(name="vega")
    holds.add(".claude/worktrees/lane-a")
    holds.add(".claude/worktrees/lane-b")
    eng = holds.engine(sessions=(str(holds.main), str(empty.main)))
    snap = eng.read_slice(30.0)
    assert (snap.repos, snap.repos_holding, len(snap.items)) == (2, 1, 2), (snap.repos, snap.repos_holding, snap.notes)
    assert worktrees.repos_phrase(snap) == "1 of 2 repositories"
    both = replace(snap, repos=85, repos_holding=23)
    assert worktrees.repos_phrase(both) == "23 of 85 repositories"
    assert worktrees.repos_phrase(replace(snap, repos=3, repos_holding=3)) == "3 repositories"
    assert worktrees.repos_phrase(replace(snap, repos=1, repos_holding=1)) == "1 repository"
    # A snapshot that carries no holding count (a hand-built one) keeps the plain count.
    assert worktrees.repos_phrase(replace(snap, repos=4, repos_holding=0)) == "4 repositories"
    # A folder this panel moved to the Trash no longer makes its repository a holder.
    for item in snap.items:
        eng.note_trashed(item.token, str(holds.trash / item.name))
    assert eng.read_slice(30.0).repos_holding == 0


def test_a_slice_out_of_time_says_not_judged_yet_and_an_offer_in_hand_never_vanishes() -> None:
    """A merged, agent-made row is judged while the slice has time left, and one per slice
    even when it has none, so the judging always ends. Until it has, the read is not complete
    ("0 may go" would be a count nobody took). A verdict in hand is applied whatever is left of
    a slice: an offered row must not vanish for one snapshot."""
    repo = _Repo()
    repo.add(".claude/worktrees/lane-a")
    repo.add(".claude/worktrees/lane-b")
    clock = _Clock()
    eng = repo.engine(monotonic=clock)
    real = eng._state_of  # noqa: SLF001

    def out_of_time(*args: Any, **kw: Any) -> Any:
        clock.t += 100.0  # this slice's time is up before any verdict is taken
        return real(*args, **kw)

    eng._state_of = out_of_time  # type: ignore[method-assign]  # noqa: SLF001
    first = eng.read_slice(2.0)
    # One of the two is judged although the time is up (which one is the engine's own order).
    assert sorted(w.offered for w in first.items) == [False, True], [(w.name, w.offered, w.refusal) for w in first.items]
    assert first.partial and "1 not judged yet" in first.notes, (first.partial, first.notes)
    second = eng.read_slice(2.0)
    assert [w.offered for w in second.items] == [True, True], [(w.name, w.offered) for w in second.items]
    assert not second.partial and not any("judged" in note for note in second.notes), second.notes
    # Both verdicts are in hand: a third slice with no time at all still offers both.
    third = eng.read_slice(2.0)
    assert [w.offered for w in third.items] == [True, True] and not third.partial, third.notes


def test_a_reveal_is_only_for_a_folder_that_is_where_git_has_it() -> None:
    """Finder is asked for a folder only while it is there: one the panel moved to the Trash,
    one whose folder is gone, and a token that names nothing have nothing to show."""
    repo = _Repo()
    live = repo.add(".claude/worktrees/lane-a")
    moved = repo.add(".claude/worktrees/lane-b")
    gone = repo.add(".claude/worktrees/lane-c")
    eng = repo.engine()
    eng.read_slice(30.0)
    t_live, t_moved, t_gone = _token(live), _token(moved), _token(gone)
    assert eng.reveal_path_of(t_live) == str(live)
    eng.note_trashed(t_moved, str(repo.trash / "lane-b"))
    assert eng.reveal_path_of(t_moved) is None and eng.path_of(t_moved) == str(moved), "the move still needs its path"
    shutil.rmtree(gone)
    assert eng.reveal_path_of(t_gone) is None
    assert eng.reveal_path_of("wt:0000000000") is None and eng.reveal_path_of("") is None


class _Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def test_a_slow_runner_reads_unknown_inside_the_budget() -> None:
    """A git that hangs costs the slice no more than its budget, and reads unknown, never
    clean (SPEC 14.6). On an injected clock, so a busy Mac cannot make it flaky."""
    repo = _Repo()
    repo.add(".claude/worktrees/lane-a")
    clock = _Clock()
    seen: list[float] = []

    def runner(args: Any, cwd: str, timeout: float) -> Any:
        seen.append(timeout)
        clock.t += min(5.0, timeout)
        return None if timeout < 5.0 else (0, "")

    eng = repo.engine(runner=runner, monotonic=clock)
    for _ in range(2):
        start = clock.t
        snapshot = eng.read_slice(2.0)
        assert clock.t - start <= 2.0, clock.t - start
        assert _item(snapshot, "lane-a").state == "unknown", snapshot
    assert _item(snapshot, "lane-a").evidence == "could not be read", snapshot
    assert max(seen) <= 10.0, seen


def test_a_slow_runner_returns_in_real_time_too() -> None:
    repo = _Repo()
    repo.add(".claude/worktrees/lane-a")

    def runner(args: Any, cwd: str, timeout: float) -> Any:
        if "status" in args:
            time.sleep(min(5.0, timeout))
            return None
        return worktrees.default_runner(args, cwd, timeout)

    eng = repo.engine(runner=runner)
    start = time.monotonic()
    snapshot = eng.read_slice(0.3)
    assert time.monotonic() - start < 1.5, time.monotonic() - start
    assert _item(snapshot, "lane-a").state == "unknown"


def test_an_unchanged_worktree_is_not_read_again() -> None:
    """84 s for every worktree on a busy Mac (SPEC 14.1): the second pass must cost nothing
    until a key moves, and then only for that worktree."""
    repo = _Repo()
    a = repo.add(".claude/worktrees/lane-a")
    repo.add(".claude/worktrees/lane-b")
    cwds: list[str] = []

    def runner(args: Any, cwd: str, timeout: float) -> Any:
        cwds.append(cwd)
        return worktrees.default_runner(args, cwd, timeout)

    eng = repo.engine(runner=runner)
    eng.read_slice(100.0)
    first = len(cwds)
    assert first > 0
    eng.read_slice(100.0)
    assert len(cwds) == first, cwds[first:]
    (a / "README.md").write_text("moved\n")
    _git(a, "commit", "-q", "-am", "moved")
    eng.read_slice(100.0)
    # Its reading and its verdict (now unmerged, it is judged for a tier: SPEC 15.2) run in its
    # own folder; the verdict also reads the default branch through the repository's git folder.
    again = set(cwds[first:]) - {str(repo.main / ".git")}
    assert again == {str(a)}, again


def test_the_slice_resumes_where_it_stopped() -> None:
    repo = _Repo()
    for n in range(5):
        lane = repo.add(f".worktrees/lane-{n}", caches=False)
        _git(repo.main, "worktree", "lock", str(lane))  # a locked row needs no verdict: no judge in the count
    clock = _Clock()
    read: list[str] = []

    def runner(args: Any, cwd: str, timeout: float) -> Any:
        clock.t += 0.4
        if "status" in args:
            read.append(cwd)
        return worktrees.default_runner(args, cwd, timeout)

    eng = repo.engine(runner=runner, monotonic=clock)
    first = eng.read_slice(1.0)
    assert first.partial and 0 < len(read) < 5, (len(read), first.notes)
    for _ in range(10):
        if not eng.read_slice(1.0).partial:
            break
    assert len(set(read)) == 5 and max(read.count(c) for c in read) <= 2, read
    assert not eng.read_slice(1.0).partial


def test_ten_thousand_worktrees_coming_and_going_leave_nothing_behind() -> None:
    """State per worktree is pruned at every discovery: a long-running panel on a Mac whose
    agents make and drop worktrees all day must not grow."""
    top = Path(tempfile.mkdtemp(prefix="wt-many-")).resolve()
    _TEMPS.append(top)
    common = top / "repo" / ".git"
    (common / "worktrees").mkdir(parents=True)
    folders = top / "wts"
    folders.mkdir()

    def make(ids: range) -> None:
        for i in ids:
            admin = common / "worktrees" / f"w{i}"
            admin.mkdir()
            folder = folders / f"w{i}"
            folder.mkdir()
            (admin / "gitdir").write_text(f"{folder}/.git\n")
            (admin / "HEAD").write_text("ref: refs/heads/x\n")
            (folder / ".git").write_text(f"gitdir: {admin}\n")

    def drop(ids: range) -> None:
        for i in ids:
            shutil.rmtree(common / "worktrees" / f"w{i}")

    def runner(args: Any, cwd: str, timeout: float) -> Any:
        if "for-each-ref" in args and "--git-dir" in args:
            return 0, "refs/heads/main " + "a" * 40 + "\n"
        if "rev-list" in args:
            return 0, "0\n"
        return 0, ""

    eng = WorktreeEngine(runner=runner, table=_Table(), clock=_later, codex_root=str(top / "none"),
                         trash_dir=str(top), monotonic=lambda: 0.0)
    for ids_in, ids_out in ((range(0, 5000), range(0)), (range(5000, 10000), range(0, 5000)),
                            (range(0), range(5000, 10000))):
        make(ids_in)
        drop(ids_out)
        eng.discover([str(top / "repo")], [])
        snapshot = eng.read_slice(1e9)
        live = {w.token for w in snapshot.items}
        assert len(live) == len(ids_in), (len(live), len(ids_in))
        assert set(eng._cache) == live, (len(eng._cache), len(live))
    for store in (eng._cache, eng._offers, eng._sizes, eng._strikes, eng._entries, eng._in_use, eng._trashed):
        assert len(store) == 0, store


# ---------------------------------------------------------------------------
# Sizes
# ---------------------------------------------------------------------------


def test_a_clone_counts_nothing_and_a_copy_its_size() -> None:
    """``du`` reads the same for all three (SPEC 14.1): only the private size says what
    emptying the Trash would release."""
    top = Path(tempfile.mkdtemp(prefix="wt-size-")).resolve()
    _TEMPS.append(top)
    (top / "a.bin").write_bytes(os.urandom(3_000_000))
    done = subprocess.run(["cp", "-c", str(top / "a.bin"), str(top / "clone.bin")], capture_output=True, timeout=60)
    if done.returncode != 0 or worktrees.private_size(str(top / "a.bin")) is None:
        print("  skipped: this volume is not APFS (no clones, no private size)")
        return
    shutil.copyfile(top / "a.bin", top / "copy.bin")
    assert worktrees.private_size(str(top / "clone.bin")) == 0
    assert worktrees.private_size(str(top / "copy.bin")) >= 3_000_000


def test_every_row_reads_at_least_its_private_size_safe_first_and_resumes() -> None:
    """SPEC 15.5: every row is sized, a few entries per pass, partial until its walk ends, and
    the ``safe`` row before the one made by hand (``yours``). A row the walk has not reached
    reads no figure (never a zero), and ``sizes_left`` counts the rows still due."""
    repo = _Repo()
    path = repo.add(".claude/worktrees/lane-a")
    hand = repo.add(".worktrees/lane-b")
    for n in range(6):
        (path / "node_modules" / "pkg" / f"f{n}.bin").write_bytes(os.urandom(100_000))
        (hand / "node_modules" / "pkg" / f"f{n}.bin").write_bytes(os.urandom(50_000))
    if worktrees.private_size(str(path / "README.md")) is None:
        print("  skipped: this volume is not APFS (no private size)")
        return
    eng = repo.engine(size_files_per_pass=3)
    snap = eng.read_slice(100.0)
    a, b = _item(snap, "lane-a"), _item(snap, "lane-b")
    assert (a.tier, b.tier) == ("safe", "yours"), (a.tier, b.tier)
    assert a.size_min is None and b.size_min is None and snap.sizes_left == 2, (a, b, snap.sizes_left)
    eng.walk_sizes(100.0)
    snap = eng.read_slice(100.0)
    a, b = _item(snap, "lane-a"), _item(snap, "lane-b")
    assert a.size_partial and a.size_min is not None and b.size_min is None, (a, b)
    for _ in range(40):
        eng.walk_sizes(100.0)
        if not _item(eng.read_slice(100.0), "lane-a").size_partial:
            break
    a = _item(eng.read_slice(100.0), "lane-a")
    assert a.size_min is not None and a.size_min >= 600_000 and not a.size_partial, a
    for _ in range(40):
        if eng.walk_sizes(100.0) == 0:
            break
    snap = eng.read_slice(100.0)
    b = _item(snap, "lane-b")
    assert b.size_min is not None and b.size_min >= 300_000 and not b.size_partial, b
    assert snap.sizes_left == 0, snap.sizes_left


# ---------------------------------------------------------------------------
# Privacy
# ---------------------------------------------------------------------------


def _leaks(obj: Any, canary: str = CANARY) -> list[str]:
    """Every string reachable from a published value that holds *canary*."""
    found: list[str] = []
    if isinstance(obj, str):
        return [obj] if canary in obj else []
    if is_dataclass(obj) and not isinstance(obj, type):
        for f in fields(obj):
            found += _leaks(getattr(obj, f.name), canary)
    elif isinstance(obj, (tuple, list)):
        for part in obj:
            found += _leaks(part, canary)
    return found


def test_no_path_branch_lock_text_or_file_name_reaches_anything_published() -> None:
    """The canary sits in the repository's path, in a worktree's path above its own name, in a
    branch name, in a lock reason and in an ignored file's name."""
    from cc_usage_widget import worktrees_trash

    def refuse(*_args: str) -> str:
        raise OSError("a test reached a real effector")

    worktrees_trash._ns_trash = refuse  # type: ignore[assignment]  # even a broken guard reaches no Trash
    worktrees_trash._rename_exclusive = refuse  # type: ignore[assignment]
    repo = _Repo(parent=CANARY)
    side = repo.add(str(repo.top / f"x-{CANARY}" / "lane-s"), branch=f"feature/{CANARY}")
    locked = repo.add(".claude/worktrees/lane-l")
    _git(repo.main, "worktree", "lock", "--reason", CANARY, str(locked))
    ignored = repo.add(".claude/worktrees/lane-i")
    (ignored / f"{CANARY}.log").write_text("x\n")
    offered = repo.add(".claude/worktrees/lane-o")
    eng = repo.engine()
    snapshot = eng.read_slice(100.0)
    verdicts = [eng.judge(w.token) for w in snapshot.items]
    lines: list[str] = []
    results = [worktrees_trash.trash(w.token, engine=eng, log=lines.append) for w in snapshot.items]
    results.append(worktrees_trash.put_back(_token(side), engine=eng, log=lines.append))
    assert {w.name for w in snapshot.items} == {"lane-s", "lane-l", "lane-i", "lane-o"}, snapshot
    assert _item(snapshot, "lane-o").offered and verdicts and results and lines
    # SPEC 15.2: the ignored file's own name (the last path part, nothing above it) is the one
    # string a row and a verdict may carry, in ``local_names``, for one folder's sheet and ``why``.
    # It never reaches a result, a log line, or any other field.
    own = f"{CANARY}.log"
    assert _item(snapshot, "lane-i").local_names == (own,), _item(snapshot, "lane-i")
    bare = [replace(w, local_names=()) for w in snapshot.items]
    bare_verdicts = [replace(v, local_names=()) for v in verdicts]
    assert all(set(_leaks(w.local_names)) <= {own} for w in snapshot.items), snapshot
    assert _leaks([bare, bare_verdicts, results, lines]) == [], _leaks([bare, bare_verdicts, results, lines])
    # The negative control: a field that did carry a path is caught by the same check.
    leaky = replace(_item(snapshot, "lane-s"), evidence=str(side))
    assert _leaks(leaky) == [str(side)], "the canary check must see a leak"
    assert offered.exists(), "nothing moved: no trasher in a test run"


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
    orphans = _uncollected_tests(tests)
    if orphans:
        print(
            f"ERROR: {len(orphans)} test(s) are defined in this file but were never "
            f"collected — they sit below the `if __name__` guard: " + ", ".join(orphans)
        )
    return 1 if (failures or orphans) else 0


if __name__ == "__main__":
    raise SystemExit(main())
