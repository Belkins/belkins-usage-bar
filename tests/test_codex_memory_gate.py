"""The Codex entry point of the memory gate: ``tools/agent_memory_gate.py --codex`` (SPEC-CAPACITY.md 18.3).

What each test defends:

===  ======================================================================  =============================================================
 1   the payload Codex 0.173 sends is read, and the answer is one it accepts  :func:`test_a_codex_payload_is_held_and_answered_in_codex_shape`
 2   no fresh answer, or a Mac with room: the call goes on silently           :func:`test_no_fresh_answer_or_room_lets_a_codex_call_go_on_silently`
 3   no then yes within the bound: it waits, then says how long and why      :func:`test_a_full_mac_that_frees_holds_a_codex_call_until_it_does`
 4   the total wait never passes AMG_WAIT_S                                   :func:`test_a_codex_wait_never_passes_its_bound`
 5   an answer that becomes unreadable mid-wait ends the wait, no cooldown    :func:`test_an_answer_that_vanishes_mid_wait_ends_the_codex_wait`
5b   no read starts past the bound; held to the bound cools, any last answer  :func:`test_no_read_starts_after_the_bound_and_a_wait_to_the_bound_cools_the_session`
 6   the off file and AMG_OFF switch the Codex entry off too                  :func:`test_the_off_switches_turn_the_codex_gate_off`
 7   held once to the bound, then not again for 600 s, then held again        :func:`test_a_session_held_to_its_bound_is_not_held_again_for_600_s`
 8   two sessions cool apart; calls without an id are one session             :func:`test_two_sessions_cool_apart`
 9   AMG_CODEX_COOLDOWN_S: default 600, clamped 0 to 3600                     :func:`test_the_cooldown_setting_is_clamped`
10   the state file: mode 0600, a time and nothing else, inside its folder    :func:`test_the_cooldown_file_holds_a_time_and_nothing_else`
11   a broken or future cooldown file frees nobody                            :func:`test_a_broken_or_future_cooldown_file_frees_nobody`
12   cooldown files older than a day are swept, and only those                :func:`test_cooldown_files_older_than_a_day_are_swept`
13   tools the matcher should not send, other events and garbage: silence     :func:`test_tools_the_matcher_should_not_send_and_garbage_pass_silently`
14   the Codex log line holds codes and numbers, never the tool's input       :func:`test_the_codex_log_line_holds_no_tool_input`
15   no argument is Claude Code's gate as before; only --codex selects Codex  :func:`test_the_arguments_select_the_entry_point`
16   end to end as Codex runs it: a subprocess, stdin, JSON stdout            :func:`test_end_to_end_as_codex_runs_it`
===  ======================================================================  =============================================================

Every file is in a temporary folder (``AMG_ROOM``, ``AMG_STATE_DIR``): no test reads or writes
``~/.claude`` or ``~/.codex``. Waits run on a fake clock, except the end-to-end test, whose bound
is a fraction of a second. Synthetic names only (``orbit-7c``, ``/work/orbit``).

Run directly::

    PY=~/.local/share/uv/tools/claude-swap/bin/python
    CC_USAGE_WIDGET_NO_REVEAL=1 $PY tests/test_codex_memory_gate.py
"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")
os.environ.setdefault("CC_USAGE_WIDGET_HOME", tempfile.mkdtemp(prefix="amg-codex-test-"))

HOOK = ROOT / "tools" / "agent_memory_gate.py"
_spec = importlib.util.spec_from_file_location("agent_memory_gate", HOOK)
assert _spec is not None and _spec.loader is not None
amg = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(amg)

CANARY_COMMAND = "AMG_CANARY_COMMAND_orbit_secret"
SESSION_A = "01a24c3d-0000-7000-8000-00000000000a"
SESSION_B = "01a24c3d-0000-7000-8000-00000000000b"

# The keys Codex 0.173's own schema allows (pre-tool-use.command.output, read from the binary
# on 5 Dec 2026). additionalProperties is false at both levels: any other key is refused.
CODEX_OUTPUT_KEYS = {"continue", "decision", "hookSpecificOutput", "reason", "stopReason", "suppressOutput",
                     "systemMessage"}
CODEX_HSO_KEYS = {"additionalContext", "hookEventName", "permissionDecision", "permissionDecisionReason",
                  "updatedInput"}


def _case() -> tuple[Path, dict[str, str]]:
    folder = Path(tempfile.mkdtemp(prefix="amg-codex-case-"))
    env = {"AMG_ROOM": str(folder / "room.json"), "AMG_STATE_DIR": str(folder / "state"), "AMG_WAIT_S": "90"}
    return folder, env


def _write(env: dict[str, str], machine: str, *, at: float, reasons: list[str] | None = None) -> None:
    doc = {"schema": "bswap.room/1", "written_at": at, "read_at": at - 1, "verdict": machine, "machine": machine,
           "quota": "yes", "reasons": ["swapping"] if reasons is None and machine == "no" else (reasons or []),
           "headroom": 0, "wall_pct": 81, "sessions": 9, "helpers": 2, "queue": None}
    Path(env["AMG_ROOM"]).write_text(json.dumps(doc))


def _payload(tool: str = "Bash", session: str | None = SESSION_A, **over: Any) -> dict[str, Any]:
    """Every key Codex 0.173's input schema requires for a PreToolUse (pre-tool-use.command.input)."""
    base: dict[str, Any] = {
        "cwd": "/work/orbit",
        "hook_event_name": "PreToolUse",
        "model": "model-x",
        "permission_mode": "default",
        "tool_input": {"command": f"make orbit-7c {CANARY_COMMAND}"},
        "tool_name": tool,
        "tool_use_id": "call_orbit_1",
        "transcript_path": None,
        "turn_id": "turn-1",
    }
    if session is not None:
        base["session_id"] = session
    base.update(over)
    return base


