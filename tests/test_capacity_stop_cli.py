"""`bswap capacity orphans` and `bswap capacity stop` (SPEC-CAPACITY.md sections 4.10 and 12.6).

What each test pins, and why it matters:

===  ===========================================================  ==============================================================
 1   orphans lists every leftover with its token, says once that     :func:`test_orphans_lists_every_leftover_with_its_token_and_the_caveat_once`
     one reading proves nothing, and one sentence when none
 2   the JSON keys one by one, null when the pass did not read       :func:`test_the_orphans_json_and_the_capacity_json_key_by_key`
 3   `bswap capacity` gains a Leftovers group only when there are    :func:`test_the_capacity_view_gains_a_leftovers_group_only_when_there_are_some`
 4   `why` says when the figure shown is the window's lowest         :func:`test_why_says_when_the_figure_shown_is_not_this_reading`
 5   stop --yes: SIGTERM to the root only, then the panel is woken   :func:`test_stop_with_yes_sends_sigterm_to_the_root_and_wakes_the_panel`
 6   --force: SIGKILL to the tree, leaves first, after its warning   :func:`test_force_stop_warns_then_kills_the_leaves_first_and_the_root_last`
 7   any answer but yes, and no terminal without --yes, stop nothing :func:`test_anything_but_a_yes_stops_nothing`
 8   a bare pid or a malformed token is a usage error (exit 2)       :func:`test_a_bare_pid_or_a_malformed_token_is_a_usage_error_and_reaches_no_killer`
 9   a changed start time, a terminal, a launchd job are refused     :func:`test_the_never_row_is_refused_with_its_sentence`
10   with no killer given, a test run signals nothing (exit 1)        :func:`test_with_no_killer_given_a_test_run_signals_nothing`
11   a canary in an argv, a folder or an environment never prints    :func:`test_a_canary_never_prints_on_any_orphans_or_stop_path`
12   the doctor's line, the 1 GB issue, and the TUI's same count      :func:`test_the_doctor_counts_a_leftover_of_a_gigabyte_or_more`
13   registration: help, completions, did-you-mean, the submenu      :func:`test_the_subcommands_are_registered_everywhere_the_others_are`
===  ===========================================================  ==============================================================

No test here signals a process. The table is a :class:`~cc_usage_widget.procs.StaticTable` with
invented pids that a real process on this Mac may hold, so every stop goes to a recording fake
killer, and :func:`_no_real_signal` replaces the module's real killer with one that records and
refuses for the whole of every test: a path that reached it would fail the test, not a process.

Run with::

    PY=~/.local/share/uv/tools/claude-swap/bin/python
    CC_USAGE_WIDGET_NO_REVEAL=1 $PY tests/test_capacity_stop_cli.py
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import signal
import sys
import traceback
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Iterator

os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")  # never open Finder, never signal from a test
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_capacity_cli as base  # noqa: E402
from cc_usage_widget import bswap_cli, capacity, capacity_stop  # noqa: E402
from cc_usage_widget import fleet as fleet_mod  # noqa: E402
from cc_usage_widget.procs import StaticTable  # noqa: E402

GIB = 1024**3
MIB = 1024**2
CANARY = "STOP_CLI_CANARY_8W3_do_not_leak"
START = 1_796_000_000_000_000
"""A start time in microseconds (late November 2026), so a fixture's age is days, not decades."""

BIG = 700
"""A detached `node vitest` of 900 MB with one 300 MB worker: a 1,200 MB tree (1.2 GB)."""
SMALL = 710
TTY = 720
JOB = 730
TOKEN_BIG = f"{BIG}.{START + BIG}"
TOKEN_SMALL = f"{SMALL}.{START + SMALL}"


class _Skip(Exception):
    """Raised by a test whose optional dependency is missing: counted as a skip, never as a pass."""


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _leftover_procs(*, canary: bool = False) -> dict[int, dict[str, Any]]:
    """The base fixture's two seats, AI tool, heavy app and panel, plus: two leftovers (BIG with
    a child, SMALL alone), a detached `node` still holding a terminal, and a launchd job's
    `node`. Every leftover's origin is interactive (`XPC_SERVICE_NAME` `0`)."""
    secret_argv: tuple[str, ...] = (f"--token={CANARY}", CANARY) if canary else ()
    folder = f"/clients/{CANARY}/orbit" if canary else "/work/orbit"
    env = {"XPC_SERVICE_NAME": "0", **({"SECRET": CANARY} if canary else {})}
    procs = base._procs()
    procs.update(
        {
            BIG: base._proc(1, 900, ("node", "/work/orbit/node_modules/.bin/vitest", "run", *secret_argv), "/opt/node/bin/node",
                            start_us=START + BIG, cwd=folder, env=env),
            BIG + 1: base._proc(BIG, 300, ("node", "/work/orbit/node_modules/vitest/dist/worker.js", *secret_argv), "/opt/node/bin/node",
                                start_us=START + BIG + 1, cwd=folder, env=env),
            SMALL: base._proc(1, 64, ("python3", "tools/serve.py", *secret_argv), "/usr/bin/python3",
                              start_us=START + SMALL, cwd=folder, env=env),
            TTY: base._proc(1, 80, ("node", "/srv/watch.js", *secret_argv), "/opt/node/bin/node",
                            start_us=START + TTY, cwd=folder, env=env, tdev=0x10000003),
            JOB: base._proc(1, 70, ("node", "/srv/sync.js", *secret_argv), "/opt/node/bin/node",
                            start_us=START + JOB, cwd=folder, env={"XPC_SERVICE_NAME": "com.example.orbit-sync"}),
        }
    )
    return procs


