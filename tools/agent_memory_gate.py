#!/usr/bin/env python3
"""A Claude Code PreToolUse hook: a new agent waits, for a bounded time, while the Mac is full.

``SPEC-CAPACITY.md`` section 16.2 is the contract. On 5 December 2026 this Mac held 67 GB of
claims against 48 GB of RAM with 15.5 GB in swap, and a swarm that starts ten more agents at
such a moment pushes macOS towards the point where it ends processes. The usage bar already
knows whether the machine has room: after every Capacity pass it writes the answer to
``room.json`` (section 16.1). This hook reads that answer before an ``Agent``, ``Task`` or
``Workflow`` call (a subagent's own calls included, which carry ``agent_id``):

* Missing, unreadable, malformed, of another schema, or older than 60 s: the call goes on,
  silently. A panel that is not running must never slow anyone down.
* The machine half is not ``no``: the call goes on, silently.
* The machine half is ``no``: it waits, reading the file again every 5 s plus up to 2 s of
  random spread (so a swarm's hooks do not all read at the same moment), for at most
  ``AMG_WAIT_S`` seconds (default 90). When the answer stops being ``no`` the call goes on
  with one line of ``additionalContext`` saying how long it waited and why; when the time is
  up it still goes on, saying the Mac is still full and that starting fewer agents helps.

**It never denies a call and never waits past its bound.** A gate that blocked would stall
every swarm on the Mac. Any error (a payload it cannot read, a broken file, an exception)
ends it with exit 0 and no output: the call goes on as if the hook were not there.

Off: the file ``~/.claude/state/agent-memory-gate/OFF``, or ``AMG_OFF=1``. One line per wait
goes to ``~/.claude/state/agent-memory-gate/log.jsonl`` (mode 0600): the time, the seconds
waited, the outcome and the reason code. No prompt, no tool input, no name.

Environment: ``AMG_ROOM`` the answer file (default: ``room.json`` in the install folder, the
parent of this file's folder, or ``CC_USAGE_WIDGET_HOME`` when set); ``AMG_WAIT_S`` the bound
(0 to 100 s: the hook's timeout in settings.json is 120 s, and a hook killed at its timeout
would still let the call go on, but say nothing about why it was slow); ``AMG_STATE_DIR`` the
folder of the off file and the log (tests point it at a temporary folder); ``AMG_OFF``.

Standard library only, and run as ``python3 -I``: it imports nothing from the panel.
"""

from __future__ import annotations

import json
import math
import os
import random
import sys
import time
from typing import Any, Callable, Mapping, TextIO

SCHEMA = "bswap.room/1"
TOOLS = ("Agent", "Task", "Workflow")
MAX_AGE_S = 60.0
FUTURE_SLACK_S = 5.0
REREAD_S = 5.0
SPREAD_S = 2.0
DEFAULT_WAIT_S = 90.0
WAIT_CAP_S = 100.0
READ_MAX_BYTES = 64 * 1024
PAYLOAD_MAX_BYTES = 4 * 1024 * 1024
VERDICTS = ("yes", "tight", "no", "unknown")

REASON_WORDS: Mapping[str, str] = {
    "memory_critical": "memory is critical",
    "swapping": "the Mac is swapping",
    "memory_wall": "compressed memory is near the limit at which macOS ends processes",
    "no_headroom": "no free memory for one more",
}
"""The machine's ``no`` reasons in the usage bar's own words (``room.REASON_WORDS``; a test
keeps the two the same). Any other code is logged as ``other`` and worded generally."""


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def room_path(env: Mapping[str, str]) -> str:
    explicit = env.get("AMG_ROOM", "")
    if explicit:
        return os.path.expanduser(explicit)
    home = env.get("CC_USAGE_WIDGET_HOME", "")
    if home:
        return os.path.join(os.path.expanduser(home), "room.json")
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "room.json")


def state_dir(env: Mapping[str, str]) -> str:
    return os.path.expanduser(env.get("AMG_STATE_DIR", "") or "~/.claude/state/agent-memory-gate")


def wait_bound(env: Mapping[str, str]) -> float:
    """``AMG_WAIT_S`` within 0 to :data:`WAIT_CAP_S`; a value that is not a number is the default."""
    raw = env.get("AMG_WAIT_S", "")
    try:
        value = float(raw) if raw else DEFAULT_WAIT_S
    except ValueError:
        value = DEFAULT_WAIT_S
    if not math.isfinite(value):
        value = DEFAULT_WAIT_S
    return max(0.0, min(WAIT_CAP_S, value))


def is_off(env: Mapping[str, str]) -> bool:
    if env.get("AMG_OFF", "").strip() not in ("", "0"):
        return True
    return os.path.lexists(os.path.join(state_dir(env), "OFF"))