class _Clock:
    """Wall and monotonic time that move only when the gate sleeps (or a test moves them)."""

    def __init__(self, wall: float = 5000.0) -> None:
        self.wall = wall
        self.mono = 100.0
        self.sleeps: list[float] = []
        self.on_sleep: Any = None

    def sleep(self, seconds: float) -> None:
        assert seconds >= 0, seconds
        self.sleeps.append(seconds)
        if len(self.sleeps) > 500:
            raise AssertionError("the wait never ended")
        self.wall += seconds
        self.mono += seconds
        if self.on_sleep is not None:
            self.on_sleep(self)

    def advance(self, seconds: float) -> None:
        self.wall += seconds
        self.mono += seconds

    def seams(self, spread: float = 0.0) -> dict[str, Any]:
        return {"sleep": self.sleep, "clock": lambda: self.wall, "monotonic": lambda: self.mono,
                "spread": lambda: spread}


def _run(payload: Any, env: dict[str, str], clock: _Clock, spread: float = 0.0,
         argv: list[str] | None = None) -> tuple[int, str]:
    out = io.StringIO()
    raw = payload if isinstance(payload, str) else json.dumps(payload)
    status = amg.main(io.StringIO(raw), out, env, ["--codex"] if argv is None else argv, **clock.seams(spread))
    return status, out.getvalue()


def _context(out: str) -> str:
    doc = json.loads(out)
    assert set(doc) == {"hookSpecificOutput"}, doc
    hso = doc["hookSpecificOutput"]
    assert set(hso) == {"hookEventName", "additionalContext"}, hso
    assert hso["hookEventName"] == "PreToolUse"
    assert set(doc) <= CODEX_OUTPUT_KEYS and set(hso) <= CODEX_HSO_KEYS, doc
    assert "permissionDecision" not in hso, "the gate never decides: no deny, and Codex refuses an allow"
    text = str(hso["additionalContext"])
    assert "\n" not in text and text, "additionalContext is one line"
    return text


def _log(env: dict[str, str]) -> list[dict[str, Any]]:
    path = Path(env["AMG_STATE_DIR"]) / "log.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines()]


def _cool_files(env: dict[str, str]) -> list[Path]:
    folder = Path(env["AMG_STATE_DIR"]) / "codex"
    return sorted(p for p in folder.iterdir() if p.is_file()) if folder.is_dir() else []


def _full_until_bound(env: dict[str, str], clock: _Clock) -> None:
    """A Mac that stays full: the answer is rewritten fresh as ``no`` at every re-read."""
    _write(env, "no", at=clock.wall)
    clock.on_sleep = lambda c: _write(env, "no", at=c.wall)


def _held(payload: dict[str, Any], env: dict[str, str], clock: _Clock) -> bool:
    """One call on a Mac that stays full: True when it was held (slept), False when it went on
    at once with no output. Anything in between fails the test."""
    _full_until_bound(env, clock)
    before = len(clock.sleeps)
    status, out = _run(payload, env, clock)
    assert status == 0
    if len(clock.sleeps) == before:
        assert out == "", out
        return False
    assert "still full" in _context(out), out
    return True


