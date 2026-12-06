"""Worktrees, wave 3: the tier of a folder and the move by tier (``SPEC-CAPACITY.md`` 15.2 to 15.4).

What each test defends, and why it matters to the person whose work sits in those folders:

* every line of 15.2's table, in a repository this file makes, so a folder lands in the group
  whose sheet tells the truth about it: ``safe`` and ``yours`` hold nothing only they have,
  ``local`` holds ignored files git cannot bring back, ``work`` holds changes or commits only
  that folder keeps, and a folder any keeping rule holds, or that could not be read, has no
  action at all;
* the lines are tried in order, so a folder that is both locked and dirty is kept, and one that
  is dirty and has local files is ``work`` (the sheet that says the most);
* rule 6's widened list (15.3) by name, by suffix and under ``.husky/_/``, and the names left out
  on purpose still count as local, because they can be secrets or work;
* every row whose state could have a tier gets a verdict, the clean ones first, and the read is
  partial until then;
* the move (15.4): with no ``allow`` it is the rule of 14.5 exactly (the real-Trash harnesses call
  it that way), with ``allow`` it moves the tiers the person agreed to and refuses a folder that
  changed group with ``tier_changed``.

SAFETY. Every repository here is one this file creates under ``tempfile.mkdtemp`` with its own
identity and no config of the person. The Trash is a recording stand-in; nothing moves. Names
are synthetic.

Run directly::

    CC_USAGE_WIDGET_NO_REVEAL=1 ~/.local/share/uv/tools/claude-swap/bin/python tests/test_worktrees_tiers.py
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

_GIT_HOME = tempfile.mkdtemp(prefix="wtt-gitcfg-")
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

from cc_usage_widget import worktrees, worktrees_trash  # noqa: E402
from cc_usage_widget.procs import StaticTable  # noqa: E402
from cc_usage_widget.worktrees import WorktreeEngine, token_for  # noqa: E402

LATER = 3 * 3600.0
_TEMPS: list[Path] = []


def _later() -> float:
    return time.time() + LATER


def _git(cwd: Path | str, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, (args, done.stderr)
    return done.stdout


class _Table(StaticTable):
    def __init__(self, dirs: dict[int, str] | None = None, *, blind: bool = False) -> None:
        procs: dict[int, dict[str, Any]] = {} if blind else {os.getpid(): {"cwd": "/", "start_us": 1}}
        for pid, folder in (dirs or {}).items():
            procs[pid] = {"cwd": folder, "start_us": 1}
        super().__init__(procs)


class _Repo:
    """A throwaway repository with ``origin/HEAD`` at main. Its ``.gitignore`` ignores the caches
    of 14.4, the build outputs of 15.3 and the names 15.3 leaves out on purpose."""

    IGNORES = ("node_modules/", ".DS_Store", "dist/", "build/", ".vercel/", ".astro/", "Pods/", "*.egg-info/",
               ".husky/_/", ".env", ".env.local", "shots/", "media/", ".data/", ".local/", "out/", ".secrets",
               "tmp/", "logs/", "*.log", "notes*/")

    def __init__(self) -> None:
        self.top = Path(tempfile.mkdtemp(prefix="wtt-")).resolve()
        _TEMPS.append(self.top)
        self.main = self.top / "work" / "orbit"
        self.main.mkdir(parents=True)
        _git(self.main, "init", "-q", "-b", "main")
        (self.main / ".gitignore").write_text("\n".join(self.IGNORES) + "\n")
        (self.main / "README.md").write_text("orbit\n")
        _git(self.main, "add", "-A")
        _git(self.main, "commit", "-q", "-m", "first")
        _git(self.main, "update-ref", "refs/remotes/origin/main", "HEAD")
        _git(self.main, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
        self.trash = self.top / "Trash"
        self.trash.mkdir()
        self.codex = self.top / "codex"
        self._n = 0

    def add(self, rel: str, *, detach: bool = False) -> Path:
        self._n += 1
        path = Path(rel) if rel.startswith("/") else self.main / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if detach:
            _git(self.main, "worktree", "add", "-q", "--detach", str(path), "main")
        else:
            _git(self.main, "worktree", "add", "-q", "-b", f"lane-{self._n}", str(path), "main")
        (path / "node_modules" / "pkg").mkdir(parents=True)
        (path / "node_modules" / "pkg" / "index.js").write_text("x\n")
        return path

    def commit(self, path: Path, text: str = "more") -> None:
        (path / "README.md").write_text(f"orbit, {text}\n")
        _git(path, "commit", "-q", "-am", text)

    def engine(self, *, table: Any = None, **kw: Any) -> WorktreeEngine:
        kw.setdefault("clock", _later)
        kw.setdefault("codex_root", str(self.codex))
        kw.setdefault("trash_dir", str(self.trash))
        eng = WorktreeEngine(table=table if table is not None else _Table(), **kw)
        # Found through a process folder, not a session: a registry session the process table does
        # not show keeps every folder under 24 hours old (SPEC 17.6), and these rows must be offered.
        eng.discover([], [str(self.main)])
        return eng


def _admin(path: Path) -> str:
    text = (path / ".git").read_text().strip()
    return os.path.normpath(os.path.join(str(path), text[len("gitdir:"):].strip()))


def _token(path: Path) -> str:
    return token_for(_admin(path))


def _item(snapshot: worktrees.WorktreeSnapshot, name: str) -> worktrees.Worktree:
    found = [w for w in snapshot.items if w.name == name]
    assert len(found) == 1, (name, [w.name for w in snapshot.items])
    return found[0]


class _Trasher:
    """A recording trasher: the folders it was asked to move. It moves nothing."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def __call__(self, path: str) -> str:
        self.calls.append(path)
        return os.path.join("/nowhere/Trash", os.path.basename(path))


