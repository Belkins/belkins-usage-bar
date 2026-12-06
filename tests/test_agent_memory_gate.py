"""The agent gate: ``tools/agent_memory_gate.py``, a PreToolUse hook (``SPEC-CAPACITY.md`` 16.2).

What each test defends:

===  ====================================================================  ==============================================================
 1   no answer, an old one or a broken one: the call goes on, silently    :func:`test_no_fresh_answer_lets_the_call_go_on_silently`
 2   yes and tight: the call goes on, silently                             :func:`test_room_or_tight_room_lets_the_call_go_on_silently`
 3   no then yes within the bound: it waits, then says how long and why    :func:`test_a_full_mac_that_frees_holds_the_agent_until_it_does`
 4   no for the whole bound: it goes on anyway and says the Mac is full    :func:`test_a_mac_full_for_the_whole_bound_still_lets_the_call_go_on`
 5   the total wait never passes AMG_WAIT_S plus one re-read               :func:`test_the_wait_never_passes_its_bound`
 6   an answer that becomes unreadable mid-wait ends the wait              :func:`test_an_answer_that_vanishes_mid_wait_ends_the_wait`
6b   no read starts past the bound; a read under way at the bound stands   :func:`test_no_read_starts_after_the_bound`
 7   the off file and the off variable switch it off                       :func:`test_the_off_switches_turn_it_off`
 8   only Agent, Task and Workflow are gated; garbage passes silently      :func:`test_other_tools_and_garbage_pass_silently`
 9   the log line holds codes and numbers, never the tool's input          :func:`test_the_log_line_holds_no_tool_input`
10   the reason words are the usage bar's own                              :func:`test_the_reason_words_are_the_usage_bars_own`
11   the gate and bswap room agree on what a fresh answer is               :func:`test_the_gate_and_bswap_room_agree_on_what_a_fresh_answer_is`
12   end to end as Claude Code runs it: a subprocess, stdin, JSON stdout    :func:`test_end_to_end_as_claude_code_runs_it`
===  ====================================================================  ==============================================================

Every file is in a temporary folder (``AMG_ROOM``, ``AMG_STATE_DIR``): no test reads or
writes ``~/.claude``. Waits run on a fake clock, except the end-to-end test, whose bound is
a fraction of a second. Synthetic names only (``orbit-7c``, ``/work/orbit``).

Run with pytest if it is available, or directly::

    PY=~/.local/share/uv/tools/claude-swap/bin/python
    CC_USAGE_WIDGET_NO_REVEAL=1 $PY tests/test_agent_memory_gate.py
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
os.environ.setdefault("CC_USAGE_WIDGET_HOME", tempfile.mkdtemp(prefix="amg-test-"))

HOOK = ROOT / "tools" / "agent_memory_gate.py"
_spec = importlib.util.spec_from_file_location("agent_memory_gate", HOOK)
assert _spec is not None and _spec.loader is not None
amg = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(amg)

CANARY_PROMPT = "AMG_CANARY_PROMPT_orbit_secret"
CANARY_NAME = "AMG_CANARY_NAME"


def _case() -> tuple[Path, dict[str, str]]:
    folder = Path(tempfile.mkdtemp(prefix="amg-case-"))
    env = {"AMG_ROOM": str(folder / "room.json"), "AMG_STATE_DIR": str(folder / "state"), "AMG_WAIT_S": "90"}
    return folder, env


def _write(env: dict[str, str], machine: str, *, at: float, reasons: list[str] | None = None) -> None:
    doc = {"schema": "bswap.room/1", "written_at": at, "read_at": at - 1, "verdict": machine, "machine": machine,
           "quota": "yes", "reasons": ["swapping"] if reasons is None and machine == "no" else (reasons or []),
           "headroom": 0, "wall_pct": 81, "sessions": 9, "helpers": 2, "queue": None}
    Path(env["AMG_ROOM"]).write_text(json.dumps(doc))


def _payload(tool: str = "Agent", **over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "session_id": "0a0b0c0d-1111-2222-3333-444455556666",
        "transcript_path": "/work/orbit/transcript.jsonl",
        "cwd": "/work/orbit",
        "hook_event_name": "PreToolUse",
        "tool_name": tool,
        "tool_input": {"description": "read orbit-7c", "prompt": CANARY_PROMPT, "name": CANARY_NAME},
    }
    base.update(over)
    return base


class _Clock:
    """Wall and monotonic time that move only when the gate sleeps."""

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

    def seams(self, spread: float = 0.0) -> dict[str, Any]:
        return {"sleep": self.sleep, "clock": lambda: self.wall, "monotonic": lambda: self.mono,
                "spread": lambda: spread}


def _run(payload: Any, env: dict[str, str], clock: _Clock, spread: float = 0.0) -> tuple[int, str]:
    out = io.StringIO()
    raw = payload if isinstance(payload, str) else json.dumps(payload)
    status = amg.main(io.StringIO(raw), out, env, **clock.seams(spread))
    return status, out.getvalue()


def _context(out: str) -> str:
    doc = json.loads(out)
    hso = doc["hookSpecificOutput"]
    assert hso["hookEventName"] == "PreToolUse"
    assert "permissionDecision" not in hso, "the gate never decides: no deny, no ask, and no allow that skips a prompt"
    return str(hso["additionalContext"])


def _log(env: dict[str, str]) -> list[dict[str, Any]]:
    path = Path(env["AMG_STATE_DIR"]) / "log.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines()]


# ---------------------------------------------------------------------------


def test_no_fresh_answer_lets_the_call_go_on_silently() -> None:
    """SPEC 16.2: missing, unreadable, malformed or older than 60 s, the call goes on silently. A
    panel that is not running, or one that stopped answering, must never slow an agent down, and
    an old ``no`` is not about now any more than an old ``yes``."""
    folder, env = _case()
    clock = _Clock()
    assert _run(_payload(), env, clock) == (0, ""), "missing file"
    _write(env, "no", at=clock.wall - 61)
    assert _run(_payload(), env, clock) == (0, ""), "a no 61 s old held the agent"
    _write(env, "no", at=clock.wall + 30)
    assert _run(_payload(), env, clock) == (0, ""), "a no from the future held the agent"
    for text in ("{", "[]", json.dumps({"schema": "bswap.room/2", "written_at": clock.wall, "machine": "no"}),
                 json.dumps({"schema": "bswap.room/1", "machine": "no"}),
                 json.dumps({"schema": "bswap.room/1", "written_at": clock.wall, "machine": "full"})):
        Path(env["AMG_ROOM"]).write_text(text)
        assert _run(_payload(), env, clock) == (0, ""), text
    Path(env["AMG_ROOM"]).unlink()
    Path(env["AMG_ROOM"]).mkdir()
    assert _run(_payload(), env, clock) == (0, ""), "an unreadable answer (a folder) held the agent"
    assert clock.sleeps == [], clock.sleeps
    assert _log(env) == []


def test_room_or_tight_room_lets_the_call_go_on_silently() -> None:
    """SPEC 16.2: the machine half not ``no`` goes on silently. Tight is a warning for a person
    choosing; holding every agent at tight would slow every swarm on a busy Mac for nothing.
    The accounts half is not the gate's question: a full account with a roomy machine goes on."""
    folder, env = _case()
    clock = _Clock()
    for machine in ("yes", "tight", "unknown"):
        _write(env, machine, at=clock.wall)
        assert _run(_payload(), env, clock) == (0, ""), machine
    doc = json.loads(Path(env["AMG_ROOM"]).read_text())
    doc.update(machine="yes", verdict="no", quota="no", reasons=["quota_full"])
    Path(env["AMG_ROOM"]).write_text(json.dumps(doc))
    assert _run(_payload(), env, clock) == (0, ""), "a full account held an agent on a Mac with room"
    assert clock.sleeps == []