# ---------------------------------------------------------------------------


def test_a_codex_payload_is_held_and_answered_in_codex_shape() -> None:
    """SPEC 18.3: Codex hooks have Claude Code's shape. The payload below carries every key Codex
    0.173's input schema requires; the answer must use only keys its output schema allows
    (``additionalProperties: false``), or Codex would reject the hook's output as invalid and
    the person would see an error on every held call."""
    folder, env = _case()
    clock = _Clock()
    env["AMG_WAIT_S"] = "12"
    _full_until_bound(env, clock)
    status, out = _run(_payload(), env, clock)
    assert status == 0
    text = _context(out)
    assert "still full after 12 s" in text and "the Mac is swapping" in text, text
    assert sum(clock.sleeps) == 12.0, clock.sleeps
    # spawn_agent, Codex's own tool that starts an agent, is held too.
    folder, env = _case()
    clock = _Clock()
    _write(env, "no", at=clock.wall)
    clock.on_sleep = lambda c: _write(env, "yes", at=c.wall)
    assert "waited 5 s" in _context(_run(_payload("spawn_agent"), env, clock)[1])


def test_no_fresh_answer_or_room_lets_a_codex_call_go_on_silently() -> None:
    """SPEC 16.2 through --codex: missing, unreadable, malformed, older than 60 s or ahead of
    the clock, the call goes on silently; so does a machine half of yes, tight or unknown. Under
    Codex the gate sees every shell command, so a gate that held on anything but a fresh ``no``
    would slow every command on the Mac."""
    folder, env = _case()
    clock = _Clock()
    assert _run(_payload(), env, clock) == (0, ""), "missing file"
    _write(env, "no", at=clock.wall - 61)
    assert _run(_payload(), env, clock) == (0, ""), "a no 61 s old held the call"
    _write(env, "no", at=clock.wall + 30)
    assert _run(_payload(), env, clock) == (0, ""), "a no from the future held the call"
    for text in ("{", "[]", json.dumps({"schema": "bswap.room/2", "written_at": clock.wall, "machine": "no"}),
                 json.dumps({"schema": "bswap.room/1", "machine": "no"})):
        Path(env["AMG_ROOM"]).write_text(text)
        assert _run(_payload(), env, clock) == (0, ""), text
    for machine in ("yes", "tight", "unknown"):
        _write(env, machine, at=clock.wall)
        assert _run(_payload(), env, clock) == (0, ""), machine
    Path(env["AMG_ROOM"]).unlink()
    Path(env["AMG_ROOM"]).mkdir()
    assert _run(_payload(), env, clock) == (0, ""), "an unreadable answer (a folder) held the call"
    assert clock.sleeps == [], clock.sleeps
    assert _log(env) == [] and _cool_files(env) == []


def test_a_full_mac_that_frees_holds_a_codex_call_until_it_does() -> None:
    """SPEC 16.2 through --codex: re-read every 5 s with up to 2 s of spread; when the answer
    stops being ``no`` the call goes on with one line saying how long and why. A wait that
    ended because the Mac freed is not a reason to cool the session: the next full moment
    should hold it again."""
    folder, env = _case()
    clock = _Clock()
    _write(env, "no", at=clock.wall)
    clock.on_sleep = lambda c: _write(env, "tight" if len(c.sleeps) >= 3 else "no", at=c.wall)
    status, out = _run(_payload(), env, clock, spread=1.5)
    assert status == 0
    assert clock.sleeps == [6.5, 6.5, 6.5], clock.sleeps
    text = _context(out)
    assert "waited 20 s" in text and "the Mac is swapping" in text and "tight" in text, text
    assert _log(env)[-1]["outcome"] == "cleared"
    assert _cool_files(env) == [], "a cleared wait cooled the session"
    folder, env = _case()
    clock = _Clock()
    _write(env, "no", at=clock.wall)
    clock.on_sleep = lambda c: _write(env, "yes", at=c.wall)
    _run(_payload(), env, clock, spread=50.0)
    assert clock.sleeps == [7.0], "the spread is capped at 2 s whatever the random source says"