def _table(*, canary: bool = False, without: tuple[int, ...] = ()) -> StaticTable:
    procs = _leftover_procs(canary=canary)
    for pid in without:
        procs.pop(pid, None)
    return StaticTable(procs, base._host())


def _engine_leftovers(table: StaticTable) -> tuple[capacity.Leftover, ...]:
    """What the engine itself says about the fixture in one pass, with the panel named: the CLI's
    job is to carry these rows unchanged, whichever engine rules are in force."""
    return capacity.collect_once(base.FLEET_ROWS, None, table=table, self_pid=base.PANEL_PID, passes=1).leftovers


class _Killer:
    """A recording fake killer: what would have been signalled, in order."""

    def __init__(self) -> None:
        self.sent: list[tuple[int, int]] = []

    def __call__(self, pid: int, sig: int) -> None:
        self.sent.append((int(pid), int(sig)))


@contextlib.contextmanager
def _no_real_signal() -> Iterator[list[tuple[int, int]]]:
    """Replace the module's real killer for the duration: a path that reached it is recorded and
    refused, so a test that went wrong fails instead of signalling a real process."""
    reached: list[tuple[int, int]] = []
    saved = capacity_stop._os_kill

    def refuse(pid: int, sig: int) -> None:
        reached.append((int(pid), int(sig)))
        raise OSError("refused by the test: the real killer was reached")

    capacity_stop._os_kill = refuse  # type: ignore[assignment]
    try:
        yield reached
    finally:
        capacity_stop._os_kill = saved  # type: ignore[assignment]
    assert reached == [], f"the real killer was reached: {reached}"


@contextlib.contextmanager
def _world(table: Any, **iso: Any) -> Iterator[SimpleNamespace]:
    with base._isolated(table=table, **iso) as env, _no_real_signal():
        assert os.environ.get("CC_USAGE_WIDGET_NO_REVEAL") == "1", "a stop test must run under the test flag"
        yield env


def _stop(
    argv: list[str],
    *,
    table: Any,
    killer: _Killer | None = None,
    answers: tuple[Any, ...] = (),
    terminal: bool = True,
    waker: Callable[[], Any] | None = None,
) -> SimpleNamespace:
    """Run `_cmd_capacity_stop` with every seam injected; returns rc, streams, prompts and wakes."""
    prompts: list[str] = []
    wakes: list[int] = []
    queue = list(answers)

    def ask(prompt: str) -> str:
        prompts.append(prompt)
        if not queue:
            raise AssertionError("asked a question nobody planned to answer")
        answer = queue.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return str(answer)

    out, err = io.StringIO(), io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = bswap_cli._cmd_capacity_stop(
                argv,
                table=table,
                killer=killer,
                ask=ask,
                is_terminal=lambda: terminal,
                waker=waker or (lambda: wakes.append(1)),
            )
    except AssertionError:
        raise
    except (Exception, KeyboardInterrupt) as exc:
        # A command must answer with an exit code: a closed stdin, Ctrl-C or a failed wake that
        # escapes is a traceback in front of a person, and a failure of this test.
        raise AssertionError(f"the command let {type(exc).__name__} escape for {argv}") from exc
    return SimpleNamespace(rc=rc, out=base._plain(out.getvalue()), err=base._plain(err.getvalue()), prompts=prompts, wakes=wakes)


# ---------------------------------------------------------------------------
# 1-4. Listing
# ---------------------------------------------------------------------------


def test_orphans_lists_every_leftover_with_its_token_and_the_caveat_once() -> None:
    """A person stops a leftover by its token, so every row carries one, with the label, the class
    word, the evidence, the size of its whole tree and how many processes it holds. The process
    on a terminal, the launchd job, the panel and the seats are not leftovers and are not listed.
    One reading cannot see a session end, so the output says once that nothing is proven."""
    table = _table()
    expected = _engine_leftovers(table)
    assert {left.pid for left in expected} == {BIG, SMALL}, expected
    with _world(table):
        rc, out, err = base._run(["capacity", "orphans"])
        rc_alias, alias_out, _e = base._run(["capacity", "leftovers"])
    text = base._plain(out)
    assert rc == 0 and err == "" and rc_alias == 0 and base._plain(alias_out) == text, (rc, err)
    assert "Leftovers (2)" in text, text
    for left in expected:
        word = capacity.LEFTOVER_WORDS[left.klass]
        assert left.klass != "proven", left
        assert re.search(rf"{re.escape(left.label)}\s+\S+ [MG]B\s+{left.procs} procs?\s+{re.escape(word)} · {re.escape(left.evidence)}", text), (left, text)
        assert f"bswap capacity stop {left.token}" in text, text
    assert re.search(r"node vitest\s+1\.2 GB\s+2 procs", text), text
    assert re.search(r"python3 serve\.py\s+64 MB\s+1 proc\b", text), text
    assert f"bswap capacity stop {TOKEN_BIG}" in text and f"bswap capacity stop {TOKEN_SMALL}" in text
    # Largest tree first within a class: the 1.2 GB one above the 64 MB one.
    assert text.index(TOKEN_BIG) < text.index(TOKEN_SMALL), text
    for refused in ("watch.js", "sync.js", "cc_usage_widget", "orbit-7c"):
        assert refused not in text, (refused, text)
    assert text.count("nothing here is called proven") == 1, text
    assert "the running panel can" in text

    with _world(_table(without=(BIG, BIG + 1, SMALL))):
        rc, out, err = base._run(["capacity", "orphans"])
    text = base._plain(out)
    assert rc == 0 and "No leftover developer process in this reading." in text, text
    assert "bswap capacity stop" not in text and text.count("nothing here is called proven") == 1, text