def _answering(match: Any, answer: Any) -> Any:
    """A runner that answers *answer* to a git call for which ``match(args)`` holds, else git."""

    def runner(args: Any, cwd: str, timeout: float) -> Any:
        if match(list(args)):
            return answer
        return worktrees.default_runner(args, cwd, timeout)

    return runner


# ---------------------------------------------------------------------------
# One shared repository: one worktree per line of the table, each made one way.
# ---------------------------------------------------------------------------

_FX: dict[str, Any] = {}


def _fx() -> dict[str, Any]:
    if _FX:
        return _FX
    repo = _Repo()
    wt: dict[str, Path] = {}
    for name in ("safe", "ahead", "dirty", "env", "locked", "touched", "inproc", "dirtylocked", "dirtyenv",
                 "names", "regen", "husky", "status", "branchless", "ignoredfail"):
        wt[name] = repo.add(f".claude/worktrees/{name}")
    wt["hand"] = repo.add(".worktrees/hand")
    wt["codex"] = repo.add(str(repo.codex / "c1" / "codexed"))
    wt["handenv"] = repo.add(".worktrees/handenv")
    wt["detached"] = repo.add(".claude/worktrees/detached", detach=True)
    wt["detmain"] = repo.add(".claude/worktrees/detmain", detach=True)
    wt["detremote"] = repo.add(".claude/worktrees/detremote", detach=True)
    wt["detenv"] = repo.add(".claude/worktrees/detenv", detach=True)
    wt["dettag"] = repo.add(".claude/worktrees/dettag", detach=True)
    repo.commit(wt["ahead"], "ahead")  # on its own branch, which stays when the folder goes
    (wt["dirty"] / "README.md").write_text("orbit, edited\n")
    (wt["env"] / ".env").write_text("TOKEN=x\n")
    _git(repo.main, "worktree", "lock", str(wt["locked"]))
    (wt["dirtylocked"] / "draft.txt").write_text("new\n")
    _git(repo.main, "worktree", "lock", str(wt["dirtylocked"]))
    (wt["dirtyenv"] / "draft.txt").write_text("new\n")
    (wt["dirtyenv"] / ".env").write_text("TOKEN=x\n")
    (wt["handenv"] / "shots").mkdir()
    (wt["handenv"] / "shots" / "a.png").write_bytes(b"\0")
    repo.commit(wt["detached"], "detached")  # on no branch: only this folder keeps it
    repo.commit(wt["detremote"], "pushed")
    _git(wt["detremote"], "update-ref", "refs/remotes/origin/pushed", "HEAD")  # a remote ref holds it
    repo.commit(wt["dettag"], "held by a tag")
    _git(wt["dettag"], "tag", "held-by-tag", "HEAD")  # only a tag holds it: no branch, no remote ref
    repo.commit(wt["detenv"], "detached and local")
    (wt["detenv"] / ".env").write_text("TOKEN=x\n")
    long_name = "a-very-long-folder-name-for-notes-written-by-hand"
    for rel in (".env", ".env.local", "shots/a.png", "media/b.mov", f"notes-x/{long_name}/c.txt"):
        target = wt["names"] / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("x\n")
    for rel in ("dist/a.js", "build/b.js", ".vercel/project.json", ".astro/c.json", "Pods/d.h", "orbit.egg-info/PKG"):
        target = wt["regen"] / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("x\n")
    (wt["husky"] / ".husky" / "_").mkdir(parents=True)
    (wt["husky"] / ".husky" / "_" / "pre-commit").write_text("#!/bin/sh\n")
    (wt["husky"] / ".husky" / "_" / "h").write_text("#!/bin/sh\n")
    tok = {name: _token(path) for name, path in wt.items()}
    _FX.update(repo=repo, wt=wt, tok=tok)
    return _FX