def test_a_codex_wait_never_passes_its_bound() -> None:
    """SPEC 16.2 through --codex: never waits past its bound. Codex kills a hook at its timeout
    and the person waits on every held command: the sleeps add up to AMG_WAIT_S, at most 100 s,
    and a value that is not a number is the default 90."""
    for raw, bound in (("90", 90.0), ("7", 7.0), ("0", 0.0), ("500", 100.0), ("lots", 90.0), ("-3", 0.0),
                       ("inf", 90.0)):
        folder, env = _case()
        env["AMG_WAIT_S"] = raw
        clock = _Clock()
        _full_until_bound(env, clock)
        status, out = _run(_payload(), env, clock, spread=2.0)
        assert status == 0
        assert abs(sum(clock.sleeps) - bound) < 1e-9, (raw, clock.sleeps)
        assert all(s <= 7.0 for s in clock.sleeps), clock.sleeps
        assert "still full" in _context(out)


def test_an_answer_that_vanishes_mid_wait_ends_the_codex_wait() -> None:
    """A panel that quits while a command waits leaves no answer: waiting on would be waiting on
    nothing. The call goes on and says why, and the session is not cooled, since the wait did
    not run to its bound."""
    folder, env = _case()
    clock = _Clock()
    _write(env, "no", at=clock.wall)
    clock.on_sleep = lambda c: Path(env["AMG_ROOM"]).unlink()
    status, out = _run(_payload(), env, clock)
    assert status == 0 and clock.sleeps == [5.0], clock.sleeps
    assert "can no longer be read" in _context(out)
    assert _log(env)[-1]["outcome"] == "unread"
    assert _cool_files(env) == []


class _SlowReads:
    """Make every read of the answer file take *seconds* on the fake clock, and record when each
    one started (seconds since *clock* was made, on its monotonic time).

    ``then`` runs after the time has passed and before the real read, so a test can change the
    file while a read is under way. A stand-in for a panel whose disk or file system is slow:
    the second reader of wave 6 measured a gate that read again after its bound with this."""

    def __init__(self, clock: _Clock, seconds: float, then: Any = None) -> None:
        self.clock = clock
        self.seconds = seconds
        self.then = then
        self.starts: list[float] = []
        self._real = amg.read_room

    def __enter__(self) -> "_SlowReads":
        def slow(path: str, now: float) -> Any:
            self.starts.append(self.clock.mono - 100.0)
            self.clock.advance(self.seconds)
            if self.then is not None:
                self.then(self.clock)
            return self._real(path, self.clock.wall)

        amg.read_room = slow
        return self

    def __exit__(self, *exc: Any) -> None:
        amg.read_room = self._real


def test_no_read_starts_after_the_bound_and_a_wait_to_the_bound_cools_the_session() -> None:
    """Wave 6 review (G1): with AMG_WAIT_S=5 and reads that took 3 s, the gate read again after its
    bound, held 8 s and ran 11 s end to end; and when that late read said yes, no cooldown was
    written, so the same session could be held again at once. Codex kills a hook at its timeout
    and the person waits on every held shell command, so the bound must be a bound: no read
    starts once it has passed, the hold passes it by at most the one read already under way,
    and a session held to its bound cools whatever that last read said."""
    # A Mac that stays full, reads of 3 s, a bound of 12 s: reads start at 0 (before the
    # wait) and 8 (after a 5 s sleep); the next sleep ends at the bound and nothing is read.
    folder, env = _case()
    env["AMG_WAIT_S"] = "12"
    clock = _Clock()
    _full_until_bound(env, clock)
    with _SlowReads(clock, 3.0) as reads:
        status, out = _run(_payload(), env, clock)
    assert status == 0 and "still full after 12 s" in _context(out), out
    assert reads.starts == [0.0, 8.0], reads.starts
    assert clock.mono - 100.0 == 15.0, "end to end: the first read (3 s) and the 12 s bound, no more"
    assert _log(env)[-1]["waited_s"] == 12.0, _log(env)
    # The reviewer's case: AMG_WAIT_S=5, and the Mac frees at the very moment the bound strikes.
    # No read starts at 5 s, so the wait ran to its bound: the session cools.
    folder, env = _case()
    env["AMG_WAIT_S"] = "5"
    clock = _Clock()
    _write(env, "no", at=clock.wall)
    clock.on_sleep = lambda c: _write(env, "yes", at=c.wall)
    status, out = _run(_payload(), env, clock)
    assert status == 0 and clock.sleeps == [5.0], clock.sleeps
    text = _context(out)
    assert "still full after 5 s" in text and "not held again for 10 minutes" in text, text
    assert _log(env)[-1]["outcome"] == "timeout"
    assert len(_cool_files(env)) == 1, "a wait that ran to its bound did not cool the session"
    # A read already under way when the bound strikes finishes and its answer stands (yes, 8 s
    # held against a bound of 7), and the session still cools: it was held to its bound.
    for then, outcome, words in ((lambda c: _write(env, "yes", at=c.wall), "cleared", "now says the machine is yes"),
                                 (lambda c: Path(env["AMG_ROOM"]).unlink(), "unread", "can no longer be read")):
        folder, env = _case()
        env["AMG_WAIT_S"] = "7"
        clock = _Clock()
        _full_until_bound(env, clock)
        clock.on_sleep = None
        with _SlowReads(clock, 3.0, then=lambda c, then=then: then(c) if c.mono - 100.0 > 3.0 else None) as reads:
            status, out = _run(_payload(), env, clock)
        assert status == 0 and reads.starts == [0.0, 8.0], reads.starts
        text = _context(out)
        assert "waited 8 s" in text and words in text and "not held again for 10 minutes" in text, text
        assert _log(env)[-1]["outcome"] == outcome and _log(env)[-1]["waited_s"] == 8.0, _log(env)
        assert len(_cool_files(env)) == 1, f"a wait held past its bound ({outcome}) did not cool the session"
        assert not _held(_payload(), env, clock), f"the same session was held again at once ({outcome})"