def test_a_full_mac_that_frees_holds_the_agent_until_it_does() -> None:
    """SPEC 16.2: the machine half ``no`` waits, re-reading every 5 s with up to 2 s of spread, and
    when the answer stops being ``no`` the call goes on with one line saying how long and why.
    Starting the agent at once would add its memory to a Mac that is already swapping."""
    folder, env = _case()
    clock = _Clock()
    _write(env, "no", at=clock.wall)
    clock.on_sleep = lambda c: _write(env, "tight" if len(c.sleeps) >= 3 else "no", at=c.wall)
    status, out = _run(_payload(), env, clock, spread=1.5)
    assert status == 0
    assert clock.sleeps == [6.5, 6.5, 6.5], clock.sleeps
    text = _context(out)
    assert "waited 20 s" in text and "the Mac is swapping" in text and "tight" in text, text
    assert "\n" not in text, "additionalContext is one line"
    # The spread is capped at 2 s whatever the random source says.
    folder, env = _case()
    clock = _Clock()
    _write(env, "no", at=clock.wall)
    clock.on_sleep = lambda c: _write(env, "yes", at=c.wall)
    _run(_payload(), env, clock, spread=50.0)
    assert clock.sleeps == [7.0], clock.sleeps


def test_a_mac_full_for_the_whole_bound_still_lets_the_call_go_on() -> None:
    """SPEC 16.2: when the time is up the call still goes on, saying the Mac is still full, the
    reason in the answer's own words, and that starting fewer agents helps. It never denies: a
    gate that blocked would stall every swarm on the Mac."""
    folder, env = _case()
    clock = _Clock()
    env["AMG_WAIT_S"] = "12"
    _write(env, "no", at=clock.wall, reasons=["memory_wall"])
    clock.on_sleep = lambda c: _write(env, "no", at=c.wall, reasons=["memory_wall"])
    status, out = _run(_payload(), env, clock)
    assert status == 0
    text = _context(out)
    assert "still full after 12 s" in text, text
    assert "compressed memory is near the limit" in text, text
    assert "fewer agents" in text, text
    assert _log(env)[-1]["outcome"] == "timeout"