EXPECTED_ORPHANS_KEYS = ["ok", "sampled_at", "leftovers", "notes"]
EXPECTED_LEFTOVER_KEYS = [
    "token",
    "pid",
    "start_us",
    "label",
    "class",
    "evidence",
    "footprint_bytes",
    "procs",
    "age_seconds",
    "session",
    "stop_state",
]


def test_a_leftovers_class_word_is_said_once() -> None:
    """A listed leftover's evidence already begins with its class word: the first live run
    printed "detached · detached, 79 h". The word and the evidence are joined only when the
    evidence does not start with the word."""
    from cc_usage_widget import bswap_cli

    def left(klass: str, evidence: str) -> capacity.Leftover:
        return capacity.Leftover(pid=5, start_us=5, label="node", klass=klass, evidence=evidence)

    assert bswap_cli._cap_leftover_why(left("listed", "detached, 79 h")) == "detached, 79 h"
    assert bswap_cli._cap_leftover_why(left("listed", "detached from orbit-7c, 2 h")) == "detached from orbit-7c, 2 h"
    assert bswap_cli._cap_leftover_why(left("listed", "origin unknown")) == "detached · origin unknown"
    assert bswap_cli._cap_leftover_why(left("likely", "folder deleted")) == "likely left behind · folder deleted"
    assert bswap_cli._cap_leftover_why(left("big", "detached, 3 h")) == "big · detached, 3 h"
    assert bswap_cli._cap_leftover_why(left("big", "")) == "big"


def test_the_orphans_json_and_the_capacity_json_key_by_key() -> None:
    """A script reads these keys: their names, order and units are a contract. Sizes are bytes,
    the class is a machine word and never `proven` here, and a pass that did not read prints
    `null`, never `[]`, which would say "none were found"."""
    table = _table()
    expected = {left.pid: left for left in _engine_leftovers(table)}
    with _world(table):
        rc, out, err = base._run(["capacity", "orphans", "--json"])
        _rc, cap_out, _e = base._run(["capacity", "--json"])
    assert rc == 0 and err == "" and "\x1b[" not in out, (rc, err)
    doc = json.loads(out)
    assert list(doc) == EXPECTED_ORPHANS_KEYS, list(doc)
    assert doc["ok"] is True and [row["pid"] for row in doc["leftovers"]] == [BIG, SMALL], doc["leftovers"]
    assert any("nothing here is called proven" in note for note in doc["notes"]), doc["notes"]
    for row in doc["leftovers"]:
        assert list(row) == EXPECTED_LEFTOVER_KEYS, list(row)
        left = expected[row["pid"]]
        assert row["class"] in ("likely", "big", "listed") and row["class"] == left.klass, row
        assert (row["label"], row["evidence"]) == (left.label, left.evidence), row
        assert row["token"] == f"{row['pid']}.{row['start_us']}", row
        assert isinstance(row["age_seconds"], float) and row["age_seconds"] > 0, row
        assert row["session"] == "" and row["stop_state"] == "", row
    big = doc["leftovers"][0]
    assert (big["token"], big["start_us"], big["footprint_bytes"], big["procs"]) == (TOKEN_BIG, START + BIG, 1200 * MIB, 2), big
    small = doc["leftovers"][1]
    assert (small["token"], small["footprint_bytes"], small["procs"], small["label"]) == (TOKEN_SMALL, 64 * MIB, 1, "python3 serve.py"), small

    cap = json.loads(cap_out)
    assert list(cap) == base.EXPECTED_TOP_KEYS and "leftovers" in cap and "headroom_now" in cap, list(cap)
    assert [list(row) for row in cap["leftovers"]] == [EXPECTED_LEFTOVER_KEYS] * 2, cap["leftovers"]
    assert [row["token"] for row in cap["leftovers"]] == [TOKEN_BIG, TOKEN_SMALL], cap["leftovers"]
    # 1 + 1 + 5 = 7 GB available, 4 GB reserve, a 500 MB median seat: 6, and this reading's own is 6 too.
    assert (cap["headroom"], cap["headroom_now"]) == (6, 6), (cap["headroom"], cap["headroom_now"])

    with _world(_table(without=(BIG, BIG + 1, SMALL))):
        _rc, none_out, _e = base._run(["capacity", "orphans", "--json"])
    assert json.loads(none_out)["leftovers"] == [], none_out

    # Not read (the test flag without the capacity flag): null and the note, never an empty list.
    with _world(table, live_flag=None):
        _rc, unread, _e = base._run(["capacity", "orphans", "--json"])
    unread_doc = json.loads(unread)
    assert unread_doc["ok"] is False and unread_doc["leftovers"] is None, unread_doc
    assert unread_doc["notes"] == ["process readings are not taken under CC_USAGE_WIDGET_NO_REVEAL"], unread_doc
    # A pass marked unread prints no figure even when the snapshot still carries old ones.
    stale = base._snapshot(ok=False, stale=True, headroom=3, headroom_now=5, leftovers=(_left(BIG, 1200),))
    with _world(None, snapshot=stale):
        _rc, stale_out, _e = base._run(["capacity", "--json"])
    stale_doc = json.loads(stale_out)
    assert (stale_doc["headroom"], stale_doc["headroom_now"], stale_doc["leftovers"]) == (None, None, None), stale_doc