def test_the_off_switches_turn_the_codex_gate_off() -> None:
    """SPEC 18.3: the same off switch. A person whose Codex must run now needs the one switch they
    already know, the ``OFF`` file or ``AMG_OFF=1``, to stop the Codex hook at once as well."""
    folder, env = _case()
    clock = _Clock()
    _full_until_bound(env, clock)
    assert _run(_payload(), {**env, "AMG_OFF": "1"}, clock) == (0, "")
    assert clock.sleeps == []
    assert _held(_payload(), {**env, "AMG_OFF": "0"}, _Clock(clock.wall)), "AMG_OFF=0 switched it off"
    folder, env = _case()
    clock = _Clock()
    state = Path(env["AMG_STATE_DIR"])
    state.mkdir(parents=True, exist_ok=True)
    (state / "OFF").write_text("")
    _full_until_bound(env, clock)
    assert _run(_payload(), env, clock) == (0, "")
    assert _run(_payload("spawn_agent"), env, clock) == (0, "")
    assert clock.sleeps == []


def test_a_session_held_to_its_bound_is_not_held_again_for_600_s() -> None:
    """SPEC 18.3: after a wait that ran to its bound the same Codex session is not held again for
    10 minutes. Codex has no agent-only tool the gate can rely on, so it holds shell commands;
    holding every command of a session for 90 s on a Mac that stays full would stall it for
    good. Held once, then every call goes on at once until 600 s have passed, then held again."""
    folder, env = _case()
    env["AMG_WAIT_S"] = "12"
    clock = _Clock()
    assert _held(_payload(), env, clock), "the first call on a full Mac was not held"
    cooled_at = clock.wall
    status, out = _run(_payload(), env, clock)
    assert (status, out) == (0, "") and len(clock.sleeps) == 3, "the next call was held again at once"
    clock.advance(599.0 - (clock.wall - cooled_at))
    assert not _held(_payload(), env, clock), "held again 599 s after the cooldown began"
    assert not _held(_payload("spawn_agent"), env, clock), "the cooldown is the session's, every tool"
    clock.advance(2.0)
    assert _held(_payload(), env, clock), "not held again 601 s after the cooldown began"
    # The note says the session is let off, so the agent knows why its next calls go on.
    folder, env = _case()
    clock = _Clock()
    env["AMG_WAIT_S"] = "3"
    _full_until_bound(env, clock)
    text = _context(_run(_payload(), env, clock)[1])
    assert "not held again for 10 minutes" in text, text
    assert _log(env)[-1]["outcome"] == "timeout"