def test_the_wait_never_passes_its_bound() -> None:
    """SPEC 16.2: never waits past its bound. Claude Code kills a hook at its timeout (120 s), and
    a person waits on every held agent: the sleeps add up to at most AMG_WAIT_S, the last one cut
    short, and a value past 100 s, or one that is not a number, is not obeyed as written."""
    for raw, bound in (("90", 90.0), ("7", 7.0), ("0", 0.0), ("500", 100.0), ("lots", 90.0), ("-3", 0.0),
                       ("inf", 90.0)):
        folder, env = _case()
        env["AMG_WAIT_S"] = raw
        clock = _Clock()
        _write(env, "no", at=clock.wall)
        clock.on_sleep = lambda c, env=env: _write(env, "no", at=c.wall)
        status, out = _run(_payload(), env, clock, spread=2.0)
        assert status == 0
        assert abs(sum(clock.sleeps) - bound) < 1e-9, (raw, clock.sleeps)
        assert all(s <= 7.0 for s in clock.sleeps), clock.sleeps
        assert _context(out)
    default = amg.wait_bound({})
    assert default == 90.0, default


def test_an_answer_that_vanishes_mid_wait_ends_the_wait() -> None:
    """A panel that quits while an agent waits leaves no answer: the gate cannot learn the Mac
    freed, so waiting on would be waiting on nothing. It goes on and says why."""
    folder, env = _case()
    clock = _Clock()
    _write(env, "no", at=clock.wall)
    clock.on_sleep = lambda c: Path(env["AMG_ROOM"]).unlink()
    status, out = _run(_payload(), env, clock)
    assert status == 0 and clock.sleeps == [5.0], clock.sleeps
    assert "can no longer be read" in _context(out)
    assert _log(env)[-1]["outcome"] == "unread"


class _SlowReads:
    """Make every read of the answer file take *seconds* on the fake clock, and record when each
    one started (seconds since *clock* was made, on its monotonic time). ``then`` runs after the
    time has passed and before the real read, so a test can change the file while a read is
    under way. A stand-in for a panel whose disk or file system is slow."""

    def __init__(self, clock: _Clock, seconds: float, then: Any = None) -> None:
        self.clock = clock
        self.seconds = seconds
        self.then = then
        self.starts: list[float] = []
        self._real = amg.read_room

    def __enter__(self) -> "_SlowReads":
        def slow(path: str, now: float) -> Any:
            self.starts.append(self.clock.mono - 100.0)
            self.clock.wall += self.seconds
            self.clock.mono += self.seconds
            if self.then is not None:
                self.then(self.clock)
            return self._real(path, self.clock.wall)

        amg.read_room = slow
        return self

    def __exit__(self, *exc: Any) -> None:
        amg.read_room = self._real


