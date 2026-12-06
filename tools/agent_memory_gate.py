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

Codex (``--codex``, section 18.3)
---------------------------------
Codex 0.173 runs PreToolUse hooks of the same shape (its ``hooks`` feature is stable): the
payload on stdin carries ``hook_event_name``, ``session_id``, ``tool_name`` and ``tool_input``
(and ``agent_id`` in a subagent), and its output schema takes ``hookSpecificOutput`` with
``additionalContext``, while it refuses ``permissionDecision: allow``, ``decision: approve``,
``continue: false`` and ``suppressOutput`` on PreToolUse. With ``--codex`` the gate applies the
rules above to ``Bash`` and ``spawn_agent`` calls, with one more: Codex has no agent-only tool
the gate could be sure of, so it holds shell commands, and a hold on every command would stall
a session. After a wait that ran to its bound (whatever the read under way at the bound then
said), the same session (its ``session_id``; a payload
without one counts as the session ``unknown``) goes on at once for ``AMG_CODEX_COOLDOWN_S``
seconds (default 600, 0 to 3600). The cooldown lives in ``<state>/codex/<hash of the id>``,
mode 0600, holding the time and nothing else; files older than a day are swept whenever one
is written. Its log lines add ``"client": "codex"``.

Install (by hand or by the integrator, after a backup of the file): add to
``~/.codex/hooks.json`` under ``hooks.PreToolUse``::

    {"matcher": "Bash|spawn_agent",
     "hooks": [{"type": "command",
                "command": "test -f ~/.claude/cc-usage-widget/tools/agent_memory_gate.py || exit 0; python3 -I ~/.claude/cc-usage-widget/tools/agent_memory_gate.py --codex",
                "timeout": 120,
                "statusMessage": "Waiting for memory (usage bar)..."}]}

Codex runs a hook entry only with a trust record of its own: on Codex 0.173 that is
``[hooks.state]`` in ``~/.codex/config.toml``, one ``trusted_hash`` per entry. A new entry has
none, and ``codex exec`` passes it over without a word (seen on 6 December 2026: three real turns
with the entry added did not start this script), so the hooks have to be reviewed in Codex after
the entry is added. Off: the same ``OFF`` file or ``AMG_OFF=1`` (both entry points stop at once);
remove the entry to uninstall it.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import random
import sys
import time
from typing import Any, Callable, Mapping, Sequence, TextIO

SCHEMA = "bswap.room/1"
TOOLS = ("Agent", "Task", "Workflow")
CODEX_TOOLS = ("Bash", "spawn_agent")
"""What ``--codex`` holds. ``Bash`` is the name Codex gives its shell tool in hook payloads (the
matcher of the PreToolUse entry already in use in ``~/.codex/hooks.json``); ``spawn_agent`` is
Codex's own tool that starts an agent (a string of the 0.173 binary). Whether 0.173 sends a
PreToolUse for ``spawn_agent``, and under that name, was not seen in a real turn: if it does
not, nothing is held for it, which is the safe side."""
CODEX_DEFAULT_COOLDOWN_S = 600.0
CODEX_COOLDOWN_CAP_S = 3600.0
CODEX_SWEEP_AFTER_S = 86400.0
CODEX_STATE_MAX_BYTES = 64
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