def _verdict(name: str, **kw: Any) -> worktrees.WorktreeVerdict:
    fx = _fx()
    return fx["repo"].engine(**kw).judge(fx["tok"][name])


def _tier(name: str, **kw: Any) -> tuple[str, str, bool | None]:
    v = _verdict(name, **kw)
    return v.tier, v.refusal, v.on_branch


# ---------------------------------------------------------------------------
# 15.2: every line of the table
# ---------------------------------------------------------------------------


def test_line_g_a_clean_merged_folder_claude_code_made_is_safe_and_offered() -> None:
    """The control: every rule of 14.4 holds, so it is offered, and an offered folder is safe."""
    v = _verdict("safe")
    assert (v.offered, v.tier, v.refusal, v.on_branch, v.local_count, v.local_names) == (
        True, "safe", "", True, 0, ()), v


def test_line_g_commits_on_a_branch_that_stays_are_safe_though_not_merged() -> None:
    """15.1: 9 more folders Claude Code made fail only rule 5. Their branch stays when the folder
    goes, so nothing is lost: safe, though not offered (``offered`` keeps its meaning)."""
    v = _verdict("ahead")
    assert (v.tier, v.offered, v.refusal, v.on_branch) == ("safe", False, "not_merged", True), v


def test_line_h_a_folder_made_by_hand_or_by_codex_is_yours() -> None:
    """Rule 2 now picks the group, so the sheet can say who made them; it keeps nothing."""
    assert _tier("hand") == ("yours", "maker", True)
    assert _tier("codex") == ("yours", "maker", True)


def test_line_f_an_ignored_file_that_is_not_a_cache_is_local() -> None:
    v = _verdict("env")
    assert (v.tier, v.refusal, v.local_count, v.local_names) == ("local", "ignored_files", 1, (".env",)), v
    v = _verdict("handenv")
    assert (v.tier, v.local_count, v.local_names) == ("local", 1, ("shots",)), v


def test_line_c_uncommitted_or_untracked_files_are_work() -> None:
    v = _verdict("dirty")
    assert (v.tier, v.refusal, v.check("status_clean")) == ("work", "changes", False), v


def test_line_e_a_commit_on_no_branch_is_work() -> None:
    """Only this folder's registration keeps that commit: one at a time, after its own sheet."""
    v = _verdict("detached")
    assert (v.tier, v.on_branch) == ("work", False), v


def test_a_detached_head_that_a_branch_or_a_remote_ref_holds_counts_as_on_a_branch() -> None:
    """The commit survives the folder when main or a remote ref holds it (15.1: the tip of 7 of the
    9 is on a remote). A tag does not count: 15.2 names branches and remote refs."""
    assert _tier("detmain") == ("safe", "", True)
    v = _verdict("detremote")
    assert (v.tier, v.on_branch, v.refusal) == ("safe", True, "not_merged"), v


