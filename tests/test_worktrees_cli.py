"""`bswap worktrees`, `bswap worktrees why` and `bswap worktrees trash` (SPEC-CAPACITY.md 14.3-14.5, 14.8).

What each test pins, and why it matters to the person whose work sits in those folders:

===  ===========================================================  ==============================================================
 1   the list leads with what could be lost, then what may go,      :func:`test_the_list_leads_with_what_could_be_lost_then_what_may_go`
     then the rest, and says where it looked
 2   the JSON keys one by one, every state counted, rows path-free  :func:`test_the_json_keys_one_by_one`
 3   a read cut short says so and how to get the rest               :func:`test_a_partial_read_says_so_and_how_to_get_the_rest`
 4   20 s by default, --wait changes it, --all reads to the end     :func:`test_the_read_is_bounded_by_default_and_all_reads_to_the_end`
     with a progress line on stderr
 5   why: every rule in order for an offered folder                 :func:`test_why_prints_every_rule_in_order_for_an_offered_folder`
 6   why: refused by three different rules, each with its sentence  :func:`test_why_names_the_rule_that_did_not_hold_for_three_rules`
 7   why: a rule that could not be read says so, never "held"       :func:`test_why_says_could_not_be_read_for_a_rule_git_did_not_answer`
 8   a token that names nothing is a usage error pointing at the    :func:`test_a_token_that_names_nothing_is_a_usage_error`
     list
 9   trash with y moves once through the trasher and exits 0        :func:`test_trash_with_yes_moves_once_and_says_how_to_put_it_back`
10   n, an empty answer, no terminal and --yes move nothing         :func:`test_anything_but_a_typed_yes_moves_nothing`
11   a kept folder is refused with its sentence, nothing is asked   :func:`test_a_kept_folder_is_refused_with_its_sentence_and_nothing_is_asked`
12   with no trasher given, a test run moves nothing and exits 1    :func:`test_with_no_trasher_given_a_test_run_moves_nothing`
12b  work added while the question waits keeps the folder           :func:`test_work_added_while_the_question_waits_keeps_the_folder`
13   a canary in a path, a branch and an ignored file never prints  :func:`test_a_canary_never_reaches_stdout_stderr_or_the_json`
14   the doctor's one line, never an issue, none when switched off  :func:`test_the_doctor_has_one_line_and_raises_no_issue`
14b  the doctor counts what it found and reads no state             :func:`test_the_doctor_reads_no_worktree_state`
14c  worktree_root by the setting's own rule, no weaker copy        :func:`test_the_root_follows_the_settings_own_rule`
15   registration: help, grouped help, completions, did-you-mean   :func:`test_the_command_is_registered_everywhere_the_others_are`
===  ===========================================================  ==============================================================

SAFETY. Every repository here is one this file makes under ``tempfile.mkdtemp`` with its own
identity and none of the person's git config (``GIT_CONFIG_GLOBAL=/dev/null``,
``GIT_CONFIG_NOSYSTEM=1``). The engine is handed to the command through its ``engine_factory``
seam, so no real repository is read, and every move goes to a recording trasher. The module's
real trasher and mover are replaced for the whole file by recorders that refuse: a path that
reached them would fail a test, not move a folder. Nothing is signalled. Names are synthetic.

Run with::

    PY=~/.local/share/uv/tools/claude-swap/bin/python
    CC_USAGE_WIDGET_NO_REVEAL=1 $PY tests/test_worktrees_cli.py
"""

from __future__ import annotations

import contextlib
import io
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
from types import SimpleNamespace
from typing import Any, Callable

os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")  # never open Finder or the Trash from a test
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

_GIT_HOME = tempfile.mkdtemp(prefix="wtcli-gitcfg-")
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

from cc_usage_widget import bswap_cli, worktrees, worktrees_trash  # noqa: E402
from cc_usage_widget.procs import StaticTable  # noqa: E402
from cc_usage_widget.worktrees import WorktreeEngine, token_for  # noqa: E402

CANARY = "WTCLI_CANARY_7Q2_do_not_leak"
LATER = 3 * 3600.0
"""The engine's clock runs three hours ahead, so a fixture made a second ago is not recent."""
ANSI = re.compile(r"\x1b\[[0-9;]*m")
_TEMPS: list[Path] = []

_REAL_REACHED: list[str] = []


def _refuse_real_trash(path: str) -> str:
    _REAL_REACHED.append("trash")
    raise AssertionError("the real trasher was reached from a test")


def _refuse_real_move(source: str, destination: str) -> None:
    _REAL_REACHED.append("move")
    raise AssertionError("the real mover was reached from a test")


worktrees_trash._ns_trash = _refuse_real_trash  # type: ignore[assignment]
worktrees_trash._rename_exclusive = _refuse_real_move  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _later() -> float:
    return time.time() + LATER