def test_the_capacity_view_gains_a_leftovers_group_only_when_there_are_some() -> None:
    """`bswap capacity` shows the leftovers after the runaways, with their tokens. On a Mac with
    none it adds nothing: an empty group would be one more heading to read for no finding."""
    with _world(_table()):
        rc, out, err = base._run(["capacity"])
    text = base._plain(out)
    assert rc == 0 and err == "", (rc, err)
    assert text.index("Runaways") < text.index("Leftovers (2)") < text.index(TOKEN_BIG), text
    assert text.count("nothing here is called proven") == 1, text
    with _world(base._table()):
        _rc, plain_out, _e = base._run(["capacity"])
    assert "Leftovers" not in base._plain(plain_out) and "bswap capacity stop" not in plain_out, plain_out


def test_why_says_when_the_figure_shown_is_not_this_reading() -> None:
    """SPEC 12.7: in the panel the figure shown is the lowest reading of the last 180 s. `why`
    does one reading's arithmetic, so if a snapshot's two figures differ it must say so, or a
    person redoing the sum gets 6 and reads 3. Its own check compares the sum with this reading,
    not with the lowest. (A command has no history: `collect_once` shows its last reading, so on
    the live path the two are the same and the line stays out.)"""
    with _world(None, snapshot=base._snapshot(headroom=3, headroom_now=6)):
        rc, out, _err = base._run(["capacity", "why"])
        _rc, doc_out, _e = base._run(["capacity", "--json"])
    text = base._plain(out)
    assert rc == 0, rc
    assert "the figure shown is 3: the lowest of the readings this command has; this reading alone gives 6" in text, text
    assert base._arith_line(text, "= headroom").startswith("6 "), text
    assert "these lines give" not in text, "the sum of this reading was compared with the window's lowest"
    doc = json.loads(doc_out)
    assert (doc["headroom"], doc["headroom_now"], doc["arithmetic"]["headroom_now"]) == (3, 6, 6), doc
    with _world(None, snapshot=base._snapshot(headroom=6, headroom_now=6)):
        _rc, same, _e = base._run(["capacity", "why"])
    assert "the figure shown is" not in base._plain(same), same


# ---------------------------------------------------------------------------
# 5-10. Stopping
# ---------------------------------------------------------------------------


def test_stop_with_yes_sends_sigterm_to_the_root_and_wakes_the_panel() -> None:
    """Stop asks the root to quit and forces nothing: one SIGTERM, to the root only, and only after
    the output said what it is and why. --yes asks nothing. A sent stop wakes the running panel
    with the `capacity` scope so its row reads `stopping…` at once; exit 0 means it was sent."""
    table = _table()
    left = {row.pid: row for row in _engine_leftovers(table)}[BIG]
    killer = _Killer()
    built: list[dict[str, Any]] = []
    real_engine = capacity.CapacityEngine

    class _Recording(real_engine):  # type: ignore[misc, valid-type]
        """The real engine, recording what the command told it: the panel's pid (so the panel is
        refused as the panel) and the fleet's rows (so a live session's root is known)."""

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            built.append({"self_pid": kwargs.get("self_pid")})
            super().__init__(*args, **kwargs)

        def sample(self, sessions: Any = (), settings: Any = None) -> Any:
            built[-1]["sessions"] = tuple(sessions)
            return super().sample(sessions, settings)

    with _world(table):
        capacity.CapacityEngine = _Recording  # type: ignore[misc]
        try:
            run = _stop([TOKEN_BIG, "--yes"], table=table, killer=killer)
        finally:
            capacity.CapacityEngine = real_engine  # type: ignore[misc]
    assert built == [{"self_pid": base.PANEL_PID, "sessions": base.FLEET_ROWS}], built
    assert run.rc == 0 and killer.sent == [(BIG, signal.SIGTERM)], (run.rc, killer.sent, run.err)
    assert run.prompts == [] and run.wakes == [1], (run.prompts, run.wakes)
    assert "Stop node vitest" in run.out and TOKEN_BIG in run.out, run.out
    assert f"{capacity.LEFTOVER_WORDS[left.klass]} · {left.evidence}" in run.out, run.out
    assert "1.2 GB in 2 processes" in run.out and "forces nothing" in run.out, run.out
    assert "node vitest: Asked to stop." in run.out and run.err == "", (run.out, run.err)

    # The default waker is the existing wake protocol with the `capacity` scope.
    scopes: list[Any] = []
    saved = bswap_cli._notify_panel_wake
    try:
        bswap_cli._notify_panel_wake = lambda s, **_k: (scopes.append(tuple(s)), True)[1]  # type: ignore[assignment]
        with _world(table):
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                rc = bswap_cli._cmd_capacity_stop([TOKEN_SMALL, "-y"], table=table, killer=_Killer())
    finally:
        bswap_cli._notify_panel_wake = saved  # type: ignore[assignment]
    assert rc == 0 and scopes == [("capacity",)], (rc, scopes)

    # A waker that fails does not turn a sent stop into a failure: the wake is best effort.
    def broken() -> None:
        raise OSError("no panel")

    with _world(table):
        run = _stop([TOKEN_BIG, "--yes"], table=table, killer=_Killer(), waker=broken)
    assert run.rc == 0, run