def test_a_detached_commit_that_only_a_tag_holds_is_work() -> None:
    """A tag is not a branch (15.2 names branches and remote refs): it is not where work is kept,
    and anyone may move or delete it. A commit only a tag holds is the folder's own work, so it
    goes one at a time after its own sheet, never with the safe group."""
    fx = _fx()
    held = _git(fx["repo"].main, "tag", "--points-at", _git(fx["wt"]["dettag"], "rev-parse", "HEAD").strip())
    assert held.strip() == "held-by-tag", held  # the control: the tag really holds that commit
    v = _verdict("dettag")
    assert (v.tier, v.on_branch) == ("work", False), v


def test_line_a_a_keeping_rule_that_fails_leaves_no_tier() -> None:
    """Locked, recently changed, or a process inside: no action may move it, whatever else holds."""
    fx = _fx()
    assert _tier("locked")[:2] == ("", "locked")
    path = fx["wt"]["touched"]
    (path / "src").mkdir(exist_ok=True)
    eng = fx["repo"].engine(clock=time.time)  # the real clock: the fixture was made a moment ago
    v = eng.judge(fx["tok"]["touched"])
    assert (v.tier, v.refusal) == ("", "recent"), v
    inside = _Table({4242: str(fx["wt"]["inproc"] / "node_modules")})
    assert _tier("inproc", table=inside)[:2] == ("", "in_use")
    assert _tier("safe", table=_Table(blind=True))[:2] == ("", "panel_blind")


def test_line_b_a_status_that_could_not_be_read_leaves_no_tier() -> None:
    """Unknown is never clean (14.4 rule 4), and never "work" either: nobody knows what it holds."""
    runner = _answering(lambda a: "status" in a and "--ignored=matching" not in a, (128, ""))
    assert _tier("status", runner=runner)[:2] == ("", "status_unreadable")


def test_line_d_whether_head_is_on_a_branch_could_not_be_read_leaves_no_tier() -> None:
    """A failed read of the branch is not "on a branch" (that would be safe) nor "on none"."""
    runner = _answering(lambda a: "symbolic-ref" in a, (128, ""))
    assert _tier("branchless", runner=runner) == ("", "status_unreadable", None)
    runner = _answering(lambda a: "symbolic-ref" in a, None)  # a time-out
    assert _tier("branchless", runner=runner) == ("", "status_unreadable", None)
    # Detached, the read of which ref holds the commit fails: unknown too.
    runner = _answering(lambda a: "for-each-ref" in a and "--contains" in a, (129, ""))
    assert _tier("detmain", runner=runner) == ("", "status_unreadable", None)
    # Control: the same folders with git answering are safe.
    assert _tier("branchless")[0] == "safe" and _tier("detmain")[0] == "safe"


def test_a_dirty_folder_whose_branch_could_not_be_read_is_work_and_its_question_says_so() -> None:
    """Line c comes before line d, so changes make it ``work`` even when the branch read failed.
    That read failing is not "on a branch": the one-folder question says it could not be read."""
    from cc_usage_widget import bswap_cli

    runner = _answering(lambda a: "symbolic-ref" in a, (128, ""))
    v = _verdict("dirty", runner=runner)
    assert (v.tier, v.on_branch, v.check("status_clean")) == ("work", None, False), v
    lines = bswap_cli._wt_holds(v)  # noqa: SLF001
    assert any("on a branch could not be read" in line for line in lines), lines
    assert not any("could not be read" in line for line in bswap_cli._wt_holds(_verdict("dirty")))  # control


def test_line_d_an_ignored_list_that_could_not_be_read_leaves_no_tier() -> None:
    runner = _answering(lambda a: "--ignored=matching" in a, (128, ""))
    assert _tier("ignoredfail", runner=runner)[:2] == ("", "status_unreadable")
    runner = _answering(lambda a: "--ignored=matching" in a, None)
    assert _tier("ignoredfail", runner=runner)[:2] == ("", "status_unreadable")