def test_no_read_starts_after_the_bound() -> None:
    """Wave 6 review (G1): the wait loop read the answer once more after its bound, so a slow read
    held an agent past AMG_WAIT_S by the whole read (8 s held for a bound of 5 with reads of 3 s).
    Claude Code kills a hook at its timeout (120 s) and a person waits on every held agent, so
    the bound must be a bound: no read starts once it has passed, and the hold passes it by at
    most the one read already under way when it struck, whose answer stands.

    The one change this makes to what the gate says: a Mac that frees in the last re-read period
    before the bound is no longer read after it, so the call goes on saying the Mac is still
    full (outcome ``timeout``), where before it said it waited and the Mac had room."""
    folder, env = _case()
    env["AMG_WAIT_S"] = "12"
    clock = _Clock()
    _write(env, "no", at=clock.wall)
    clock.on_sleep = lambda c: _write(env, "no", at=c.wall)
    with _SlowReads(clock, 3.0) as reads:
        status, out = _run(_payload(), env, clock)
    assert status == 0 and "still full after 12 s" in _context(out), out
    assert reads.starts == [0.0, 8.0], reads.starts
    assert clock.mono - 100.0 == 15.0, "end to end: the first read (3 s) and the 12 s bound, no more"
    assert _log(env)[-1]["waited_s"] == 12.0, _log(env)
    # The Mac frees at the very moment the bound strikes: nothing reads it, the time is up.
    folder, env = _case()
    env["AMG_WAIT_S"] = "5"
    clock = _Clock()
    _write(env, "no", at=clock.wall)
    clock.on_sleep = lambda c: _write(env, "yes", at=c.wall)
    status, out = _run(_payload(), env, clock)
    assert status == 0 and clock.sleeps == [5.0], clock.sleeps
    assert "still full after 5 s" in _context(out), out
    assert _log(env)[-1]["outcome"] == "timeout"
    # A read under way when the bound strikes finishes, and its answer stands.
    folder, env = _case()
    env["AMG_WAIT_S"] = "7"
    clock = _Clock()
    _write(env, "no", at=clock.wall)
    with _SlowReads(clock, 3.0, then=lambda c: _write(env, "yes", at=c.wall) if c.mono - 100.0 > 3.0 else None):
        status, out = _run(_payload(), env, clock)
    text = _context(out)
    assert status == 0 and "waited 8 s" in text and "now says the machine is yes" in text, text
    assert _log(env)[-1]["outcome"] == "cleared" and _log(env)[-1]["waited_s"] == 8.0, _log(env)


def test_the_off_switches_turn_it_off() -> None:
    """SPEC 16.2: the file ``OFF`` in the gate's state folder, or ``AMG_OFF=1``. A person whose
    swarm must run now needs a switch that works at once, with no settings edit."""
    folder, env = _case()
    clock = _Clock()
    _write(env, "no", at=clock.wall)
    assert _run(_payload(), {**env, "AMG_OFF": "1"}, clock) == (0, "")
    assert _run(_payload(), {**env, "AMG_OFF": "0"}, _Clock(clock.wall))[1] != "", "AMG_OFF=0 switched it off"
    clock = _Clock(clock.wall)
    state = Path(env["AMG_STATE_DIR"])
    state.mkdir(parents=True, exist_ok=True)
    (state / "OFF").write_text("")
    assert _run(_payload(), env, clock) == (0, "")
    assert clock.sleeps == []