def test_force_stop_warns_then_kills_the_leaves_first_and_the_root_last() -> None:
    """Force stop is SIGKILL to the whole tree, the child before its parent, so a runtime cannot
    respawn a worker between the two. Its prompt says what that costs: it ends the process and
    its children at once and unsaved work in them is lost."""
    table = _table()
    killer = _Killer()
    with _world(table):
        run = _stop([TOKEN_BIG, "--force"], table=table, killer=killer, answers=("y",))
    assert run.rc == 0 and killer.sent == [(BIG + 1, signal.SIGKILL), (BIG, signal.SIGKILL)], (run.rc, killer.sent, run.err)
    assert run.prompts == ["Force stop it? [y/N] "], run.prompts
    assert "Force stop node vitest" in run.out, run.out
    assert "ends it and its children at once" in run.out and "Unsaved work in them is lost" in run.out, run.out
    assert "node vitest: Force stopped." in run.out and run.wakes == [1], (run.out, run.wakes)

    plain = _Killer()
    with _world(table):
        asked = _stop([TOKEN_BIG], table=table, killer=plain, answers=("y",))
    assert asked.prompts == ["Stop it? [y/N] "] and plain.sent == [(BIG, signal.SIGTERM)], (asked.prompts, plain.sent)
    assert "Unsaved work" not in asked.out, "the plain stop warned as if it forced"


def test_anything_but_a_yes_stops_nothing() -> None:
    """The default is no: `n`, an empty answer, a closed stdin and Ctrl-C all stop nothing and exit
    1. With no terminal to ask on and no --yes, nothing is stopped either, and the error says
    --yes is what is needed; nothing is asked of a stdin that is not a person."""
    table = _table()
    for answer in ("n", "", "   ", "no", "maybe", EOFError(), KeyboardInterrupt()):
        killer = _Killer()
        with _world(table):
            run = _stop([TOKEN_BIG], table=table, killer=killer, answers=(answer,))
        assert run.rc == 1 and killer.sent == [] and run.wakes == [], (answer, run.rc, killer.sent)
        assert "Nothing was stopped." in run.out, (answer, run.out)
    for answer in ("y", "Y", " yes "):
        killer = _Killer()
        with _world(table):
            run = _stop([TOKEN_BIG], table=table, killer=killer, answers=(answer,))
        assert run.rc == 0 and killer.sent == [(BIG, signal.SIGTERM)], (answer, run.rc, killer.sent)

    for argv in ([TOKEN_BIG], [TOKEN_BIG, "--force"]):
        killer = _Killer()
        with _world(table):
            run = _stop(argv, table=table, killer=killer, terminal=False)
        assert run.rc == 1 and killer.sent == [] and run.prompts == [], (argv, run)
        assert "no terminal to ask on" in run.err and "--yes" in run.err, run.err


def test_a_bare_pid_or_a_malformed_token_is_a_usage_error_and_reaches_no_killer() -> None:
    """A pid alone may belong to another process by the time a person presses return (trap 2.2),
    so `stop 700` is a usage error (exit 2) that points at `bswap capacity orphans`, before any
    process is read; so is anything that is not exactly one well-formed token."""
    table = _table()

    class _Untouchable(StaticTable):
        def pids(self):  # type: ignore[override]
            raise AssertionError("a usage error read the process table")

    untouchable = _Untouchable(_leftover_procs(), base._host())
    for argv in (["700"], ["700."], ["abc"], ["-4.17"], ["700,1796"], [], [TOKEN_BIG, TOKEN_SMALL], [f"{BIG}.0"]):
        killer = _Killer()
        with _world(table):
            run = _stop(argv, table=untouchable, killer=killer)
        assert run.rc == 2 and killer.sent == [] and run.wakes == [], (argv, run.rc, run.err)
        assert "bswap capacity orphans" in run.err and run.out == "", (argv, run.err, run.out)
    with _world(table):
        run = _stop([TOKEN_BIG, "--now"], table=untouchable, killer=_Killer())
    assert run.rc == 2 and "Unknown option for `bswap capacity stop`" in run.err, run.err
    # Through the real dispatch too: exit 2 on stderr, nothing on stdout.
    with _world(table):
        rc, out, err = base._run(["capacity", "stop", "700", "--yes"])
    assert rc == 2 and out == "" and "bswap capacity orphans" in base._plain(err), (rc, out, err)


def test_the_never_row_is_refused_with_its_sentence() -> None:
    """A token whose start time is not the process's own is another process by now: refused as
    `changed`, and the process now holding that pid is not described (its label would be someone
    else's work). A process on a terminal and a launchd job are refused with their sentences, so
    is the panel, a live session and a pid that is gone; none of them reaches the killer."""
    table = _table()
    cases = {
        f"{BIG}.{START + BIG + 1}": capacity_stop.refusal_sentence("changed"),
        f"{TTY}.{START + TTY}": capacity_stop.refusal_sentence("terminal"),
        f"{JOB}.{START + JOB}": capacity_stop.refusal_sentence("launchd_job"),
        f"{base.PANEL_PID}.{1_000_001}": capacity_stop.refusal_sentence("panel"),
        f"99999.{START}": capacity_stop.refusal_sentence("gone"),
    }
    assert len(set(cases.values())) == len(cases), "two refusals share a sentence; the test could not tell them apart"
    for token, sentence in cases.items():
        killer = _Killer()
        with _world(table):
            run = _stop([token, "--yes"], table=table, killer=killer)
        assert run.rc == 1 and killer.sent == [] and run.wakes == [], (token, run.rc, killer.sent)
        assert sentence in run.err, (token, sentence, run.err)
        assert "Why:" not in run.out, (token, run.out)
    with _world(table):
        changed = _stop([f"{BIG}.{START + BIG + 1}", "--yes"], table=table, killer=_Killer())
    assert "node vitest" not in changed.err + changed.out, changed.err
    with _world(table):
        tty = _stop([f"{TTY}.{START + TTY}", "--yes"], table=table, killer=_Killer())
    assert tty.err.startswith("✗ node watch.js: "), tty.err
    # A live session's root is refused as a session, by name. The seat is given launchd as its
    # parent here: with a living parent it was refused as "has a parent" whether or not the
    # session rule (or the fleet's rows) worked, so this case could not fail for what it names.
    seated = _table()
    seated._procs[100]["ppid"] = 1  # noqa: SLF001
    seated._procs[100]["env"] = {"XPC_SERVICE_NAME": "0"}  # noqa: SLF001
    killer = _Killer()
    with _world(seated):
        seat = _stop([f"100.{seated._procs[100]['start_us']}", "--yes"], table=seated, killer=killer)  # noqa: SLF001
    assert seat.rc == 1 and killer.sent == [], (seat.rc, killer.sent)
    assert "live Claude Code session" in seat.err, seat.err
    # A leftover with a live session under it is not one: the whole tree would be ended.
    under = _table()
    under._procs[BIG + 2] = base._proc(BIG, 500, ("claude", "-p"), base.CLAUDE, comm="9.9.9", start_us=START + BIG + 2)  # noqa: SLF001
    killer = _Killer()
    with _world(under):
        held = _stop([TOKEN_BIG, "--force", "--yes"], table=under, killer=killer)
        _rc, listed, _e = base._run(["capacity", "orphans"])
    assert held.rc == 1 and killer.sent == [] and "still in use" in held.err, (held.rc, killer.sent, held.err)
    assert TOKEN_BIG not in listed and TOKEN_SMALL in listed, listed