def _git(cwd: Path | str, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, (args, done.stderr)
    return done.stdout


def _plain(text: str) -> str:
    return ANSI.sub("", text)


class _Table(StaticTable):
    """A process table of invented pids; this process's own folder is readable."""

    def __init__(self) -> None:
        super().__init__({os.getpid(): {"cwd": "/", "start_us": 1}})


class _Fixture:
    """One throwaway repository, under a parent folder named with the canary, with origin/HEAD at
    main and one worktree per case:

    * ``done``: Claude Code's, clean, merged, caches only: every rule holds (offered);
    * ``hand``: the same, made by hand under ``.worktrees/`` (rule 2 refuses it);
    * ``ahead``: Claude Code's, one commit main lacks, on a branch named with the canary (rule 5);
    * ``dirty``: Claude Code's, an edited file (rule 4, and the ``changes`` state);
    * ``secret``: Claude Code's, merged, an ignored file named with the canary (rule 6);
    * ``detached``: Claude Code's, a commit on no branch (the ``only_here`` state);
    * ``locked``: Claude Code's, locked (the ``locked`` state)."""

    def __init__(self) -> None:
        self.top = Path(tempfile.mkdtemp(prefix="wtcli-")).resolve()
        _TEMPS.append(self.top)
        self.main = self.top / CANARY / "orbit"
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
        self.wt: dict[str, Path] = {}
        self._add("done", ".claude/worktrees/done")
        self._add("hand", ".worktrees/hand")
        self._add("ahead", ".claude/worktrees/ahead", branch=f"feat-{CANARY}")
        self._add("dirty", ".claude/worktrees/dirty")
        self._add("secret", ".claude/worktrees/secret")
        self._add("detached", ".claude/worktrees/detached", detach=True)
        self._add("locked", ".claude/worktrees/locked")
        (self.wt["ahead"] / "README.md").write_text("orbit, ahead\n")
        _git(self.wt["ahead"], "commit", "-q", "-am", "ahead")
        (self.wt["dirty"] / "README.md").write_text("orbit, edited\n")
        (self.wt["secret"] / f"{CANARY}.log").write_text("work\n")
        (self.wt["detached"] / "README.md").write_text("orbit, detached\n")
        _git(self.wt["detached"], "commit", "-q", "-am", "detached")
        _git(self.main, "worktree", "lock", "--reason", f"kept {CANARY}", str(self.wt["locked"]))
        self.tok = {name: token_for(self._admin(path)) for name, path in self.wt.items()}

    def _add(self, name: str, rel: str, *, branch: str | None = None, detach: bool = False) -> None:
        path = self.main / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if detach:
            _git(self.main, "worktree", "add", "-q", "--detach", str(path), "main")
        else:
            _git(self.main, "worktree", "add", "-q", "-b", branch or f"lane-{name}", str(path), "main")
        (path / "node_modules" / "pkg").mkdir(parents=True)
        (path / "node_modules" / "pkg" / "index.js").write_text("x\n")
        (path / ".DS_Store").write_bytes(b"\0")
        self.wt[name] = path

    @staticmethod
    def _admin(path: Path) -> str:
        text = (path / ".git").read_text().strip()
        return os.path.normpath(os.path.join(str(path), text[len("gitdir:"):].strip()))

    def factory(self, *, runner: Any = None) -> Callable[[], WorktreeEngine]:
        """A fresh engine on every call, discovered from the main checkout as a session's folder,
        as the command's real factory would be over the live sources."""

        def make() -> WorktreeEngine:
            kw: dict[str, Any] = {}
            if runner is not None:
                kw["runner"] = runner
            eng = WorktreeEngine(table=_Table(), clock=_later, codex_root=str(self.codex),
                                 trash_dir=str(self.trash), **kw)
            eng.discover([str(self.main)], [])
            return eng

        return make


_FX: list[_Fixture] = []


def _fx() -> _Fixture:
    if not _FX:
        _FX.append(_Fixture())
    return _FX[0]


class _Trasher:
    """A recording trasher: the folders it was asked to move, in order. It moves nothing."""

    def __init__(self, landed: str = "") -> None:
        self.calls: list[str] = []
        self.landed = landed

    def __call__(self, path: str) -> str:
        self.calls.append(path)
        return self.landed or os.path.join("/nowhere/Trash", os.path.basename(path))


def _run(argv: list[str], **seams: Any) -> SimpleNamespace:
    """``_cmd_worktrees`` with its seams; returns rc, stdout and stderr (ANSI removed) and prompts."""
    prompts: list[str] = []
    answers = list(seams.pop("answers", ()))

    def ask(prompt: str) -> str:
        prompts.append(prompt)
        if not answers:
            raise EOFError
        return answers.pop(0)

    seams.setdefault("ask", ask)
    seams.setdefault("is_terminal", lambda: True)
    seams.setdefault("engine_factory", _fx().factory())
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = bswap_cli._cmd_worktrees(argv, **seams)
    return SimpleNamespace(rc=rc, out=_plain(out.getvalue()), err=_plain(err.getvalue()), prompts=prompts)


# ---------------------------------------------------------------------------
# 1-4. The list
# ---------------------------------------------------------------------------


def test_the_list_leads_with_what_could_be_lost_then_what_may_go() -> None:
    """SPEC 14.1: disk was not short and 200 of 278 worktrees held commits main lacks, so the
    view's first job is what could be lost. The groups come in the order of 14.8, each with its
    count and oldest age, the one offered folder sits under "May go to the Trash" with its size in
    14.7's words and its command, and the rest follow by state. A merged folder that is kept says
    why. The header says where it looked, because a repository outside those is not counted."""
    res = _run(["--wait", "60"])
    out = res.out
    assert res.rc == 0 and res.err == "", (res.rc, res.err)
    assert "7 worktrees in 1 repository" in out, out
    assert "(partial)" not in out, out
    assert "Looked in: live sessions' folders. A repository none of these lead to is not counted." in out, out
    lost, may_go, rest = out.index("Could be lost"), out.index("May go to the Trash (1)"), out.index("The rest")
    assert lost < may_go < rest, out
    head = out[lost:may_go]
    assert re.search(r"commits only this folder holds\s+1\s+oldest 3 h", head), head
    assert re.search(r"uncommitted changes\s+1\s+oldest 3 h", head), head
    assert re.search(r"commits not in main\s+1\s+oldest 3 h", head), head
    # the three groups, each in the order of 14.8, and each row with who made it and its phrase
    groups = [head.index("Commits only this folder holds (1)"), head.index("Uncommitted changes (1)"),
              head.index("Commits not in main (1)")]
    assert groups == sorted(groups), head
    assert re.search(r"orbit / detached\s+Claude Code\s+1 commit on no branch: only this folder holds them", head), head
    assert re.search(r"orbit / dirty\s+Claude Code\s+1 uncommitted or untracked", head), head
    assert re.search(r"orbit / ahead\s+Claude Code\s+1 commit not in main", head), head
    offered = out[may_go:rest]
    assert "orbit / done" in offered and f"bswap worktrees trash {_fx().tok['done']}" in offered, offered
    assert "released when you empty the Trash, possibly less" in offered and "at least" in offered, offered
    assert "frees" not in out.lower(), out
    tail = out[rest:]
    assert re.search(r"orbit / hand\s+you, or unknown\s+clean, merged into main", tail), tail
    assert "kept: Only worktrees Claude Code made can go to the Trash from here." in tail, tail
    assert "kept: It holds ignored files that are not caches: they could be secrets or work." in tail, tail
    assert "Locked (1)" in tail and "orbit / locked" in tail, tail
    assert "orbit / done" not in tail, "an offered folder was listed twice"


EXPECTED_JSON_KEYS = ["schema", "ok", "read_at", "partial", "repos", "repos_holding", "sources", "total", "counts", "rows",
                      "notes"]
EXPECTED_ROW_KEYS = ["token", "repo", "name", "maker", "state", "evidence", "age_seconds", "size_min",
                     "size_partial", "offered", "refusal"]
EXPECTED_STATES = ["in_use", "leased", "locked", "recent", "changes", "only_here", "unmerged", "merged",
                   "gone", "unknown"]


def test_the_json_keys_one_by_one() -> None:
    """A script reads these keys; a renamed or dropped one breaks it silently. ``counts`` holds
    every state, zeros included, so "none" is not confused with "not a state". A row holds the
    eleven keys and nothing else: no path, no branch. With nothing read, counts and rows are null,
    never zeros or an empty list, which would claim a reading."""
    res = _run(["--json", "--wait", "60"])
    assert res.rc == 0 and res.err == "", (res.rc, res.err)
    doc = json.loads(res.out)
    assert list(doc) == EXPECTED_JSON_KEYS, list(doc)
    assert doc["schema"] == "bswap.worktrees/1", doc["schema"]
    assert (doc["ok"], doc["partial"], doc["repos"], doc["total"]) == (True, False, 1, 7), doc
    assert doc["repos_holding"] == 1, doc["repos_holding"]
    assert doc["sources"] == ["sessions"], doc["sources"]
    assert isinstance(doc["read_at"], float) and doc["read_at"] > 0, doc["read_at"]
    assert list(doc["counts"]) == EXPECTED_STATES, doc["counts"]
    assert doc["counts"] == {"in_use": 0, "leased": 0, "locked": 1, "recent": 0, "changes": 1, "only_here": 1,
                             "unmerged": 1, "merged": 3, "gone": 0, "unknown": 0}, doc["counts"]
    for row in doc["rows"]:
        assert list(row) == EXPECTED_ROW_KEYS, list(row)
    rows = {row["name"]: row for row in doc["rows"]}
    done = rows["done"]
    assert (done["token"], done["repo"], done["maker"], done["state"]) == (_fx().tok["done"], "orbit", "claude_code", "merged"), done
    assert done["evidence"] == "clean, merged into main (as of the last fetch)", done
    assert (done["offered"], done["refusal"]) == (True, ""), done
    assert isinstance(done["size_min"], int) and done["size_min"] >= 0 and done["size_partial"] in (True, False), done
    assert isinstance(done["age_seconds"], float) and 3 * 3600 - 600 < done["age_seconds"] < 3 * 3600 + 600, done
    # Only a merged row Claude Code made is judged while listing; the JSON carries the engine's
    # refusal as it is and adds none of its own.
    assert (rows["hand"]["maker"], rows["hand"]["offered"], rows["hand"]["refusal"]) == ("unknown", False, ""), rows["hand"]
    assert rows["secret"]["refusal"] == "ignored_files", rows["secret"]
    assert (rows["ahead"]["state"], rows["ahead"]["size_min"]) == ("unmerged", None), rows["ahead"]
    assert rows["locked"]["evidence"] == "locked", rows["locked"]

    # The real factory under the test flag reads nothing: the process table and the fleet are
    # replaced by sentinels that raise, so a factory that went on would say so, not read this Mac.
    from cc_usage_widget import procs

    def _sentinel(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("the live sources were reached under the test flag")

    saved = (procs.default_table, bswap_cli._capacity_fleet_rows)
    procs.default_table, bswap_cli._capacity_fleet_rows = _sentinel, _sentinel  # type: ignore[assignment]
    try:
        unread = _run(["--json"], engine_factory=None)
    finally:
        procs.default_table, bswap_cli._capacity_fleet_rows = saved  # type: ignore[assignment]
    doc = json.loads(unread.out)
    assert list(doc) == EXPECTED_JSON_KEYS, list(doc)
    assert (doc["ok"], doc["counts"], doc["rows"], doc["total"]) == (False, None, None, None), doc
    assert doc["notes"] == ["worktrees are not read under CC_USAGE_WIDGET_NO_REVEAL"], doc["notes"]


def test_a_partial_read_says_so_and_how_to_get_the_rest() -> None:
    """A full read took 242 s on a busy Mac, so a plain run stops early. A list that stopped early
    and did not say so would read as "nothing could be lost". It says how many were read, that the
    rest show as not read yet, and the two ways to read on."""
    res = _run(["--wait", "0"])
    out = res.out
    assert res.rc == 0, (res.rc, res.err)
    assert "7 worktrees in 1 repository  (partial)" in out, out
    # The locked one needs no git call to know its state; the other six were not reached.
    assert re.search(r"partial read: 1 of 7 read in \d+ s; run `bswap worktrees --all` to read to the end", out), out
    assert "Not read yet (6)" in out and "Could not be read" not in out, out
    assert "or give --wait SECONDS" in out, out
    doc = json.loads(_run(["--json", "--wait", "0"]).out)
    assert doc["partial"] is True and doc["total"] == 7, doc
    assert sum(row["evidence"] == "not read yet" and row["state"] == "unknown" for row in doc["rows"]) == 6, doc["rows"]
    assert any(note.startswith("partial read: 1 of 7 read") for note in doc["notes"]), doc["notes"]
    bad = _run(["--wait", "soon"])
    assert bad.rc == 2 and "`--wait` takes a number of seconds" in bad.err, bad.err


class _SlowEngine:
    """An engine whose read needs 40 slices of 2 s each (80 s on its own clock)."""

    def __init__(self, clock: list[float]) -> None:
        self.clock = clock
        self.budgets: list[float] = []

    def read_slice(self, budget: float) -> worktrees.WorktreeSnapshot:
        self.budgets.append(budget)
        self.clock[0] += budget
        read = min(40, len([b for b in self.budgets if b > 0]))
        items = tuple(
            worktrees.Worktree(token=f"wt:{n:010x}", repo="orbit", name=f"lane-{n}", maker="claude_code",
                               state="unmerged" if n < read else "unknown",
                               evidence="1 commit not in main" if n < read else worktrees.EVIDENCE_NOT_READ)
            for n in range(40)
        )
        return worktrees.WorktreeSnapshot(read_at=1.0, repos=1, sources=("processes",), items=items, partial=read < 40)


def test_the_read_is_bounded_by_default_and_all_reads_to_the_end() -> None:
    """The command must not hang for minutes unasked (20 s by default), each slice is at most the
    engine's 2 s so it stops close to that, --wait changes the bound, and --all reads until the
    engine says complete, writing a progress line on stderr every 5 s so a long read is not mistaken
    for a hang. Measured on the command's own clock seam, so the machine's load cannot move it."""
    clock = [0.0]
    eng = _SlowEngine(clock)
    res = _run([], engine_factory=lambda: eng, monotonic=lambda: clock[0])
    assert res.rc == 0, res.err
    assert 19.9 <= clock[0] <= 20.1, clock[0]
    assert max(eng.budgets) <= 2.0 and len(eng.budgets) == 10, eng.budgets
    assert "partial read: 10 of 40 read in 20 s" in res.out, res.out
    assert res.err == "", "a bounded read wrote progress lines it was not asked for"

    clock[0] = 0.0
    eng = _SlowEngine(clock)
    res = _run(["--wait", "7"], engine_factory=lambda: eng, monotonic=lambda: clock[0])
    assert 6.9 <= clock[0] <= 7.1 and max(eng.budgets) <= 2.0, (clock[0], eng.budgets)

    clock[0] = 0.0
    eng = _SlowEngine(clock)
    res = _run(["--all"], engine_factory=lambda: eng, monotonic=lambda: clock[0])
    assert res.rc == 0, res.err
    assert len(eng.budgets) == 40 and 79.9 <= clock[0] <= 80.1, (len(eng.budgets), clock[0])
    assert "partial" not in res.out and "40 worktrees in 1 repository" in res.out, res.out
    progress = [line for line in res.err.splitlines() if line.startswith("worktrees: ")]
    assert 12 <= len(progress) <= 16, res.err
    assert progress[0].startswith("worktrees: ") and " of 40 read, " in progress[0], progress[0]


# ---------------------------------------------------------------------------
# 5-8. why
# ---------------------------------------------------------------------------

RULE_LINES = [
    "a registered worktree, not the main checkout",
    "made by Claude Code",
    "not locked, and not kept by the app",
    "git status is clean",
    "its commit is already in the default branch",
    "every ignored file is a cache",
    "nothing else lives inside it",
    "no process of yours works inside it",
    "nothing in it, or in git's record of it, changed in the last 2 hours",
    "it is on the same disk as the Trash",
]


def _rule_outcomes(out: str) -> list[tuple[int, str, str]]:
    found = re.findall(r"^\s+(\d+)\. (held|did not hold|could not be read)\s+(.+)$", out, re.MULTILINE)
    return [(int(n), outcome, text) for n, outcome, text in found]


def test_why_prints_every_rule_in_order_for_an_offered_folder() -> None:
    """Why lets a person check the panel's judgement line by line before trusting a move: all ten
    rules of 14.4, numbered in order, each with its outcome from a judge taken now."""
    res = _run(["why", _fx().tok["done"]])
    assert res.rc == 0 and res.err == "", (res.rc, res.err)
    rows = _rule_outcomes(res.out)
    assert [n for n, _o, _t in rows] == list(range(1, 11)), res.out
    for (_n, outcome, text), expected in zip(rows, RULE_LINES):
        assert outcome == "held" and text.startswith(expected), (outcome, text, expected)
    assert f"It may go to the Trash: `bswap worktrees trash {_fx().tok['done']}`" in res.out, res.out
    assert "orbit / done" in res.out, res.out


def test_why_names_the_rule_that_did_not_hold_for_three_rules() -> None:
    """Each refused folder shows the one rule that did not hold, in its place, and the refusal's
    own sentence: made by hand (rule 2), changes (rule 4), commits main lacks (rule 5) and an
    ignored file that is not a cache (rule 6)."""
    cases = {
        "hand": (2, "Only worktrees Claude Code made can go to the Trash from here."),
        "dirty": (4, "It has uncommitted or untracked changes."),
        "ahead": (5, "It holds commits that main does not have (as of the last fetch)."),
        "secret": (6, "It holds ignored files that are not caches: they could be secrets or work."),
    }
    for name, (rule, sentence) in cases.items():
        res = _run(["why", _fx().tok[name]])
        assert res.rc == 0, (name, res.err)
        rows = _rule_outcomes(res.out)
        assert len(rows) == 10, (name, res.out)
        failed = [n for n, outcome, _t in rows if outcome != "held"]
        assert failed == [rule], (name, failed, res.out)
        assert f"Kept: {sentence}" in res.out, (name, res.out)
        assert "It may go to the Trash" not in res.out, name


def test_why_says_could_not_be_read_for_a_rule_git_did_not_answer() -> None:
    """A failed read means not offered (14.4), and it must not be drawn as a pass or as a found
    fault: git status that does not answer reads "could not be read" for rule 4, and the folder
    is kept with the sentence that says so."""

    def runner(args: Any, cwd: str, timeout: float) -> Any:
        if "status" in args and "--ignored=matching" not in args:
            return None
        return worktrees.default_runner(args, cwd, timeout)

    res = _run(["why", _fx().tok["done"]], engine_factory=_fx().factory(runner=runner))
    rows = _rule_outcomes(res.out)
    assert [(n, outcome) for n, outcome, _t in rows if outcome != "held"] == [(4, "could not be read")], res.out
    assert "Kept: It could not be read in full" in res.out, res.out


def test_a_token_that_names_nothing_is_a_usage_error() -> None:
    """A token from an old list, or a typo, must not be judged as if it were a folder: it is a
    usage error (exit 2) that says where tokens come from. A malformed one is refused before
    anything is read."""
    reads: list[int] = []

    def counting() -> WorktreeEngine:
        reads.append(1)
        return _fx().factory()()

    for verb in ("why", "trash"):
        res = _run([verb, "wt:0000000000"], engine_factory=counting)
        assert res.rc == 2 and "names no worktree found now" in res.err, (verb, res.err)
        assert "Take the token from `bswap worktrees`" in res.err, res.err
        bad = _run([verb, "orbit/done"], engine_factory=counting)
        assert bad.rc == 2 and "is not a worktree token" in bad.err, bad.err
    assert len(reads) == 2, "a malformed token reached the engine"


# ---------------------------------------------------------------------------
# 9-12. trash
# ---------------------------------------------------------------------------


def test_trash_with_yes_moves_once_and_says_how_to_put_it_back() -> None:
    """Before the question it says what it is, why it may go, that nothing is deleted and the two
    costs of 14.5 (the branch stays reserved; Put back stops working once something prunes). A typed
    y moves the one folder through the trasher exactly once and exits 0, and the command says how
    to restore it by hand, since it does not remember where the Trash put it."""
    trasher = _Trasher()
    res = _run(["trash", _fx().tok["done"]], trasher=trasher, answers=("y",))
    assert res.rc == 0, (res.rc, res.err)
    assert trasher.calls == [str(_fx().wt["done"])], trasher.calls
    assert res.prompts == ["Move it to the Trash? [y/N] "], res.prompts
    before = res.out[: res.out.index("Moved to the Trash.")]
    assert "Move to the Trash: orbit / done" in before, before
    assert "all ten rules held" in before, before
    assert "Nothing is deleted" in before and "git's record and the branch are left alone" in before, before
    assert "branch stays reserved" in before and "until git's record of it is pruned" in before, before
    assert "Putting it back works only until something prunes that record" in before, before
    assert "✓ orbit / done: Moved to the Trash." in res.out, res.out
    assert "drag the folder done out of the Trash to where it was" in res.out, res.out
    assert "does not remember where the Trash put it" in res.out, res.out
    yes_word = _run(["trash", _fx().tok["done"]], trasher=_Trasher(), answers=("YES",))
    assert yes_word.rc == 0, yes_word.err


def test_anything_but_a_typed_yes_moves_nothing() -> None:
    """The move happens only after a person typed yes: n, an empty answer, a closed stdin, no
    terminal at all (the folder is not moved and the command says why), and --yes, which this
    command does not have (exit 2, before anything is read)."""
    tok = _fx().tok["done"]
    for answers in (("n",), ("",), ()):
        trasher = _Trasher()
        res = _run(["trash", tok], trasher=trasher, answers=answers)
        assert (res.rc, trasher.calls) == (1, []), (answers, res.rc, trasher.calls)
        assert "Nothing was moved." in res.out, res.out
    trasher = _Trasher()
    res = _run(["trash", tok], trasher=trasher, is_terminal=lambda: False, answers=("y",))
    assert (res.rc, trasher.calls, res.prompts) == (1, [], []), (res.rc, trasher.calls, res.prompts)
    assert "Nothing was moved: there is no terminal to ask on, and this command has no --yes." in res.err, res.err
    for flag in ("--yes", "-y"):
        trasher = _Trasher()
        res = _run(["trash", tok, flag], trasher=trasher, answers=("y",))
        assert (res.rc, trasher.calls) == (2, []), (flag, res.rc)
        assert "has no --yes" in res.err, res.err


def test_a_kept_folder_is_refused_with_its_sentence_and_nothing_is_asked() -> None:
    """A folder any rule keeps is refused with that rule's sentence and exit 1, before any
    question: asking would suggest a yes could move it."""
    for name, sentence in (("hand", "Only worktrees Claude Code made can go to the Trash from here."),
                           ("ahead", "It holds commits that main does not have (as of the last fetch).")):
        trasher = _Trasher()
        res = _run(["trash", _fx().tok[name]], trasher=trasher, answers=("y",))
        assert (res.rc, trasher.calls, res.prompts) == (1, [], []), (name, res.rc, trasher.calls, res.prompts)
        assert f"✗ orbit / {name}: kept. {sentence}" in res.err, res.err
        assert f"bswap worktrees why {_fx().tok[name]}" in res.err, res.err


def test_with_no_trasher_given_a_test_run_moves_nothing() -> None:
    """With no trasher the move chooses the real one, except under CC_USAGE_WIDGET_NO_REVEAL,
    where it moves nothing. The command must then not claim a move: exit 1, the move's own
    sentence, and the real trasher never reached."""
    res = _run(["trash", _fx().tok["done"]], trasher=None, answers=("y",))
    assert res.rc == 1, (res.rc, res.out)
    assert "Nothing was moved: this is a test run." in res.err, res.err
    assert "Moved to the Trash" not in res.out, res.out
    assert _REAL_REACHED == [], _REAL_REACHED
    assert _fx().wt["done"].is_dir(), "the folder moved"


def test_a_session_that_opened_while_the_question_waits_keeps_the_folder() -> None:
    """Rule 8 reads the live sessions as well as the processes. The command read them when it
    started; a session that opened in the folder while the question waited must be seen by the
    verdict that moves it, so they are read again after the yes."""
    fx = _fx()
    tok = fx.tok["done"]
    trasher = _Trasher()
    res = _run(["trash", tok], trasher=trasher, ask=lambda _prompt: "y", sessions_now=lambda: [str(fx.wt["done"]), None])
    assert "all ten rules held" in res.out, "the folder was not offered before the question"
    assert (res.rc, trasher.calls) == (1, []), (res.rc, trasher.calls)
    assert "kept, read again after your answer" in res.err, res.err
    assert fx.wt["done"].is_dir() and _REAL_REACHED == [], _REAL_REACHED
    control = _Trasher()
    assert _run(["trash", tok], trasher=control, ask=lambda _prompt: "y", sessions_now=lambda: []).rc == 0, "the control"
    assert len(control.calls) == 1, control.calls


def test_work_added_while_the_question_waits_keeps_the_folder() -> None:
    """The verdict printed before the question can be minutes old when the person types y:
    the one that moves a folder is taken after the yes. Here the answer seam first writes an
    untracked file into the offered folder (new work, as a session would), then answers y.
    The trasher is never called, the folder stays, the command says it was kept and why
    (rule 4's sentence), and exits 1. The same folder with nothing written moves (control)."""
    fx = _fx()
    tok = fx.tok["done"]
    note = fx.wt["done"] / "draft-notes.md"
    prompts: list[str] = []

    def ask(prompt: str) -> str:
        prompts.append(prompt)
        note.write_text("work written while the question waited\n")
        return "y"

    trasher = _Trasher()
    try:
        res = _run(["trash", tok], trasher=trasher, ask=ask)
    finally:
        note.unlink(missing_ok=True)
    assert prompts == ["Move it to the Trash? [y/N] "], prompts
    assert "all ten rules held" in res.out, "the folder was not offered before the question"
    assert (res.rc, trasher.calls) == (1, []), (res.rc, trasher.calls)
    assert "✗ orbit / done: kept, read again after your answer. It has uncommitted or untracked changes." in res.err, res.err
    assert f"bswap worktrees why {tok}" in res.err, res.err
    assert "Moved to the Trash" not in res.out, res.out
    assert fx.wt["done"].is_dir() and _REAL_REACHED == [], _REAL_REACHED
    control = _Trasher()
    assert _run(["trash", tok], trasher=control, answers=("y",)).rc == 0 and control.calls == [str(fx.wt["done"])]


# ---------------------------------------------------------------------------
# 13. Privacy
# ---------------------------------------------------------------------------


def test_a_canary_never_reaches_stdout_stderr_or_the_json() -> None:
    """The repository sits under a folder named with the canary, a branch is named with it, a lock
    reason holds it and an ignored file is named with it. A path, a branch name or a file name can
    say whose work it is, so none reaches any output of any path: the list in both forms, a partial
    read, --all, why for every folder, a refused, a declined and a completed trash."""
    fx = _fx()
    runs = [["--wait", "60"], ["--json", "--wait", "60"], ["--wait", "0"], ["--json", "--wait", "0"], ["--all"]]
    runs += [["why", tok] for tok in fx.tok.values()]
    outputs = [_run(argv) for argv in runs]
    outputs += [_run(["trash", fx.tok["secret"]], trasher=_Trasher(), answers=("y",)),
                _run(["trash", fx.tok["done"]], trasher=_Trasher(), answers=("n",)),
                _run(["trash", fx.tok["done"]], trasher=_Trasher(str(fx.trash / CANARY)), answers=("y",))]
    assert outputs[-1].rc == 0, outputs[-1].err
    for argv, res in zip([*runs, ["trash"], ["trash"], ["trash"]], outputs):
        for stream in (res.out, res.err, *res.prompts):
            assert CANARY not in stream, (argv, stream)
            assert str(fx.top) not in stream, (argv, "a path reached the output")
            assert "lane-" not in stream, (argv, "a branch name reached the output")


# ---------------------------------------------------------------------------
# 14-15. The doctor and registration
# ---------------------------------------------------------------------------


def test_the_doctor_has_one_line_and_raises_no_issue() -> None:
    """The doctor's line says how many worktrees were found, in how many repositories, and
    where to look for what could be lost. It raises no issue: work held only in a worktree is
    the owner's to judge, and an issue would keep `bswap doctor --strict` red on every working
    Mac. Switched off, no line; under the test switch, the not-read line."""
    import test_capacity_cli as base

    view = bswap_cli._worktrees_doctor_view({"worktrees_enabled": True}, engine_factory=_fx().factory())
    line = bswap_cli._worktrees_doctor_line(view)
    assert line == "Worktrees: 7 found in 1 repository (bswap worktrees reads what could be lost)", line
    assert bswap_cli._worktrees_doctor_view({"worktrees_enabled": False}, engine_factory=_fx().factory()) is None
    assert bswap_cli._worktrees_doctor_line(None) is None

    saved = bswap_cli._worktrees_engine
    saved_settings = bswap_cli._capacity_settings
    outs: dict[str, str] = {}
    try:
        for key, factory, enabled in (("on", _fx().factory(), True), ("none", lambda: None, True),
                                      ("off", _fx().factory(), False)):
            bswap_cli._worktrees_engine = factory  # type: ignore[assignment]
            with base._isolated(snapshot=base._snapshot(), table=base._table(panel_mb=90)):
                inner = bswap_cli._capacity_settings
                bswap_cli._capacity_settings = (  # type: ignore[assignment]
                    lambda inner=inner, enabled=enabled: {**inner(), "worktrees_enabled": enabled})
                try:
                    _rc, out, _err = base._run(["doctor"])
                finally:
                    bswap_cli._capacity_settings = inner  # type: ignore[assignment]
            outs[key] = _plain(out)
    finally:
        bswap_cli._worktrees_engine = saved  # type: ignore[assignment]
        bswap_cli._capacity_settings = saved_settings  # type: ignore[assignment]
    machine = outs["on"][outs["on"].index("5. Machine (Capacity)"):]
    assert machine.count("Worktrees:") == 1 and "Worktrees: 7 found in 1 repository" in machine, machine
    assert "Worktrees: not read (worktrees are not read under CC_USAGE_WIDGET_NO_REVEAL)" in outs["none"], outs["none"]
    assert "Worktrees:" not in outs["off"], outs["off"]

    def verdict(text: str) -> str:
        found = re.findall(r"Doctor found \d+ item\(s\)|All Fable 5\.2 & Auto-Switch health checks passed!", text)
        assert len(found) == 1, text[-600:]
        return found[0]

    assert verdict(outs["on"]) == verdict(outs["none"]) == verdict(outs["off"]), (
        verdict(outs["on"]), verdict(outs["none"]), verdict(outs["off"]))
    assert "⚠ Worktrees" not in outs["on"] and "worktree" not in " ".join(
        line for line in outs["on"].splitlines() if "⚠" in line).lower(), "the worktree line became an issue"


class _StubEngine:
    """An engine that found 141 worktrees in 10 of 13 repositories, and records each slice."""

    def __init__(self) -> None:
        self.budgets: list[float] = []

    def read_slice(self, budget: float) -> Any:
        self.budgets.append(budget)
        return SimpleNamespace(ok=True, partial=True, items=tuple(range(141)), repos=13, repos_holding=10)


def test_the_doctor_reads_no_worktree_state() -> None:
    """Measured on a real Mac on 4 December 2026: the doctor took 0.9 s before this line and
    5.6 s with it, and the line still said partial (20 of 141 read). So the doctor only
    discovers: it counts what was found, in the engine's own phrase for the repositories, and
    says where to look. Counted on the runner: discovery's one read of the default branch per
    repository and nothing after it, no `git status`, no history, no ignored files; the one
    slice it takes has no budget."""
    calls: list[tuple[str, ...]] = []

    def runner(args: Any, cwd: str, timeout: float) -> Any:
        calls.append(tuple(str(a) for a in args))
        return worktrees.default_runner(args, cwd, timeout)

    view = bswap_cli._worktrees_doctor_view({"worktrees_enabled": True}, engine_factory=_fx().factory(runner=runner))
    line = bswap_cli._worktrees_doctor_line(view)
    assert line == "Worktrees: 7 found in 1 repository (bswap worktrees reads what could be lost)", line
    assert len(calls) == 1 and "for-each-ref" in calls[0] and "--contains" not in calls[0], calls
    assert not any(word in call for call in calls for word in ("status", "rev-list", "merge-base")), calls

    stub = _StubEngine()
    line = bswap_cli._worktrees_doctor_line(
        bswap_cli._worktrees_doctor_view({"worktrees_enabled": True}, engine_factory=lambda: stub))
    assert line == "Worktrees: 141 found in 10 of 13 repositories (bswap worktrees reads what could be lost)", line
    assert stub.budgets == [0.0], stub.budgets


def test_the_root_follows_the_settings_own_rule() -> None:
    """`worktree_root` is walked four levels deep, so the command takes it by the setting's
    own rule (contracts.normalize_worktree_root) and keeps no second, weaker copy: a value
    with a line break or a NUL, or one past 1,024 characters, the old copy walked; the rule
    walks nothing for it. A good value is normalised as the rule does."""
    for bad in ("/work/orbit\n/work/lumen", "/work/or\x00bit", "/work/" + "o" * 1100, "work/orbit", 7):
        assert bswap_cli._worktrees_root({"worktree_root": bad}) == "", repr(bad)[:40]
    assert bswap_cli._worktrees_root({"worktree_root": " /work//orbit/./x/.. "}) == "/work/orbit"
    assert bswap_cli._worktrees_root({}) == ""


def test_the_command_is_registered_everywhere_the_others_are() -> None:
    """`worktrees` sits where `capacity` sits: the dispatcher, the known commands (so a typo gets a
    did-you-mean and never falls through to the account tool), the grouped `bswap help`, the shell
    completions, and its own help, which documents the JSON keys. A mistyped subcommand suggests
    the right one and runs nothing."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc, _notice = bswap_cli._dispatch_command(["worktrees", "--help"])
        rc_typo, _n = bswap_cli._dispatch_command(["worktree"])
    text = _plain(out.getvalue())
    assert rc == 0, err.getvalue()
    assert "bswap worktrees [--json] [--wait SECONDS] [--all]" in text and "bswap worktrees why <token>" in text, text
    assert "bswap worktrees trash <token>" in text and "There is no --yes" in text, text
    for key in (*EXPECTED_JSON_KEYS, *EXPECTED_ROW_KEYS, "bswap.worktrees/1"):
        assert key in text, key
    assert rc_typo == 2 and "Did you mean `bswap worktrees`?" in _plain(err.getvalue()), err.getvalue()
    assert "worktrees" in bswap_cli._ALL_KNOWN_COMMANDS
    typo = _run(["trsh", _fx().tok["done"]], trasher=_Trasher(), answers=("y",))
    assert typo.rc == 2 and "Did you mean `bswap worktrees trash`?" in typo.err, typo.err
    typo_why = _run(["wy"])
    assert typo_why.rc == 2 and "Did you mean `bswap worktrees why`?" in typo_why.err, typo_why.err
    help_out = io.StringIO()
    with contextlib.redirect_stdout(help_out):
        bswap_cli._cmd_help()
    grouped = _plain(help_out.getvalue())
    for line in ("bswap worktrees [--json] [--wait SECONDS] [--all]", "bswap worktrees why <token>",
                 "bswap worktrees trash <token>"):
        assert line in grouped, line
    for shell in ("zsh", "bash", "fish"):
        script = bswap_cli._render_completions(shell)
        assert re.search(r"(?<![\w-])worktrees(?![\w-])", script.split("\n", 12)[-1] if shell == "zsh" else script), shell
        for word in ("why", "trash", "--json", "--wait", "--all"):
            assert re.search(rf"worktrees\b.*(?<![\w-]){re.escape(word)}(?![\w-])", script), (shell, word)
        assert not re.search(r"worktrees\b.*--yes", script), (shell, "trash has no --yes")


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