def test_two_sessions_cool_apart() -> None:
    """SPEC 18.3: a state file per session id. One session that gave up waiting must not free
    another: the second Codex on a full Mac still waits once. Calls with no session id are all
    one session, keyed ``unknown``, so they are held once per cooldown in all, and they never
    free a session that has an id."""
    folder, env = _case()
    env["AMG_WAIT_S"] = "12"
    clock = _Clock()
    assert _held(_payload(session=SESSION_A), env, clock)
    assert _held(_payload(session=SESSION_B), env, clock), "session A's cooldown freed session B"
    assert not _held(_payload(session=SESSION_A), env, clock)
    assert not _held(_payload(session=SESSION_B), env, clock)
    assert len(_cool_files(env)) == 2, _cool_files(env)
    assert _held(_payload(session=None), env, clock), "a call without an id was freed by another session"
    assert not _held(_payload(session=None), env, clock), "calls without an id are not one session"
    assert not _held(_payload(session=""), env, clock), "an empty id is not the session unknown"
    assert _held(_payload(session="01a24c3d-0000-7000-8000-00000000000c"), env, clock), "unknown freed a session"
    assert amg.codex_session_key({"session_id": 7}) == "unknown"


def test_the_cooldown_setting_is_clamped() -> None:
    """SPEC 18.3: ``AMG_CODEX_COOLDOWN_S``, default 600, clamped 0 to 3600. A typo must not let a
    session off the gate for days, nor turn the cooldown into something that is not a time; 0
    holds a session at every full moment (the gate's plain rules)."""
    for raw, want in (("", 600.0), ("30", 30.0), ("0", 0.0), ("9999", 3600.0), ("lots", 600.0), ("-5", 0.0),
                      ("inf", 600.0), ("nan", 600.0)):
        got = amg.codex_cooldown({"AMG_CODEX_COOLDOWN_S": raw} if raw else {})
        assert got == want, (raw, got)
    folder, env = _case()
    env["AMG_WAIT_S"] = "3"
    env["AMG_CODEX_COOLDOWN_S"] = "0"
    clock = _Clock()
    assert _held(_payload(), env, clock)
    assert _held(_payload(), env, clock), "a cooldown of 0 still let the session off"
    folder, env = _case()
    env["AMG_WAIT_S"] = "3"
    env["AMG_CODEX_COOLDOWN_S"] = "9999"
    clock = _Clock()
    assert _held(_payload(), env, clock)
    clock.advance(3599.0)
    assert not _held(_payload(), env, clock)
    clock.advance(2.0)
    assert _held(_payload(), env, clock), "a cooldown past 3600 s was obeyed as written"


def test_the_cooldown_file_holds_a_time_and_nothing_else() -> None:
    """SPEC 18.3: one file per session, mode 0600, holding a time and nothing else. The state
    folder outlives the session; a command line can hold anything a person typed, and the file
    name must not carry the id where an odd id could point outside the folder."""
    folder, env = _case()
    env["AMG_WAIT_S"] = "3"
    clock = _Clock()
    _full_until_bound(env, clock)
    _run(_payload(), env, clock)
    files = _cool_files(env)
    assert len(files) == 1, files
    path = files[0]
    assert re.fullmatch(r"[0-9a-f]{32}", path.name), path.name
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(path.parent).st_mode) == 0o700
    raw = path.read_text()
    assert re.fullmatch(r"\d+\.\d{3}\n", raw), raw
    assert abs(float(raw) - clock.wall) < 0.01, (raw, clock.wall)
    for canary in (CANARY_COMMAND, "orbit", SESSION_A, "01a24c3d", "Bash", "call_orbit_1", "turn-1"):
        assert canary not in raw and canary not in path.name, canary
    # An id that looks like a path stays a file inside the folder.
    _full_until_bound(env, clock)
    _run(_payload(session="../../escape/x"), env, clock)
    assert len(_cool_files(env)) == 2, _cool_files(env)
    assert not (Path(env["AMG_STATE_DIR"]).parent / "escape").exists()
    assert sorted(p.name for p in (Path(env["AMG_STATE_DIR"]) / "codex").iterdir()) == [p.name for p in
                                                                                          _cool_files(env)]


def test_a_broken_or_future_cooldown_file_frees_nobody() -> None:
    """A cooldown file the gate cannot read as a time is no cooldown, and neither is a time more
    than 5 s ahead of the clock: a clock set back, or a file written by hand, must not free a
    session from the gate for good."""
    folder, env = _case()
    env["AMG_WAIT_S"] = "3"
    clock = _Clock()
    path = Path(amg.codex_state_path(env, SESSION_A))
    path.parent.mkdir(parents=True, exist_ok=True)
    for make in (lambda: "", lambda: "soon", lambda: "nan\n", lambda: "inf\n", lambda: "1" * 100,
                 lambda: f"{clock.wall + 6.0:.3f}\n"):
        text = make()
        path.write_text(text)
        assert _held(_payload(), env, clock), text
        path.unlink()
    path.write_text(f"{clock.wall + 4.0:.3f}\n")
    assert not _held(_payload(), env, clock), "a time within the 5 s of slack was not read as a cooldown"