def _log(env: Mapping[str, str], at: float, waited: float, outcome: str, reason: str, subagent: bool,
         client: str | None = None) -> None:
    """One JSON line, mode 0600. Codes and numbers only: the hook's input is never written.

    A Codex wait adds ``"client": "codex"``; a Claude Code line keeps its five keys exactly."""
    folder = state_dir(env)
    try:
        os.makedirs(folder, mode=0o700, exist_ok=True)
        fd = os.open(os.path.join(folder, "log.jsonl"), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            line: dict[str, Any] = {"at": round(at, 3), "waited_s": round(waited, 1), "outcome": outcome,
                                    "reason": reason, "subagent": subagent}
            if client is not None:
                line["client"] = client
            os.write(fd, (json.dumps(line, separators=(",", ":")) + "\n").encode("utf-8"))
        finally:
            os.close(fd)
    except OSError:
        pass


def _wait_while_full(
    path: str,
    doc: Mapping[str, Any],
    bound: float,
    sleep: Callable[[float], None],
    clock: Callable[[], float],
    monotonic: Callable[[], float],
    spread: Callable[[], float],
) -> tuple[str, str, Mapping[str, Any] | None, float, bool]:
    """Wait while the machine half of *doc* is ``no``, for at most *bound* seconds.

    Both entry points wait through this one loop, so the bound, the re-read period and the
    spread cannot drift apart between Claude Code and Codex. Returns the outcome (``cleared``,
    ``unread`` or ``timeout``), the last ``no`` reason code, the last answer read, the seconds
    waited, and whether the wait reached its bound.

    The deadline is checked before every read, and no read starts once it has passed: the last
    sleep ends on the bound, and a read after it could take any time (a slow disk) and only
    hold the call longer. So the time held passes the bound by at most the one read already
    under way when it struck, whose answer stands (wave 6 review, 5 Dec 2026: reads of 3 s and
    a bound of 5 held a call 8 s). "Reached its bound" is read on the same clock as the
    deadline, so a read under way that ends past it counts, whatever that read said."""
    reason = _reason(doc)
    current: Mapping[str, Any] | None = doc
    started = monotonic()
    deadline = started + bound
    outcome = "timeout"
    while True:
        left = deadline - monotonic()
        if left <= 0:
            break
        sleep(min(REREAD_S + max(0.0, min(SPREAD_S, spread())), left))
        if deadline - monotonic() <= 0:
            break
        current = read_room(path, clock())
        if current is None:
            outcome = "unread"
            break
        if current.get("machine") != "no":
            outcome = "cleared"
            break
        reason = _reason(current)
    ended = monotonic()
    return outcome, reason, current, max(0.0, ended - started), ended >= deadline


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
    outcome, reason, doc, waited, _ = _wait_while_full(path, doc, wait_bound(env), sleep, clock, monotonic, spread)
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


# --- Codex (SPEC-CAPACITY.md 18.3) -------------------------------------------------------------


def codex_cooldown(env: Mapping[str, str]) -> float:
    """``AMG_CODEX_COOLDOWN_S`` within 0 to :data:`CODEX_COOLDOWN_CAP_S`; a value that is not a
    number is the default (600 s)."""
    raw = env.get("AMG_CODEX_COOLDOWN_S", "")
    try:
        value = float(raw) if raw else CODEX_DEFAULT_COOLDOWN_S
    except ValueError:
        value = CODEX_DEFAULT_COOLDOWN_S
    if not math.isfinite(value):
        value = CODEX_DEFAULT_COOLDOWN_S
    return max(0.0, min(CODEX_COOLDOWN_CAP_S, value))


def codex_session_key(payload: Mapping[str, Any]) -> str:
    """The session a payload belongs to: its ``session_id``, or ``unknown`` when it has none.

    Every call without an id shares the one key, so a Codex that stops sending ids is held at
    most once per cooldown in all, never once per call."""
    session = payload.get("session_id")
    return session if isinstance(session, str) and session else "unknown"


def codex_state_path(env: Mapping[str, str], key: str) -> str:
    """The cooldown file of session *key*: ``<state>/codex/<32 hex>``.

    The name is a hash of the id, so an id with a slash or ``..`` cannot reach outside the
    folder, and the folder lists no session id in the clear."""
    name = hashlib.sha256(key.encode("utf-8", "surrogatepass")).hexdigest()[:32]
    return os.path.join(state_dir(env), "codex", name)


def _codex_cooling(env: Mapping[str, str], key: str, now: float, cooldown: float) -> bool:
    """True while session *key* gave up a full wait less than *cooldown* seconds ago.

    A file that cannot be read, holds no finite time, or holds a time more than
    :data:`FUTURE_SLACK_S` ahead of this clock is no cooldown: a clock set back must not free a
    session from the gate for good."""
    if cooldown <= 0:
        return False
    try:
        with open(codex_state_path(env, key), "rb") as handle:
            raw = handle.read(CODEX_STATE_MAX_BYTES + 1)
    except OSError:
        return False
    if len(raw) > CODEX_STATE_MAX_BYTES:
        return False
    try:
        at = float(raw.decode("ascii").strip())
    except (UnicodeDecodeError, ValueError):
        return False
    if not math.isfinite(at) or at > now + FUTURE_SLACK_S:
        return False
    return now - at < cooldown


def _codex_sweep(folder: str, now: float) -> None:
    """Remove the cooldown files last written more than a day ago. Only names this gate makes
    (32 lower-case hex characters) are touched; a link is removed as a link."""
    try:
        names = os.listdir(folder)
    except OSError:
        return
    for name in names:
        if len(name) != 32 or any(ch not in "0123456789abcdef" for ch in name):
            continue
        path = os.path.join(folder, name)
        try:
            if now - os.lstat(path).st_mtime > CODEX_SWEEP_AFTER_S:
                os.unlink(path)
        except OSError:
            continue


def _codex_cool(env: Mapping[str, str], key: str, now: float) -> None:
    """Write the session's cooldown file: the time and nothing else, mode 0600, then sweep."""
    path = codex_state_path(env, key)
    folder = os.path.dirname(path)
    try:
        os.makedirs(folder, mode=0o700, exist_ok=True)
        temp = f"{path}.{os.getpid()}.tmp"
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.fchmod(fd, 0o600)
            os.write(fd, f"{now:.3f}\n".encode("ascii"))
        finally:
            os.close(fd)
        # The sweep reads the mtime: stamp it with the same clock that wrote the time inside.
        os.utime(temp, (now, now))
        os.replace(temp, path)
    except OSError:
        return
    _codex_sweep(folder, now)


def _for_minutes(seconds: float) -> str:
    whole = int(round(seconds))
    if whole >= 60 and whole % 60 == 0:
        minutes = whole // 60
        return f"{minutes} minute" if minutes == 1 else f"{minutes} minutes"
    return f"{whole} s"


def gate_codex(
    payload: Any,
    env: Mapping[str, str],
    *,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.time,
    monotonic: Callable[[], float] = time.monotonic,
    spread: Callable[[], float] = lambda: random.uniform(0.0, SPREAD_S),
) -> dict[str, Any] | None:
    """The Codex hook's output for *payload*, or ``None`` for silence. Never a deny.

    The rules of :func:`gate`, for the tools in :data:`CODEX_TOOLS`, plus the cooldown: after a
    wait that ran to its bound, the same session goes on at once for ``AMG_CODEX_COOLDOWN_S``."""
    if not isinstance(payload, dict) or payload.get("tool_name") not in CODEX_TOOLS:
        return None
    if payload.get("hook_event_name", "PreToolUse") != "PreToolUse":
        return None
    if is_off(env):
        return None
    key = codex_session_key(payload)
    cooldown = codex_cooldown(env)
    if _codex_cooling(env, key, clock(), cooldown):
        return None
    path = room_path(env)
    doc = read_room(path, clock())
    if doc is None or doc.get("machine") != "no":
        return None
    outcome, reason, doc, waited, reached = _wait_while_full(path, doc, wait_bound(env), sleep, clock, monotonic,
                                                             spread)
    _log(env, clock(), waited, outcome, reason, bool(payload.get("agent_id")), client="codex")
    seconds = int(round(waited))
    # The cooldown follows the time held, not the last answer: a read under way when the bound
    # struck may still say yes or be unreadable, and the session was held its full bound all
    # the same (wave 6 review, 5 Dec 2026: such a session could be held again at once).
    held_again = ""
    if reached:
        _codex_cool(env, key, clock())
        held_again = (f" This session is not held again for {_for_minutes(cooldown)}." if cooldown > 0 else "")
    if outcome == "cleared":
        text = (f"Memory gate: this Codex call waited {seconds} s because the Mac was full "
                f"({_words(reason)}); the usage bar now says the machine is {(doc or {}).get('machine')}."
                f"{held_again}")
    elif outcome == "unread":
        text = (f"Memory gate: this Codex call waited {seconds} s because the Mac was full "
                f"({_words(reason)}); the usage bar's answer can no longer be read, so it goes on now.{held_again}")
    else:
        text = (f"Memory gate: the Mac is still full after {seconds} s ({_words(reason)}). This call goes on "
                f"anyway; starting fewer agents or heavy commands at once helps.{held_again}")
    # No permissionDecision: Codex 0.173 refuses "allow" on PreToolUse outright ("unsupported
    # permissionDecision:allow"), and a deny would stop the person's work. Only a note.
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
    argv: Sequence[str] | None = None,
    **seams: Any,
) -> int:
    """Read the payload, decide, print. Exit 0 on every path, errors included.

    No arguments: the Claude Code hook, exactly as before. ``--codex``: the Codex hook. Any
    other argument list: silence, so a mistyped entry never holds or fails a call."""
    try:
        args = list(argv or ())
        if not args:
            decide: Callable[..., dict[str, Any] | None] = gate
        elif args == ["--codex"]:
            decide = gate_codex
        else:
            return 0
        raw = (stdin or sys.stdin).read(PAYLOAD_MAX_BYTES + 1)
        if len(raw) > PAYLOAD_MAX_BYTES:
            return 0
        payload = json.loads(raw)
        out = decide(payload, os.environ if env is None else env, **seams)
        if out is not None:
            (stdout or sys.stdout).write(json.dumps(out) + "\n")
    except Exception:
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main(argv=sys.argv[1:]))