def test_the_lines_are_tried_in_order() -> None:
    """Locked and dirty: kept (line a before c). Dirty with a local file: work (c before f), so the
    sheet says the most. A commit on no branch with a local file: work (e before f)."""
    assert _tier("dirtylocked")[:2] == ("", "locked")
    assert _tier("dirtyenv")[0] == "work"
    v = _verdict("detenv")
    assert (v.tier, v.on_branch, v.local_count) == ("work", False, 1), v


def test_local_names_are_at_most_three_last_parts_cut_at_32_characters() -> None:
    """The names reach one folder's sheet: enough to know what it holds, never a path."""
    v = _verdict("names")
    assert v.tier == "local" and v.local_count == 5, v
    assert len(v.local_names) == 3, v.local_names
    assert all("/" not in n and len(n) <= 32 for n in v.local_names), v.local_names
    assert worktrees._local_names(["notes-x/a-very-long-folder-name-for-notes-written-by-hand/"]) == (  # noqa: SLF001
        "a-very-long-folder-name-for-note",)
    assert worktrees._local_names([".env", "a/.env", "b", "c", "d"]) == (".env", "b", "c")  # noqa: SLF001


# ---------------------------------------------------------------------------
# 15.3: regenerable names
# ---------------------------------------------------------------------------


def test_build_outputs_and_tool_caches_by_name_and_suffix_are_regenerable() -> None:
    """15.1: dist, .vercel and .astro kept 94, 81 and 76 clean worktrees from any offer."""
    v = _verdict("regen")
    assert (v.tier, v.local_count, v.offered) == ("safe", 0, True), v
    for name in ("dist", "build", ".vercel", ".astro", ".nuxt", ".output", ".svelte-kit", ".cache", ".venv",
                 "venv", "target", "Pods", "storybook-static", ".temp", "x/y/.pytest_cache/"):
        assert worktrees._is_cache(name), name  # noqa: SLF001
    assert worktrees._is_cache("orbit.egg-info/") and worktrees._is_cache("pkg/orbit.egg-info")  # noqa: SLF001
    assert worktrees._is_cache("app.tsbuildinfo") and worktrees._is_cache("node_modules/")  # noqa: SLF001


def test_everything_under_husky_underscore_is_regenerable() -> None:
    v = _verdict("husky")
    assert (v.tier, v.local_count) == ("safe", 0), v
    for entry in (".husky/_/", ".husky/_/pre-commit", "pkg/.husky/_/h", ".husky/_"):
        assert worktrees._is_cache(entry), entry  # noqa: SLF001
    for entry in (".husky/pre-commit", ".husky/", "_/x", "x/_/.husky"):
        assert not worktrees._is_cache(entry), entry  # noqa: SLF001


def test_the_names_left_out_on_purpose_still_count_as_local() -> None:
    """They can be secrets or work: a sheet must say so before anything moves."""
    for entry in (".env", ".env.local", ".env.production", "shots/", "media/", ".data/", ".local/", "out/",
                  ".secrets", "tmp/", "logs/", "debug.log", "dist-notes.txt", "my.dist"):
        assert not worktrees._is_cache(entry), entry  # noqa: SLF001


# ---------------------------------------------------------------------------
# 15.2: a verdict for every row that could have a tier
# ---------------------------------------------------------------------------


class _Mono:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def test_every_row_whose_state_could_have_a_tier_gets_one() -> None:
    """Unmerged, changes and only_here rows are judged too; a locked row keeps its folder by its
    state and needs no verdict."""
    fx = _fx()
    snap = fx["repo"].engine().read_slice(1000.0)
    assert not snap.partial, snap.notes
    rows = {w.name: w for w in snap.items}
    assert (rows["ahead"].state, rows["ahead"].tier) == ("unmerged", "safe"), rows["ahead"]
    assert (rows["dirty"].state, rows["dirty"].tier) == ("changes", "work"), rows["dirty"]
    assert (rows["detached"].state, rows["detached"].tier) == ("only_here", "work"), rows["detached"]
    assert (rows["hand"].state, rows["hand"].tier, rows["hand"].refusal) == ("merged", "yours", "maker")
    assert (rows["env"].tier, rows["env"].local_count, rows["env"].local_names) == ("local", 1, (".env",))
    assert (rows["locked"].state, rows["locked"].tier, rows["locked"].refusal) == ("locked", "", "")