def test_cooldown_files_older_than_a_day_are_swept() -> None:
    """SPEC 18.3: swept after a day. Without the sweep every Codex session that ever waited
    would leave a file for good; the sweep must touch only the gate's own files."""
    folder, env = _case()
    env["AMG_WAIT_S"] = "3"
    clock = _Clock(wall=1_000_000.0)
    codex_dir = Path(env["AMG_STATE_DIR"]) / "codex"
    codex_dir.mkdir(parents=True)
    old = codex_dir / ("a" * 32)
    young = codex_dir / ("b" * 32)
    foreign = codex_dir / "notes.txt"
    for path in (old, young, foreign):
        path.write_text("1.000\n")
    os.utime(old, (clock.wall - 86401.0, clock.wall - 86401.0))
    os.utime(young, (clock.wall - 86000.0, clock.wall - 86000.0))
    os.utime(foreign, (clock.wall - 900000.0, clock.wall - 900000.0))
    _full_until_bound(env, clock)
    _run(_payload(), env, clock)
    names = sorted(p.name for p in codex_dir.iterdir())
    assert old.name not in names, "a cooldown file a day old was kept"
    assert young.name in names, "a cooldown file under a day old was swept"
    assert foreign.name in names, "the sweep removed a file the gate did not make"
    assert Path(amg.codex_state_path(env, SESSION_A)).name in names, "the sweep removed the file just written"


def test_tools_the_matcher_should_not_send_and_garbage_pass_silently() -> None:
    """Only ``Bash`` and ``spawn_agent`` are held under --codex. A payload the matcher should not
    send (an edit, a read, Claude Code's agent tools, another event) goes on at once and says
    nothing: should the entry's matcher be widened by mistake, the gate stays on the safe side.
    A payload that is not what Codex sends exits 0 with no output, as does an error inside."""
    folder, env = _case()
    clock = _Clock()
    _full_until_bound(env, clock)
    for tool in ("apply_patch", "Read", "Agent", "Task", "Workflow", "bash", "exec_command", "", None):
        assert _run(_payload(tool), env, clock) == (0, ""), tool
    for event in ("PostToolUse", "SubagentStart", "PermissionRequest", None):
        assert _run(_payload(hook_event_name=event), env, clock) == (0, ""), event
    for raw in ("", "not json", "[1, 2]", "null", json.dumps({"tool_input": {}}), "{" * 10):
        assert _run(raw, env, clock) == (0, ""), raw
    big = json.dumps(_payload(tool_input={"command": "x" * (5 * 1024 * 1024)}))
    assert _run(big, env, clock) == (0, ""), "a payload past 4 MB was read"
    assert clock.sleeps == []
    assert _log(env) == [] and _cool_files(env) == []
    # Claude Code's shape (no hook_event_name) is read as a PreToolUse: Codex documents the same keys.
    claude_shape = {"session_id": SESSION_A, "tool_name": "Bash", "tool_input": {"command": "true"}}
    assert _held(claude_shape, env, clock)

    def broken(_seconds: float) -> None:
        raise RuntimeError("boom")

    folder, env = _case()
    clock = _Clock()
    _write(env, "no", at=clock.wall)
    out = io.StringIO()
    status = amg.main(io.StringIO(json.dumps(_payload())), out, env, ["--codex"], sleep=broken,
                      clock=lambda: clock.wall, monotonic=lambda: clock.mono, spread=lambda: 0.0)
    assert (status, out.getvalue()) == (0, "")