def test_the_question_says_why_once_and_without_a_dangling_dot() -> None:
    """The line a person reads before answering. The first build wrote its own
    ``<class word> · <evidence>`` here: a listed leftover read "detached · detached, 79 h",
    and one with no evidence "big · ". It is the same sentence as the list's."""
    here = str(Path(__file__).resolve().parent)  # a folder that exists, so nothing reads as deleted
    table = _table()
    for pid in (BIG, BIG + 1, SMALL):
        table._procs[pid]["cwd"] = here  # noqa: SLF001
    with _world(table):
        listed = _stop([TOKEN_SMALL, "--yes"], table=table, killer=_Killer())
        big = _stop([TOKEN_BIG, "--yes"], table=table, killer=_Killer())
    why = [line.strip() for line in base._plain(listed.out).splitlines() if line.strip().startswith("Why:")]
    assert len(why) == 1 and why[0].startswith("Why:   detached, ") and "detached · detached" not in why[0], why
    why_big = [line.strip() for line in base._plain(big.out).splitlines() if line.strip().startswith("Why:")]
    assert len(why_big) == 1 and why_big[0].startswith("Why:   big · detached, "), why_big
    assert not any(line.rstrip().endswith("·") for line in why + why_big), (why, why_big)


def test_with_no_killer_given_a_test_run_signals_nothing() -> None:
    """The real command passes no killer, and under CC_USAGE_WIDGET_NO_REVEAL that signals
    nothing: the outcome is `suppressed`, which is not a stop, so the exit code is 1 and the panel
    is not woken. Run through the real dispatch with the real default seams."""
    assert os.environ.get("CC_USAGE_WIDGET_NO_REVEAL") == "1"
    with _world(_table()) as _env:
        rc, out, err = base._run(["capacity", "stop", TOKEN_BIG, "--yes"])
    assert rc == 1, (rc, out, err)
    assert "Nothing was signalled: this is a test run." in base._plain(err), err
    assert "Asked to stop" not in out, out


# ---------------------------------------------------------------------------
# 11. Privacy
# ---------------------------------------------------------------------------


def test_a_canary_never_prints_on_any_orphans_or_stop_path() -> None:
    """Trap 2.9: an argv can hold a token, a folder names a client, an environment holds keys. The
    canary is planted in all three on every leftover and refused process, and in a fleet row's
    folder, and reaches neither stdout, stderr nor a prompt on any path. The control: each run's
    own label prints, so the scan reads the stream where a leak would land."""
    table = _table(canary=True)
    big = f"{BIG}.{START + BIG}"
    rows = (fleet_mod.SessionRow(pid=100, cwd=f"/clients/{CANARY}/placemark-9z", name="", status="busy"),)
    streams: list[str] = []
    with _world(table, fleet_rows=rows):
        for argv in (["capacity", "orphans"], ["capacity", "orphans", "--json"], ["capacity"], ["capacity", "--json"],
                     ["doctor"], ["doctor", "--json"], ["capacity", "stop", big, "--yes"]):
            rc, out, err = base._run(argv)
            streams.append(out + err)
        assert "node vitest" in streams[0] and "node vitest" in streams[-1], "control: the label must print"
        runs = [
            _stop([big, "--yes"], table=table, killer=_Killer()),
            _stop([big, "--force"], table=table, killer=_Killer(), answers=("y",)),
            _stop([big], table=table, killer=_Killer(), answers=("n",)),
            _stop([big], table=table, killer=_Killer(), terminal=False),
            _stop([f"{TTY}.{START + TTY}", "--yes"], table=table, killer=_Killer()),
            _stop([f"{JOB}.{START + JOB}", "--yes"], table=table, killer=_Killer()),
            _stop([f"{BIG}.{START + BIG + 1}", "--yes"], table=table, killer=_Killer()),
        ]
    for run in runs:
        streams.append(run.out + run.err + "".join(run.prompts))
    assert all("node" in s for s in streams[-len(runs):-1]), "control: every stop path prints its label"

    # A reading that fails names the exception's TYPE only: its message can carry a path.
    class _Exploding(StaticTable):
        def pids(self):  # type: ignore[override]
            raise RuntimeError(f"cannot read /clients/{CANARY}/orbit")

    killer = _Killer()
    with _world(table):
        failed = _stop([big, "--yes"], table=_Exploding(_leftover_procs(canary=True), base._host()), killer=killer)
    assert failed.rc == 1 and killer.sent == [] and "the reading failed (RuntimeError)" in failed.err, failed
    streams.append(failed.out + failed.err)
    for text in streams:
        assert CANARY not in text, text