def test_clean_rows_are_judged_before_rows_with_changes() -> None:
    """With no time left a slice still judges one row: a clean one, since the clean ones are the
    ones that can go as a group. Until every row has a verdict the read says how many have none."""
    repo = _Repo()
    clean = repo.add(".claude/worktrees/clean")
    repo.commit(clean, "ahead")  # unmerged: clean, on its branch
    dirty: list[Path] = []
    while not dirty or min(_token(p) for p in dirty) > _token(clean):
        path = repo.add(f".claude/worktrees/dirty-{len(dirty)}")
        (path / "draft.txt").write_text("new\n")
        dirty.append(path)
    mono = _Mono()
    eng = repo.engine(monotonic=mono)
    eng.read_slice(1000.0)  # every state read, no verdict kept yet
    eng._offers.clear()  # noqa: SLF001
    real = eng._state_of  # noqa: SLF001

    def out_of_time(*args: Any, **kw: Any) -> Any:
        mono.t += 100.0
        return real(*args, **kw)

    eng._state_of = out_of_time  # type: ignore[method-assign]  # noqa: SLF001
    snap = eng.read_slice(2.0)
    assert _item(snap, "clean").tier == "safe", [(w.name, w.tier) for w in snap.items]
    assert all(_item(snap, p.name).refusal == "" and _item(snap, p.name).tier == "" for p in dirty), snap
    assert snap.partial and f"{len(dirty)} not judged yet" in snap.notes, snap.notes


def test_a_verdict_is_judged_again_after_six_hours_and_an_offer_after_ten_minutes() -> None:
    """A verdict in hand costs no git call; it is read again once old (the key cannot see an edit in
    a subfolder), and an offered row is never without its verdict meanwhile. A row that offers nothing
    waits six hours: on this Mac the first full read judged 69 rows in 388 s and 214 s of CPU (5 Dec
    2026), an hourly round would repeat that every hour, and the move judges again anyway."""
    repo = _Repo()
    repo.add(".claude/worktrees/done")
    repo.add(".worktrees/mine")
    now = [time.time() + LATER]
    eng = repo.engine(clock=lambda: now[0])
    judged: list[str] = []
    real = eng.judge

    def counting(token: str) -> Any:
        judged.append(token)
        return real(token)

    eng.judge = counting  # type: ignore[method-assign]
    eng.read_slice(1000.0)
    assert len(judged) == 2, judged
    now[0] += 599.0
    eng.read_slice(1000.0)
    assert len(judged) == 2, "a verdict in hand was judged again"
    now[0] += 2.0
    snap = eng.read_slice(1000.0)
    assert len(judged) == 3 and _item(snap, "done").offered, judged
    now[0] += 3000.0
    eng.read_slice(1000.0)
    assert len(judged) == 4, ("only the offered row is judged again within six hours", judged)
    now[0] += 18000.0
    eng.read_slice(1000.0)
    assert len(judged) == 6, ("six hours passed for the row that offers nothing", judged)