def test_the_codex_log_line_holds_no_tool_input() -> None:
    """SPEC 18.3: the same log, one line per wait, mode 0600, codes and numbers only, marked as a
    Codex wait so a person reading it knows which client waited. Never the command, the folder,
    the session id or the tool's name."""
    folder, env = _case()
    clock = _Clock()
    _write(env, "no", at=clock.wall, reasons=["memory_critical"])
    clock.on_sleep = lambda c: _write(env, "yes", at=c.wall)
    _run(_payload(agent_id="sub-1"), env, clock)
    path = Path(env["AMG_STATE_DIR"]) / "log.jsonl"
    raw = path.read_text()
    for canary in (CANARY_COMMAND, "/work/orbit", "orbit-7c", SESSION_A, "01a24c3d", "Bash", "call_orbit_1"):
        assert canary not in raw, (canary, raw)
    lines = _log(env)
    assert len(lines) == 1, lines
    assert set(lines[0]) == {"at", "waited_s", "outcome", "reason", "subagent", "client"}, lines
    assert lines[0]["client"] == "codex" and lines[0]["subagent"] is True, lines
    assert lines[0]["outcome"] == "cleared" and lines[0]["reason"] == "memory_critical", lines
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


def test_the_arguments_select_the_entry_point() -> None:
    """The Claude Code hook installed on this Mac runs the script with no argument: that path must
    stay the Agent, Task and Workflow gate it was (a Bash call never waits there, and its log
    line keeps its five keys). Only ``--codex`` selects Codex; any other argument list is a
    mistyped entry and is silent, never a hold."""
    folder, env = _case()
    clock = _Clock()
    _full_until_bound(env, clock)
    assert _run(_payload("Bash"), env, clock, argv=[]) == (0, ""), "Claude Code's gate held a shell command"
    assert _run(_payload("Agent"), env, clock) == (0, ""), "--codex held Claude Code's Agent tool"
    for argv in (["--codex", "--codex"], ["--claude"], ["-codex"], ["codex"], ["--codex", "x"]):
        for tool in ("Bash", "Agent"):
            assert _run(_payload(tool), env, clock, argv=argv) == (0, ""), (argv, tool)
    assert clock.sleeps == []
    clock.on_sleep = lambda c: _write(env, "yes", at=c.wall)
    status, out = _run(_payload("Agent"), env, clock, argv=[])
    hso = json.loads(out)["hookSpecificOutput"]
    assert hso["additionalContext"].startswith("Agent memory gate: this agent waited 5 s"), hso
    assert set(_log(env)[-1]) == {"at", "waited_s", "outcome", "reason", "subagent"}, _log(env)
    # main() with no argv at all is the Claude path too (the old signature).
    _write(env, "no", at=clock.wall)
    out_io = io.StringIO()
    amg.main(io.StringIO(json.dumps(_payload("Agent"))), out_io, env, **clock.seams())
    assert "Agent memory gate" in out_io.getvalue()


def test_end_to_end_as_codex_runs_it() -> None:
    """As Codex runs it: ``python3 -I`` on the file with ``--codex``, the payload on stdin, the
    answer as JSON on stdout, exit 0. With a fresh ``no`` and a bound of 0.4 s it waits about
    that long, goes on, and cools the session; the same session's next call goes on at once
    with no output; another session still waits; a payload that is not JSON prints nothing."""
    folder, env = _case()
    full_env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), **env, "AMG_WAIT_S": "0.4"}
    _write(env, "no", at=time.time())

    def run(payload: str) -> tuple[subprocess.CompletedProcess[str], float]:
        began = time.monotonic()
        done = subprocess.run([sys.executable, "-I", str(HOOK), "--codex"], input=payload, capture_output=True,
                              text=True, env=full_env, timeout=30)
        return done, time.monotonic() - began

    done, spent = run(json.dumps(_payload()))
    assert done.returncode == 0 and done.stderr == "", done
    assert "still full" in _context(done.stdout), done.stdout
    assert 0.35 < spent < 10.0, spent
    assert len(_cool_files(env)) == 1
    _write(env, "no", at=time.time())
    done, spent = run(json.dumps(_payload()))
    assert (done.returncode, done.stdout, done.stderr) == (0, "", ""), done
    _write(env, "no", at=time.time())
    done, spent = run(json.dumps(_payload(session=SESSION_B)))
    assert done.returncode == 0 and "still full" in _context(done.stdout), done
    done, spent = run("\x00 not json")
    assert (done.returncode, done.stdout, done.stderr) == (0, "", ""), done
    log = (Path(env["AMG_STATE_DIR"]) / "log.jsonl").read_text()
    assert CANARY_COMMAND not in log and log.count('"client":"codex"') == 2, log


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
        print(f"ERROR: {len(orphans)} test(s) never collected: " + ", ".join(orphans))
    return 1 if (failures or orphans) else 0


if __name__ == "__main__":
    raise SystemExit(main())