# ---------------------------------------------------------------------------
# 12-13. The doctor, the TUI and registration
# ---------------------------------------------------------------------------


def _left(pid: int, mb: int, klass: str = "listed") -> capacity.Leftover:
    return capacity.Leftover(pid=pid, start_us=START + pid, label="node vitest", klass=klass, evidence="detached, 72 h",
                             footprint=mb * MIB, procs=2)


def test_the_doctor_counts_a_leftover_of_a_gigabyte_or_more() -> None:
    """The Machine section shows how many leftovers there are and their total size. Only one whose
    tree holds 1 GB or more is a doctor issue: small detached processes are normal on a working Mac
    (SPEC 12.1 found two, 68 MB and 50 MB), and `--strict` must not go red for them. The TUI's
    counter reads the same issues, so the two counts cannot disagree."""
    settings = {"capacity_self_cap_mb": 1024}

    def issues(*lefts: capacity.Leftover) -> list[str]:
        return bswap_cli._capacity_issues(base._snapshot(leftovers=tuple(lefts)), settings, 90 * MIB)

    assert issues(_left(1, 1024)) == ["Machine: leftover node vitest (detached) holds 1.0 GB; see `bswap capacity orphans`"], issues(_left(1, 1024))
    assert issues(_left(1, 1023)) == [], "a leftover under 1 GB became an issue"
    assert len(issues(_left(1, 4096, "big"), _left(2, 64), _left(3, 2048, "likely"))) == 2
    assert bswap_cli._capacity_issues(base._snapshot(ok=False, leftovers=(_left(1, 4096),)), settings, None) == []

    calm = base._doctor_json(table=_table(without=(BIG, BIG + 1, SMALL)))
    with_left = base._doctor_json(table=_table())
    machine = with_left["machine"]
    assert calm["machine"]["leftovers"] == {"count": 0, "footprint_bytes": 0, "items": []}, calm["machine"]["leftovers"]
    assert (machine["leftovers"]["count"], machine["leftovers"]["footprint_bytes"]) == (2, 1264 * MIB), machine["leftovers"]
    assert [row["token"] for row in machine["leftovers"]["items"]] == [TOKEN_BIG, TOKEN_SMALL], machine["leftovers"]
    assert [i for i in machine["issues"] if "leftover" in i] == [
        f"Machine: leftover node vitest ({capacity.LEFTOVER_WORDS[_engine_leftovers(_table())[0].klass]}) holds 1.2 GB; see `bswap capacity orphans`"
    ], machine["issues"]
    assert with_left["issues_count"] == calm["issues_count"] + 1, (with_left["issues_count"], calm["issues_count"])
    assert base._doctor_json(table=_table(), live_flag=None)["machine"]["leftovers"] is None

    with _world(_table()):
        _rc, out, _e = base._run(["doctor"])
    section = base._plain(out)[base._plain(out).index("5. Machine (Capacity)"):]
    assert "Leftovers: 2 · 1.2 GB together" in section, section
    assert section.count("⚠ Machine: leftover") == 1, section
    with _world(_table(without=(BIG, BIG + 1, SMALL))):
        _rc, none_out, _e = base._run(["doctor"])
    assert "Leftovers:" not in base._plain(none_out), none_out

    try:
        import claude_swap.tui.dashboard as cswap_dash
        from claude_swap.tui.app import CswapApp
    except Exception as exc:
        raise _Skip(f"claude_swap's TUI is not importable ({type(exc).__name__})")

    def tui_screen() -> Any:
        app = bswap_cli._build_belkins_tui_app(SimpleNamespace(), start="dashboard", detected="dark")
        pushed: list[Any] = []
        orig_push = CswapApp.push_screen
        try:
            CswapApp.push_screen = lambda self, scr, *a, **kw: pushed.append(scr)  # type: ignore[method-assign]
            app.push_screen(cswap_dash.DashboardScreen())
        finally:
            CswapApp.push_screen = orig_push  # type: ignore[method-assign]
        return pushed[0]

    with _world(_table(without=(BIG, BIG + 1, SMALL))):
        calm_count = base._health_count(tui_screen()._doctor_entries())
    with _world(_table()):
        screen = tui_screen()
        left_count = base._health_count(screen._doctor_entries())
        cap_entries = screen._capacity_entries()
    assert left_count - calm_count == 1 == with_left["issues_count"] - calm["issues_count"], (calm_count, left_count)
    labels = [lbl for lbl, _aid in cap_entries]
    assert ("LEFTOVERS", "__section__:capacity-leftovers") in cap_entries, cap_entries
    assert any(TOKEN_BIG in lbl and "node vitest" in lbl and "1.2 GB" in lbl for lbl in labels), labels
    assert any("bswap capacity stop <token>" in lbl for lbl in labels), labels
    # Display only: no row of the submenu is an action that could stop anything.
    assert all(aid in ("capacity-refresh", "back") or aid.startswith("__section__:") for _l, aid in cap_entries), cap_entries