def test_a_commit_on_main_judges_an_offered_row_again_and_leaves_the_others() -> None:
    """The tier never reads the default branch's tip, but the offer does (rule 5: merged). A
    commit or fetch that moves main must judge the offered rows again at once, and must not judge
    every other row of that repository: a judge walks the whole folder, about 5.6 s a row on this
    Mac (5 Dec 2026), and the busiest repositories move main the most."""
    repo = _Repo()
    done = repo.add(".claude/worktrees/done")
    ahead = repo.add(".claude/worktrees/ahead")
    repo.commit(ahead, "ahead")  # safe, not merged: offers nothing
    mine = repo.add(".worktrees/mine")  # yours: offers nothing
    now = [time.time() + LATER]
    eng = repo.engine(clock=lambda: now[0])
    judged: list[str] = []
    real = eng.judge

    def counting(token: str) -> Any:
        judged.append(token)
        return real(token)

    eng.judge = counting  # type: ignore[method-assign]
    snap = eng.read_slice(1000.0)
    assert sorted(judged) == sorted(_token(p) for p in (done, ahead, mine)), judged
    assert _item(snap, "done").offered and not _item(snap, "ahead").offered and not _item(snap, "mine").offered
    tip = dict(eng._defaults)  # noqa: SLF001
    repo.commit(repo.main, "main moves")
    _git(repo.main, "update-ref", "refs/remotes/origin/main", "HEAD")
    now[0] += 60.0  # well inside both rechecks (10 minutes, 6 hours)
    eng.discover([], [str(repo.main)])
    assert dict(eng._defaults) != tip, "the control: the default branch's tip really moved"  # noqa: SLF001
    del judged[:]
    snap = eng.read_slice(1000.0)
    assert judged == [_token(done)], ("only the offered row is judged again", judged)
    assert _item(snap, "done").offered and _item(snap, "ahead").tier == "safe" and _item(snap, "mine").tier == "yours"


# ---------------------------------------------------------------------------
# 15.4: the move by tier
# ---------------------------------------------------------------------------


def test_with_no_allow_the_move_keeps_the_rule_of_14_5_exactly() -> None:
    """The real-Trash harnesses call trash(token, engine=engine): a folder that is safe but not
    merged must still be refused as not merged there, and an offered one moves."""
    fx = _fx()
    eng = fx["repo"].engine()
    trasher = _Trasher()
    result = worktrees_trash.trash(fx["tok"]["ahead"], engine=eng, trasher=trasher)
    assert (result.outcome, result.refusal, trasher.calls) == ("refused", "not_merged", []), result
    result = worktrees_trash.trash(fx["tok"]["hand"], engine=eng, trasher=trasher)
    assert (result.outcome, result.refusal, trasher.calls) == ("refused", "maker", []), result
    result = worktrees_trash.trash(fx["tok"]["safe"], engine=eng, trasher=trasher)
    assert result.outcome == "moved" and trasher.calls == [str(fx["wt"]["safe"])], result


def test_allow_moves_the_tiers_agreed_to_and_refuses_a_folder_that_changed_group() -> None:
    fx = _fx()
    eng = fx["repo"].engine()
    lines: list[str] = []
    cases = [("ahead", ("safe",), "moved", ""), ("hand", ("safe",), "refused", "tier_changed"),
             ("hand", ("yours",), "moved", ""), ("env", ("safe", "yours"), "refused", "tier_changed"),
             ("env", ("local",), "moved", ""), ("dirty", ("safe", "yours", "local"), "refused", "tier_changed"),
             ("dirty", ("work",), "moved", ""), ("locked", ("safe", "yours", "local", "work"), "refused", "locked")]
    for name, allow, outcome, code in cases:
        trasher = _Trasher()
        result = worktrees_trash.trash(fx["tok"][name], engine=eng, allow=allow, trasher=trasher, log=lines.append)
        assert (result.outcome, result.refusal) == (outcome, code), (name, allow, result)
        assert trasher.calls == ([str(fx["wt"][name])] if outcome == "moved" else []), (name, trasher.calls)
    assert worktrees_trash.refusal_sentence("tier_changed") != worktrees_trash.refusal_sentence("nonsense")
    # One log line per folder, with the tier: repository, folder, tier, outcome.
    assert lines[0] == "worktrees · orbit · ahead · safe · moved", lines
    assert lines[1] == "worktrees · orbit · hand · yours · refused · tier_changed", lines
    assert lines[-1] == "worktrees · orbit · locked · refused · locked", lines


def test_an_allow_that_names_no_tier_moves_nothing() -> None:
    fx = _fx()
    eng = fx["repo"].engine()
    for allow in ((), ("bogus",), ("safe", "kept"), "safe", ["",]):
        trasher = _Trasher()
        result = worktrees_trash.trash(fx["tok"]["safe"], engine=eng, allow=allow, trasher=trasher)  # type: ignore[arg-type]
        assert (result.outcome, trasher.calls) == ("failed", []), (allow, result)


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