def read_room(path: str, now: float) -> dict[str, Any] | None:
    """The answer, or ``None`` when it is unknown (missing, unreadable, too large, not JSON,
    another schema, no finite ``written_at``, older than 60 s or ahead of this clock)."""
    try:
        with open(path, "rb") as handle:
            raw = handle.read(READ_MAX_BYTES + 1)
    except OSError:
        return None
    if len(raw) > READ_MAX_BYTES:
        return None
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA:
        return None
    written = _finite(doc.get("written_at"))
    if written is None:
        return None
    age = now - written
    if age > MAX_AGE_S or age < -FUTURE_SLACK_S:
        return None
    if doc.get("machine") not in VERDICTS:
        return None
    return doc


def _reason(doc: Mapping[str, Any] | None) -> str:
    """The first machine ``no`` reason of *doc*, or ``other``."""
    reasons = doc.get("reasons") if doc is not None else None
    for code in reasons if isinstance(reasons, list) else ():
        if isinstance(code, str) and code in REASON_WORDS:
            return code
    return "other"


def _words(code: str) -> str:
    return REASON_WORDS.get(code, "the usage bar says there is no room for one more")


def _log(env: Mapping[str, str], at: float, waited: float, outcome: str, reason: str, subagent: bool) -> None:
    """One JSON line, mode 0600. Codes and numbers only: the hook's input is never written."""
    folder = state_dir(env)
    try:
        os.makedirs(folder, mode=0o700, exist_ok=True)
        fd = os.open(os.path.join(folder, "log.jsonl"), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            line = {"at": round(at, 3), "waited_s": round(waited, 1), "outcome": outcome, "reason": reason,
                    "subagent": subagent}
            os.write(fd, (json.dumps(line, separators=(",", ":")) + "\n").encode("utf-8"))
        finally:
            os.close(fd)
    except OSError:
        pass


def gate(
    payload: Any,
    env: Mapping[str, str],
    *,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.time,
    monotonic: Callable[[], float] = time.monotonic,
    spread: Callable[[], float] = lambda: random.uniform(0.0, SPREAD_S),
) -> dict[str, Any] | None:
    """The hook's output for *payload*, or ``None`` for silence. Never a deny."""
    if not isinstance(payload, dict) or payload.get("tool_name") not in TOOLS:
        return None
    if is_off(env):
        return None
    path = room_path(env)
    doc = read_room(path, clock())
    if doc is None or doc.get("machine") != "no":
        return None
    reason = _reason(doc)
    bound = wait_bound(env)
    started = monotonic()
    deadline = started + bound
    outcome = "timeout"
    while True:
        left = deadline - monotonic()
        if left <= 0:
            break
        sleep(min(REREAD_S + max(0.0, min(SPREAD_S, spread())), left))
        doc = read_room(path, clock())
        if doc is None:
            outcome = "unread"
            break
        if doc.get("machine") != "no":
            outcome = "cleared"
            break
        reason = _reason(doc)
    waited = max(0.0, monotonic() - started)
    _log(env, clock(), waited, outcome, reason, bool(payload.get("agent_id")))
    seconds = int(round(waited))
    if outcome == "cleared":
        text = (f"Agent memory gate: this agent waited {seconds} s to start because the Mac was full "
                f"({_words(reason)}); the usage bar now says the machine is {doc.get('machine')}.")
    elif outcome == "unread":
        text = (f"Agent memory gate: this agent waited {seconds} s because the Mac was full "
                f"({_words(reason)}); the usage bar's answer can no longer be read, so it starts now.")
    else:
        text = (f"Agent memory gate: the Mac is still full after {seconds} s ({_words(reason)}). This agent "
                "starts anyway; starting fewer agents at once helps.")
    # No permissionDecision: an "allow" would skip the person's own permission prompt for this
    # Agent or Workflow call (review at the join, 5 Dec 2026). The gate only waits and adds a note;
    # whether the call needs a yes is still the person's settings' decision.
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "additionalContext": text,
        }
    }


def main(
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    env: Mapping[str, str] | None = None,
    **seams: Any,
) -> int:
    """Read the payload, decide, print. Exit 0 on every path, errors included."""
    try:
        raw = (stdin or sys.stdin).read(PAYLOAD_MAX_BYTES + 1)
        if len(raw) > PAYLOAD_MAX_BYTES:
            return 0
        payload = json.loads(raw)
        out = gate(payload, os.environ if env is None else env, **seams)
        if out is not None:
            (stdout or sys.stdout).write(json.dumps(out) + "\n")
    except Exception:
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