def test_other_tools_and_garbage_pass_silently() -> None:
    """Only ``Agent``, ``Task`` and ``Workflow`` start agents; a Bash call or a Read must never
    wait on memory. A payload that is not what Claude Code sends (not JSON, a list, no tool name,
    a huge blob) exits 0 with no output: an error in the gate must never fail a call."""
    folder, env = _case()
    clock = _Clock()
    _write(env, "no", at=clock.wall)
    clock.on_sleep = lambda c: _write(env, "no", at=c.wall)
    for tool in ("Bash", "Read", "agent", "", None):
        assert _run(_payload(tool), env, clock) == (0, ""), tool
    for raw in ("", "not json", "[1, 2]", "null", json.dumps({"tool_input": {}}), "{" * 10):
        assert _run(raw, env, clock) == (0, ""), raw
    big = json.dumps(_payload(tool_input={"prompt": "x" * (5 * 1024 * 1024)}))
    assert _run(big, env, clock) == (0, ""), "a payload past 4 MB was read"
    assert clock.sleeps == []
    for tool in ("Agent", "Task", "Workflow"):
        clock = _Clock(clock.wall)
        _write(env, "no", at=clock.wall)
        clock.on_sleep = lambda c: _write(env, "yes", at=c.wall)
        status, out = _run(_payload(tool), env, clock)
        assert status == 0 and _context(out), tool
    # A subagent's own spawn (agent_id) is gated too: a swarm grows from inside as well.
    clock = _Clock(clock.wall)
    _write(env, "no", at=clock.wall)
    clock.on_sleep = lambda c: _write(env, "yes", at=c.wall)
    assert _context(_run(_payload(agent_id="sub-1"), env, clock)[1])
    assert _log(env)[-1]["subagent"] is True
    # An exception inside the gate is silence, not a failure.
    clock = _Clock(clock.wall)
    _write(env, "no", at=clock.wall)

    def broken(_seconds: float) -> None:
        raise RuntimeError("boom")

    out = io.StringIO()
    status = amg.main(io.StringIO(json.dumps(_payload())), out, env, sleep=broken, clock=lambda: clock.wall,
                      monotonic=lambda: clock.mono, spread=lambda: 0.0)
    assert (status, out.getvalue()) == (0, "")


def test_the_log_line_holds_no_tool_input() -> None:
    """SPEC 16.2: one line per wait, mode 0600: the time, the seconds, the outcome and the reason
    code. No prompt, no tool input, no name, no folder: the log outlives the session and a
    prompt can hold anything a person typed."""
    folder, env = _case()
    clock = _Clock()
    _write(env, "no", at=clock.wall, reasons=["no_headroom", CANARY_NAME])
    clock.on_sleep = lambda c: _write(env, "yes", at=c.wall)
    _run(_payload(), env, clock)
    path = Path(env["AMG_STATE_DIR"]) / "log.jsonl"
    raw = path.read_text()
    for canary in (CANARY_PROMPT, CANARY_NAME, "/work/orbit", "orbit-7c", "0a0b0c0d"):
        assert canary not in raw, (canary, raw)
    lines = _log(env)
    assert len(lines) == 1 and set(lines[0]) == {"at", "waited_s", "outcome", "reason", "subagent"}, lines
    assert lines[0]["outcome"] == "cleared" and lines[0]["reason"] == "no_headroom" and lines[0]["waited_s"] == 5.0
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    # A reason code the gate does not know is logged as "other", never copied.
    clock = _Clock(clock.wall)
    _write(env, "no", at=clock.wall, reasons=[CANARY_NAME])
    _run(_payload(), env, clock)
    assert _log(env)[-1]["reason"] == "other"
    assert CANARY_NAME not in path.read_text()


def test_the_reason_words_are_the_usage_bars_own() -> None:
    """SPEC 16.2: "the reason in the answer's own words". The gate cannot import the panel (it
    runs as ``python3 -I`` from the install), so it keeps its own copy of the machine's ``no``
    words; this keeps the two copies the same, and covers every ``no`` reason the panel writes."""
    from cc_usage_widget import control, room

    machine_no = ("memory_critical", "swapping", "memory_wall", "no_headroom")
    assert set(amg.REASON_WORDS) == set(machine_no), sorted(amg.REASON_WORDS)
    for code in machine_no:
        assert code in control.REASONS, code
        assert amg.REASON_WORDS[code] == room.REASON_WORDS[code], code
    assert amg.TOOLS == ("Agent", "Task", "Workflow")
    assert amg.SCHEMA == room.ROOM_SCHEMA == "bswap.room/1"