def test_the_subcommands_are_registered_everywhere_the_others_are() -> None:
    """`orphans`, `leftovers` and `stop` sit where `sessions`, `tools` and `why` sit: the help (which
    documents the new JSON keys), the grouped `bswap help`, the shell completions, and the
    did-you-mean hint for a typo, which never runs anything."""
    with _world(_table()):
        rc, out, err = base._run(["capacity", "--help"])
        rc_stop_help, stop_help, _e = base._run(["capacity", "stop", "--help"])
        rc_typo, _o, typo_err = base._run(["capacity", "orphan"])
        rc_typo2, _o2, typo_err2 = base._run(["capacity", "stpo"])
    text = base._plain(out)
    assert rc == 0 and rc_stop_help == 0 and err == "", (rc, err)
    assert "bswap capacity orphans [--json]" in text and "bswap capacity stop <token> [--force] [--yes]" in text, text
    for key in ("headroom_now", "leftovers", *EXPECTED_LEFTOVER_KEYS):
        assert key in text, key
    assert "bswap capacity stop <token>" in base._plain(stop_help)
    assert rc_typo == 2 and "Did you mean `bswap capacity orphans`?" in typo_err, typo_err
    assert rc_typo2 == 2 and "Did you mean `bswap capacity stop`?" in typo_err2, typo_err2
    help_out = io.StringIO()
    with contextlib.redirect_stdout(help_out):
        bswap_cli._cmd_help()
    grouped = base._plain(help_out.getvalue())
    assert "bswap capacity orphans [--json]" in grouped and "bswap capacity stop <token> [--force] [--yes]" in grouped
    for shell in ("zsh", "bash", "fish"):
        script = bswap_cli._render_completions(shell)
        for word in ("orphans", "leftovers", "stop", "--force", "--yes"):
            assert re.search(rf"capacity\b.*(?<![\w-]){re.escape(word)}(?![\w-])", script), (shell, word)


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


def test_the_stop_command_asks_launchd_and_refuses_an_origin_that_was_not_read() -> None:
    """The command builds an engine of its own. Beside the real process table it must ask launchd
    as the panel does: without that, a launchd job whose environment cannot be read, which the
    panel refuses, could be stopped from a terminal by its token (the wave-5 review). Here the
    table says it reads live processes and launchd's list cannot be read: refused, nothing sent."""
    rows = _leftover_procs()
    rows[BIG] = dict(rows[BIG], env=None)
    table = StaticTable(rows, base._host())
    saved = capacity.reads_live_processes, capacity.launchd_job_pids
    asked: list[int] = []

    def unread() -> None:
        asked.append(1)
        return None

    capacity.reads_live_processes = lambda table: True  # type: ignore[assignment]
    capacity.launchd_job_pids = unread  # type: ignore[assignment]
    try:
        killer = _Killer()
        with _world(table):
            got = _stop([TOKEN_BIG, "--yes"], table=table, killer=killer)
        assert got.rc != 0 and killer.sent == [], (got.rc, killer.sent)
        assert capacity_stop.refusal_sentence("origin_unread") in got.out + got.err, (got.out, got.err)
        assert asked, "launchd was never asked"
        # A list that was read and does not hold the pid leaves the process stoppable, as before.
        capacity.launchd_job_pids = lambda: frozenset()  # type: ignore[assignment]
        killer = _Killer()
        with _world(table):
            got = _stop([TOKEN_BIG, "--yes"], table=table, killer=killer)
        assert got.rc == 0 and [pid for pid, _sig in killer.sent] == [BIG], (got.rc, got.err, killer.sent)
    finally:
        capacity.reads_live_processes, capacity.launchd_job_pids = saved  # type: ignore[assignment]


def test_the_listing_asks_launchd_through_its_recording_wrapper() -> None:
    """`bswap capacity orphans` hands the engine a wrapper around the process table, and the
    rule "is this the real table" says no to any wrapper: so the listing passes launchd's reader
    itself, by asking the table inside. Without it the listing would offer for Stop a process
    that `bswap capacity stop` then refuses (found while checking the wave-5 review)."""
    rows = _leftover_procs()
    rows[BIG] = dict(rows[BIG], env=None)
    fixture = StaticTable(rows, base._host())
    saved = (capacity.reads_live_processes, capacity.launchd_job_pids, capacity.default_table, capacity.run_ps,
             bswap_cli._capacity_live_reads_allowed)
    asked: list[int] = []

    def unread() -> None:
        asked.append(1)
        return None

    capacity.reads_live_processes = lambda table: table is fixture  # type: ignore[assignment]
    capacity.launchd_job_pids = unread  # type: ignore[assignment]
    capacity.default_table = lambda: fixture  # type: ignore[assignment]
    capacity.run_ps = lambda argv, timeout: ""  # type: ignore[assignment]
    bswap_cli._capacity_live_reads_allowed = lambda: True  # type: ignore[assignment]
    try:
        with _world(fixture):
            snap, _host = bswap_cli._capacity_sample(base.FLEET_ROWS, {}, quick=True, panel_pid=base.PANEL_PID)
        assert snap.ok, snap.notes
        listed = {left.pid for left in snap.leftovers}
        assert BIG not in listed and SMALL in listed, listed
        assert asked, "launchd was never asked"
    finally:
        (capacity.reads_live_processes, capacity.launchd_job_pids, capacity.default_table, capacity.run_ps,
         bswap_cli._capacity_live_reads_allowed) = saved  # type: ignore[assignment]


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
    skipped: list[str] = []
    tests = _tests()
    for name, func in tests:
        try:
            func()
        except (_Skip, base._Skip) as why:
            skipped.append(name)
            print(f"skip  {name}  ({why})")
        except Exception:
            failures.append(name)
            print(f"FAIL  {name}")
            print(traceback.format_exc().rstrip())
        else:
            print(f"pass  {name}")
    total = len(tests)
    passed = total - len(failures) - len(skipped)
    print(f"\n{passed} passed, {len(failures)} failed, {len(skipped)} skipped, out of {total}")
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
    sys.exit(main())