def test_the_gate_and_bswap_room_agree_on_what_a_fresh_answer_is() -> None:
    """The gate keeps its own copy of room.json's reading rules (it cannot import the panel).
    Were the copies to drift, an agent's hook and ``bswap room`` would disagree about the same
    file: one waiting on a ``no`` the other already calls unknown, or one reading as fresh an
    answer the other calls stale. SPEC 16.1 and 16.2 set the numbers: 60 s old at most, 5 s
    of clock slack ahead, the four verdicts, a file of at most 64 KiB. Each pair is pinned to
    the literal as well, so a change to both copies at once is a change to the SPEC, made
    here on purpose. The boundaries are then read by both readers on the same files."""
    from cc_usage_widget import control, room

    assert amg.MAX_AGE_S == room.MAX_AGE_SECONDS == 60.0, (amg.MAX_AGE_S, room.MAX_AGE_SECONDS)
    assert amg.FUTURE_SLACK_S == room.FUTURE_SLACK_SECONDS == 5.0, (amg.FUTURE_SLACK_S, room.FUTURE_SLACK_SECONDS)
    assert amg.VERDICTS == control.VERDICTS == ("yes", "tight", "no", "unknown"), (amg.VERDICTS, control.VERDICTS)
    assert amg.READ_MAX_BYTES == room.READ_MAX_BYTES == 64 * 1024, (amg.READ_MAX_BYTES, room.READ_MAX_BYTES)
    now = 10_000.0
    folder = Path(tempfile.mkdtemp(prefix="amg-parity-"))
    cases = [(f"age {age}", {"written_at": now - age, "machine": "no"}) for age in (0.0, 59.9, 60.0, 60.1, -4.9,
                                                                                    -5.0, -5.1)]
    cases += [(f"machine {m}", {"written_at": now, "machine": m}) for m in ("yes", "tight", "no", "unknown",
                                                                           "maybe", None)]
    for label, over in cases:
        path = folder / "room.json"
        path.write_text(json.dumps({"schema": "bswap.room/1", "read_at": now, "verdict": "no", **over}))
        gate_fresh = amg.read_room(str(path), now) is not None
        room_fresh = room.read_room(str(path), now=now) is not None
        assert gate_fresh == room_fresh, (label, gate_fresh, room_fresh)


def test_end_to_end_as_claude_code_runs_it() -> None:
    """As Claude Code runs it: ``python3 -I`` on the file, the payload on stdin, the decision as
    JSON on stdout, exit 0. With a fresh ``no`` and a bound of 0.4 s it waits about that long and
    goes on; with no answer it prints nothing at all; with a payload that is not JSON, nothing."""
    folder, env = _case()
    full_env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), **env, "AMG_WAIT_S": "0.4"}
    _write(env, "no", at=time.time())
    payload = json.dumps(_payload())
    began = time.monotonic()
    done = subprocess.run([sys.executable, "-I", str(HOOK)], input=payload, capture_output=True, text=True,
                          env=full_env, timeout=30)
    spent = time.monotonic() - began
    assert done.returncode == 0, done.stderr
    assert done.stderr == "", done.stderr
    text = _context(done.stdout)
    assert "still full" in text, text
    assert spent < 10.0, spent
    assert CANARY_PROMPT not in (Path(env["AMG_STATE_DIR"]) / "log.jsonl").read_text()
    Path(env["AMG_ROOM"]).unlink()
    done = subprocess.run([sys.executable, "-I", str(HOOK)], input=payload, capture_output=True, text=True,
                          env=full_env, timeout=30)
    assert (done.returncode, done.stdout, done.stderr) == (0, "", ""), done
    done = subprocess.run([sys.executable, "-I", str(HOOK)], input="\x00 not json", capture_output=True, text=True,
                          env=full_env, timeout=30)
    assert (done.returncode, done.stdout, done.stderr) == (0, "", ""), done
    # The default answer file is the install folder's room.json (the parent of tools/).
    assert amg.room_path({}) == str(ROOT / "room.json")
    assert amg.room_path({"CC_USAGE_WIDGET_HOME": "/work/home"}) == "/work/home/room.json"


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
