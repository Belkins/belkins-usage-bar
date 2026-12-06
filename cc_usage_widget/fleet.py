"""Fleet visibility: which Claude Code sessions are live, and on whose login.

The widget has always shown *accounts*; this module shows the **fleet** — the
Claude Code processes actually spending those accounts' quota, and which
account each one is spending.

Two facts make the attribution possible without asking any process anything:

* Claude Code writes a registry file per live instance into
  ``$CLAUDE_CONFIG_DIR/sessions/<pid>.json`` (the same mechanism claude-swap's
  ``process_detection`` reads);
* ``cswap run N`` launches Claude with ``CLAUDE_CONFIG_DIR`` pointing at
  ``<backup>/sessions/<N>-<email-slug>/``, so a registry file's *location* is
  the account it belongs to (``claude_swap.session.session_dir_for``).

So: registry files under the default config dir belong to the **default login**
(claude-swap's active slot, whatever that is right now — those sessions, the
*followers*, follow every future switch); registry files under a profile
directory belong to that profile's slot and are **pinned**.

Ownership is a second, separate fact (Claude Code 2.1.333+, docs/OWNERSHIP.md):
every transcript records a ``session-owner`` (``accountUuid`` +
``organizationUuid``). A session continued on any other account asks which
account to use on its next message, and one continued in another organization
also loses its prior thinking. So every row also carries its owner at two levels,
read from bounded transcript tails (plus a once-per-file 32 KiB head read):
``owner_slot`` / ``org_shifted`` (organization: preserved thinking) and
``owner_account_slot`` / ``account_shifted`` (account: the ownership prompt).

Honesty rules this module obeys (SPEC 4.3):

* ``cwd`` is passed through verbatim; nothing here infers a project name;
* a default-profile session *spends* the active slot and nothing else; which
  account *owns* it comes only from its own transcript's ``session-owner``
  record, never from the registry and never guessed — no record, no owner;
* a registry record we cannot read is counted and reported (``N unreadable``),
  never silently skipped: "no sessions" and "no readable records" are
  different answers;
* a directory mapping only affects the **next** ``cswap run`` in that
  directory, so it is rendered as a separate, clearly-labelled fact and never
  as the session's current login.

Cost: pure file reads (``glob`` + ``json.loads`` + ``os.kill(pid, 0)``) over a
handful of small files — no subprocess, nothing on the main thread, well inside
the SPEC 2.1 per-tick budget.
"""

from __future__ import annotations

import importlib
import json
import logging
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

LOGGER = logging.getLogger("cc_usage_widget.fleet")

SESSIONS_DIR_ENV = "CC_USAGE_WIDGET_SESSIONS_DIR"
"""Override for the default-profile session registry directory (tests)."""

INTERACTIVE_KIND = "interactive"
"""Only kind we render. ``bg``/``daemon``/``daemon-worker`` records are
Claude's own helpers, not seats at the fleet."""

PIN_HINT = (
    "Pins apply to the next 'bswap claude' / 'bswap run --share-history' in that directory; "
    "running pinned sessions keep their login, while followers of the default login "
    "ask which account to use after a switch"
)


@dataclass(frozen=True)
class SessionRow:
    """One live Claude Code instance, attributed to an account slot."""

    pid: int
    cwd: str
    """Verbatim, as the process reported it."""
    name: str = ""
    """Claude's own label for the session (``obsidian-2d``), or ``""``."""
    status: str = ""
    """``busy`` / ``idle`` / ``waiting``, verbatim; ``""`` when unreported."""
    started_at: float = 0.0
    slot: int | None = None
    """Account this session is spending. ``None`` = unknown (no active slot)."""
    pinned: bool = False
    """True = it runs in a ``cswap run`` profile, so a default-login switch
    does not move it. False = it follows the default login."""
    mapped_slot: int | None = None
    """Slot this session's directory is *mapped* to, when that differs from
    :attr:`slot`. It takes effect on the next launch, never now."""
    mapped_email: str = ""
    """Identity of the mapping above, when its slot could not be resolved."""
    pinned_here: bool = False
    """Whether THIS directory owns a pin (as opposed to inheriting one).

    Computed here, on the worker, because deciding it means normalising a path
    - a filesystem call - and the menu builder runs on the AppKit main thread
    (SPEC 2.3), where no syscall of ours is allowed.
    """
    owner_slot: int | None = None
    """Slot owning the latest ``organizationUuid`` in this session's transcript,
    when computable on the worker; ``None`` otherwise."""
    org_shifted: bool = False
    """True when an unpinned session's transcript ``organizationUuid`` belongs to
    a different organization than its current ``slot`` (risking thinking drop)."""
    session_id: str = ""
    """Claude Code session UUID from ``<pid>.json`` (used for ``claude --resume``)."""
    latched_credits: bool = False
    """True when the live session's recent transcript tail tripped Claude Code's
    usage-credits latch without a subsequent successful assistant response."""
    hit_rate_limit: bool = False
    """True when the live session's recent transcript tail hit a hard rate-limit
    without a subsequent successful assistant response."""
    owner_account_slot: int | None = None
    """Slot whose account (``uuid`` + ``organizationUuid`` in ``sequence.json``) matches
    the transcript's latest ``session-owner`` record; ``None`` when no record or no
    slot matches. Raw ids never leave this module, only the slot."""
    account_shifted: bool = False
    """True when :attr:`owner_account_slot` is known and differs from :attr:`slot`:
    the session will ask which account to use (Claude Code 2.1.333+), even within
    one organization."""
    awaiting_account_choice: bool = False
    """True when the transcript tail holds Claude Code's ``stored_login_refused``
    refusal (nothing was sent; the person must pick an account) and no good
    assistant reply after it."""
    thinking_dropped: bool = False
    """True when the transcript tail holds the "can't use thinking from another
    organization" notice and no assistant reply carrying thinking after it."""

    status_since: float | None = None
    """When :attr:`status` was last set (epoch seconds), from the registry's
    ``statusUpdatedAt`` only; ``None`` when it is missing, not a millisecond
    stamp, or in the future. ``updatedAt`` is no fallback: it moves for other
    reasons, and a duration drawn from it would be a guess (SPEC-CAPACITY 13.2)."""
    entrypoint: str = ""
    """The registry's ``entrypoint`` verbatim: ``cli`` for a person's session,
    ``sdk-…`` for another tool's helper, which writes no transcript we read."""
    proc_start: float | None = None
    """The registry's ``procStart`` (local time) as epoch seconds, or ``None``
    when it cannot be parsed. With Capacity's ``start_us`` it makes the
    (pid, process start) identity the control room joins on."""
    limit_since: float | None = None
    """When the stop at a limit or on credits that :attr:`hit_rate_limit` or
    :attr:`latched_credits` reports was written: the stop record's own
    ``timestamp`` (epoch seconds), ``None`` when it has none or no flag is set.
    Never the status stamp, which moves for other reasons (SPEC-CAPACITY 13.10)."""
    context_tokens: int | None = None
    """How much context the session carries now: the input, cache-read and
    cache-creation tokens of the latest good main-thread assistant reply in the
    transcript bytes this pass already read (no read of its own). ``None`` when
    no such reply was read, never ``0`` for "not read". A switch of the default
    login makes a follower write all of it to a cold cache again, so the
    Thinking Guard holds longer for a warm one (SPEC-CAPACITY 17.8)."""
    parent_session_id: str = ""
    """The whole id of the session this one was copied from ("copy to ... and continue"):
    the ``forkedFrom.sessionId`` Claude Code writes on the records it copied, read from the
    transcript's first 32 KiB (:func:`_head_parent_session`, one read per file once that
    head is whole; a younger file is read again each pass). ``""`` when it was not copied or that head was not read. Counted on
    this Mac on 5 December 2026: of the newest 60 transcripts, 5 carried ``forkedFrom``
    (``{sessionId, messageUuid}``, from their third or fourth record), none carried
    ``parentSessionId``, and no registry record carried any parent field
    (SPEC-CAPACITY 18.1)."""

SessionInfo = SessionRow
"""Backwards-compatible alias for :class:`SessionRow`."""


@dataclass(frozen=True)
class MappingRow:
    """One ``<backup>/mappings.json`` entry: a directory pinned to an identity."""

    path: str
    email: str
    org_uuid: str = ""
    slot: int | None = None
    """Live slot for ``(email, org_uuid)``, or ``None`` when the account is
    gone (upstream then falls back to the default login on the next launch)."""


@dataclass(frozen=True)
class FleetSnapshot:
    """What one fleet pass learned. Empty is a valid, silent answer."""

    sessions: tuple[SessionRow, ...] = ()
    mappings: tuple[MappingRow, ...] = ()
    notes: tuple[str, ...] = field(default_factory=tuple)
    """Lines the menu must show verbatim: ``2 unreadable``, or why a half of
    this pass could not run. Never empty *and* wrong — a fact we could not
    establish gets a note instead of a fabricated row."""
    pinned_scanned: bool = False
    """Whether the per-account profile directories were actually read. False
    means "0 pinned" is NOT a fact the menu may claim (review 2026-09-01)."""

    @property
    def default_sessions(self) -> tuple[SessionRow, ...]:
        return tuple(row for row in self.sessions if not row.pinned)

    @property
    def pinned_sessions(self) -> tuple[SessionRow, ...]:
        return tuple(row for row in self.sessions if row.pinned)


# ---------------------------------------------------------------------------
# Registry reading
# ---------------------------------------------------------------------------


def sessions_dir() -> Path:
    """Directory holding the default profile's session registry files.

    ``CC_USAGE_WIDGET_SESSIONS_DIR`` overrides it (tests). Otherwise claude-swap
    resolves the Claude config home for us — it honours ``CLAUDE_CONFIG_DIR``
    exactly as Claude Code does — and ``~/.claude`` is the last resort.
    """
    override = os.environ.get(SESSIONS_DIR_ENV)
    if override:
        return Path(override)
    try:
        from claude_swap.paths import get_claude_config_home

        return Path(get_claude_config_home()) / "sessions"
    except Exception:  # pragma: no cover - claude-swap absent
        return Path.home() / ".claude" / "sessions"


def _pid_alive(pid: int) -> bool:
    """``os.kill(pid, 0)``, with EPERM counting as alive (another uid owns it)."""
    if pid <= 1:
        return False
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except (OSError, OverflowError, ValueError):
        return False
    return True


_PID_MATCH_CACHE: dict[tuple[int, str], tuple[float, bool]] = {}
_PID_MATCH_TTL_S = 60.0
_TRANSCRIPT_TAIL_BYTES = 256 * 1024


def _pid_matches_proc_start(pid: int, proc_start: Any) -> bool:
    """Verify ``procStart`` against the live process (cached 60s) so recycled macOS PIDs
    are rejected. When ``procStart`` is absent (older records / unit tests), returns True."""
    if not proc_start:
        return True
    key = (pid, str(proc_start))
    now = time.monotonic()
    cached = _PID_MATCH_CACHE.get(key)
    if cached is not None and (now - cached[0]) < _PID_MATCH_TTL_S:
        return cached[1]
    try:
        from claude_swap.process_detection import pid_matches_record

        matched = bool(pid_matches_record(pid, str(proc_start)))
    except ImportError:
        matched = _stdlib_pid_matches_proc_start(pid, str(proc_start))
    except Exception:
        matched = True
    if len(_PID_MATCH_CACHE) > 256:
        _PID_MATCH_CACHE.clear()
    _PID_MATCH_CACHE[key] = (now, matched)
    return matched


_REAL_SUBPROCESS = subprocess
_REAL_SUBPROCESS_RUN = subprocess.run

_SPAWN_PASS_THROUGH = frozenset(
    {
        "close_fds",
        "cwd",
        "executable",
        "extra_groups",
        "group",
        "pass_fds",
        "preexec_fn",
        "process_group",
        "shell",
        "start_new_session",
        "umask",
        "user",
    }
)


def _inheritable_fds_above_stdio() -> bool:
    """Return True if any FD above stdio (0..2) is inheritable (or unreadable)."""
    try:
        names = os.listdir("/dev/fd")
    except OSError:
        return True
    for name in names:
        try:
            fd = int(name)
        except ValueError:
            continue
        if fd <= 2:
            continue
        try:
            if os.get_inheritable(fd):
                return True
        except OSError:
            continue
    return False


def _resolve_spawn_executable(name: Any, env: Any = None) -> str | None:
    if not isinstance(name, str) or not name:
        return None
    if os.path.dirname(name):
        return name
    found = shutil.which(name, path=os.pathsep.join(os.get_exec_path(env)))
    return None if found is None else os.path.abspath(found)


def _stdlib_spawn_run(cmd: Sequence[str], *, _runner: Any = None, **kwargs: Any) -> Any:
    """Stdlib Darwin fork-free ``posix_spawn`` fallback for ``subprocess.run``."""
    runner = subprocess.run if _runner is None else _runner
    if (
        sys.platform == "darwin"
        and isinstance(cmd, (list, tuple))
        and bool(cmd)
        and not (_SPAWN_PASS_THROUGH & kwargs.keys())
    ):
        executable = _resolve_spawn_executable(cmd[0], kwargs.get("env"))
        if executable is not None and not _inheritable_fds_above_stdio():
            return runner([executable, *cmd[1:]], close_fds=False, **kwargs)
    return runner(cmd, **kwargs)


def _spawn_run(cmd: Sequence[str], **kwargs: Any) -> Any:
    """Fork-free macOS ``subprocess.run`` wrapper (upstream claude-swap #518).

    Avoids ``fork()`` on macOS so libmalloc's ``MallocStackLogging`` fork hook
    cannot spam ``widget.log`` in a long-lived AppKit process. Prefers
    ``claude_swap.spawn.run`` when importable, falls back to CPython's
    ``posix_spawn`` path (absolute executable + ``close_fds=False`` when no
    inheritable FDs > 2 exist), and preserves test monkeypatches on
    ``subprocess``.
    """
    if subprocess is not _REAL_SUBPROCESS or getattr(subprocess, "run", None) is not _REAL_SUBPROCESS_RUN:
        return subprocess.run(cmd, **kwargs)
    try:
        cswap_spawn = importlib.import_module("claude_swap.spawn")
        cswap_run = getattr(cswap_spawn, "run", None)
    except Exception:
        cswap_run = None
    if callable(cswap_run):
        try:
            return cswap_run(cmd, **kwargs)
        except TypeError:
            pass
    return _stdlib_spawn_run(cmd, **kwargs)


def _stdlib_pid_matches_proc_start(pid: int, proc_start: str) -> bool:
    """Fallback ``ps -p <pid> -o lstart=,comm=`` check when ``claude_swap`` is absent."""
    import datetime as dt

    cleaned = " ".join(str(proc_start or "").split())
    if not cleaned:
        return True
    rec_dt: dt.datetime | None = None
    if cleaned.isdigit():
        try:
            raw_val = float(cleaned)
            if raw_val > 1e11:
                raw_val /= 1000.0
            if raw_val > 0:
                rec_dt = dt.datetime.fromtimestamp(raw_val)
        except (OSError, OverflowError, ValueError):
            rec_dt = None
    else:
        try:
            rec_dt = dt.datetime.strptime(cleaned, "%a %b %d %H:%M:%S %Y")
        except ValueError:
            rec_dt = None
    if rec_dt is None:
        return True
    try:
        proc = _spawn_run(
            ["ps", "-p", str(pid), "-o", "lstart=,comm="],
            env={**os.environ, "LC_ALL": "C"},
            capture_output=True,
            text=True,
            timeout=1.5,
        )
    except Exception:
        return True
    if proc.returncode != 0:
        return False
    parts = proc.stdout.strip().split(None, 5)
    if len(parts) < 5:
        return True
    try:
        live_dt = dt.datetime.strptime(" ".join(parts[:5]), "%a %b %d %H:%M:%S %Y")
    except ValueError:
        return True
    if live_dt <= rec_dt + dt.timedelta(seconds=5):
        return True
    comm = parts[5].lower() if len(parts) > 5 else ""
    return "claude" in comm


_OWNER_NEEDLES: tuple[bytes, ...] = (b'"credential_org"', b'"session-owner"', b'"organizationUuid"')
"""What marks a record that may name the session's organization, in the order the
owner lookup trusts them: the first needle with an org in the tail wins."""


def _org_of_line(line: bytes) -> str | None:
    """The ``organizationUuid`` one transcript record names (its attachment's first),
    or ``None`` when the line is not a whole record, names none, or a subagent wrote
    it: the owner this feeds can move the global login, and a subagent's record is
    not the session's (SPEC-CAPACITY 17.8)."""
    try:
        obj = json.loads(line.decode("utf-8", errors="replace"))
    except Exception:
        return None
    if not isinstance(obj, Mapping) or _is_sidechain(obj):
        return None
    att = obj.get("attachment")
    org = (att.get("organizationUuid") if isinstance(att, Mapping) else None) or obj.get("organizationUuid")
    if isinstance(org, str) and org.strip():
        return org.strip()
    return None


def _extract_owner_org_from_tail(data: bytes, *, start: int) -> str | None:
    """Extract the most recent ``organizationUuid`` from a bounded transcript tail buffer."""
    for needle in _OWNER_NEEDLES:
        pos = data.rfind(needle)
        while pos != -1:
            line_start = data.rfind(b"\n", 0, pos) + 1
            line_end = data.find(b"\n", pos)
            if line_end == -1:
                line_end = len(data)
            if start == 0 or line_start > 0:
                org = _org_of_line(data[line_start:line_end])
                if org is not None:
                    return org
            if line_start <= 0:
                break
            pos = data.rfind(needle, 0, line_start - 1)
    return None


def detect_jsonl_owner_org(jsonl_path: Path) -> str | None:
    """Read at most the trailing 256 KiB of *jsonl_path* and return the most recent
    ``organizationUuid`` recorded in ``credential_org``, ``session-owner``, or turn metadata."""
    try:
        with jsonl_path.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            if size <= 0:
                return None
            start = max(0, size - _TRANSCRIPT_TAIL_BYTES)
            fh.seek(start)
            data = fh.read(_TRANSCRIPT_TAIL_BYTES)
    except OSError:
        return None
    return _extract_owner_org_from_tail(data, start=start)


_ACCOUNT_NEEDLE: bytes = b'"accountUuid"'
"""What marks a record naming the session's owning *account* (``session-owner``
carries ``accountUuid`` beside ``organizationUuid``, E2 in docs/OWNERSHIP.md)."""

_HINT_ACCOUNT_ORG_KEY = "accountOrganizationUuid"
"""Where a latch hint (:func:`_owner_hint`) keeps the account's org: a key no
:data:`_OWNER_NEEDLES` needle matches, so the org lookup is not disturbed."""

_OWNER_HEAD_BYTES = 32 * 1024
"""How much of a transcript's head is read, once per file, when its tail names
no account: Claude Code writes ``session-owner`` when a session starts, so in a
long transcript the record sits at the top, far outside any tail window."""

_HEAD_OWNER_CACHE: dict[tuple[str, int], tuple[str, str] | None] = {}
"""``(path, inode) -> (accountUuid, organizationUuid) | None`` from a transcript's
head. A transcript is append-only, so its head never changes: one read per file
for the life of the process. Holds ids only, never transcript text."""

_HEAD_OWNER_CACHE_MAX = 4096


def _account_of_line(line: bytes) -> tuple[str, str] | None:
    """``(accountUuid, organizationUuid)`` one whole record names, or ``None``.

    The org is the record's own (``""`` when it carries none), so an account that
    belongs to several organizations resolves to the right slot. A record a subagent
    wrote names no owner, as in :func:`_org_of_line`."""
    try:
        obj = json.loads(line.decode("utf-8", errors="replace"))
    except Exception:
        return None
    if not isinstance(obj, Mapping) or _is_sidechain(obj):
        return None
    att = obj.get("attachment")
    src: Mapping[str, Any] = obj
    acct = obj.get("accountUuid")
    if not (isinstance(acct, str) and acct.strip()) and isinstance(att, Mapping):
        acct = att.get("accountUuid")
        src = att
    if not isinstance(acct, str) or not acct.strip():
        return None
    org = src.get("organizationUuid")
    if not isinstance(org, str) or not org.strip():
        org = src.get(_HINT_ACCOUNT_ORG_KEY)
    org_text = org.strip() if isinstance(org, str) else ""
    acct_text = acct.strip()
    if len(acct_text) > _OWNER_ORG_MAX_CHARS or len(org_text) > _OWNER_ORG_MAX_CHARS:
        return None
    return acct_text, org_text


def _extract_owner_account_from_tail(data: bytes, *, start: int) -> tuple[str, str] | None:
    """The most recent ``(accountUuid, organizationUuid)`` in a bounded tail buffer.

    Same whole-record rule as :func:`_extract_owner_org_from_tail`: a line cut by
    the window's start is never parsed."""
    pos = data.rfind(_ACCOUNT_NEEDLE)
    while pos != -1:
        line_start = data.rfind(b"\n", 0, pos) + 1
        line_end = data.find(b"\n", pos)
        if line_end == -1:
            line_end = len(data)
        if start == 0 or line_start > 0:
            found = _account_of_line(data[line_start:line_end])
            if found is not None:
                return found
        if line_start <= 0:
            break
        pos = data.rfind(_ACCOUNT_NEEDLE, 0, line_start - 1)
    return None


def _read_transcript_tail(jsonl_path: Path, limit: int = _TRANSCRIPT_TAIL_BYTES) -> tuple[bytes, int] | None:
    """``(bytes, start offset)`` of at most the trailing *limit* bytes, or ``None``."""
    try:
        with jsonl_path.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            if size <= 0:
                return None
            start = max(0, size - limit)
            fh.seek(start)
            return fh.read(limit), start
    except OSError:
        return None


def _head_owner_account(jsonl_path: Path) -> tuple[str, str] | None:
    """The latest ``(accountUuid, org)`` in the transcript's first 32 KiB, cached
    per ``(path, inode)``; ``None`` when it names none or cannot be read."""
    try:
        st = jsonl_path.stat()
    except OSError:
        return None
    key = (str(jsonl_path), int(st.st_ino))
    if key in _HEAD_OWNER_CACHE:
        return _HEAD_OWNER_CACHE[key]
    found: tuple[str, str] | None = None
    try:
        with jsonl_path.open("rb") as fh:
            head = fh.read(_OWNER_HEAD_BYTES)
    except OSError:
        return None
    if head:
        last_nl = head.rfind(b"\n")
        whole = head if len(head) < _OWNER_HEAD_BYTES else head[: last_nl + 1] if last_nl != -1 else b""
        found = _extract_owner_account_from_tail(whole, start=0)
    if len(_HEAD_OWNER_CACHE) >= _HEAD_OWNER_CACHE_MAX:
        _HEAD_OWNER_CACHE.clear()
    _HEAD_OWNER_CACHE[key] = found
    return found


_HEAD_PARENT_CACHE: dict[tuple[str, int], str] = {}
"""``(path, inode) -> parent session id`` (``""`` for none) from a transcript's head. A
whole head of an append-only transcript never changes, so one read per file for the life of
the process; an empty answer from a file still shorter than the head is not kept (review
O5). Holds ids only, never transcript text."""

_FORK_NEEDLE = b'"forkedFrom"'
_SESSION_ID_CHARS = frozenset("0123456789abcdefABCDEF-")


def _fork_parent_of_line(line: bytes, own: str) -> str:
    """``forkedFrom.sessionId`` of one whole record when it names another session in the
    shape of a session id, else ``""``. Structured fields only: a prompt that quotes the word
    is a ``user`` record's text, not a ``forkedFrom`` key."""
    try:
        obj = json.loads(line.decode("utf-8", errors="replace"))
    except Exception:
        return ""
    fork = obj.get("forkedFrom") if isinstance(obj, Mapping) else None
    sid = fork.get("sessionId") if isinstance(fork, Mapping) else None
    if not isinstance(sid, str):
        return ""
    sid = sid.strip()
    if not (8 <= len(sid) <= 64) or not set(sid) <= _SESSION_ID_CHARS or sid == own:
        return ""
    return sid


def _head_parent_session(jsonl_path: Path, own: str = "") -> str:
    """The id of the session *jsonl_path*'s session was copied from, or ``""``.

    Claude Code writes ``forkedFrom: {sessionId, messageUuid}`` on the records a copy carries
    over, which sit at the top of the new transcript and never in a tail window (measured on
    this Mac, 5 December 2026: from the third or fourth record; four of five within the first
    32 KiB). So the same bounded head read as :func:`_head_owner_account`: at most
    :data:`_OWNER_HEAD_BYTES`, whole lines only, cached per ``(path, inode)``. A record cut by
    the bound is not parsed, and the answer is then ``""``, never a guess. An empty answer is
    cached only once the file reaches the bound: a young copy's ``forkedFrom`` records can be
    written after the first pass reads it, and a cached ``""`` would hide its parent for the
    life of the process (review O5); a shorter file is read again on the next pass."""
    try:
        st = jsonl_path.stat()
    except OSError:
        return ""
    key = (str(jsonl_path), int(st.st_ino))
    if key in _HEAD_PARENT_CACHE:
        return _HEAD_PARENT_CACHE[key]
    try:
        with jsonl_path.open("rb") as fh:
            head = fh.read(_OWNER_HEAD_BYTES)
    except OSError:
        return ""
    found = ""
    if head:
        last_nl = head.rfind(b"\n")
        whole = head if len(head) < _OWNER_HEAD_BYTES else head[: last_nl + 1] if last_nl != -1 else b""
        for line in whole.split(b"\n"):
            if _FORK_NEEDLE in line:
                found = _fork_parent_of_line(line, own)
                if found:
                    break
    if not found and len(head) < _OWNER_HEAD_BYTES:
        return found
    if len(_HEAD_PARENT_CACHE) >= _HEAD_OWNER_CACHE_MAX:
        _HEAD_PARENT_CACHE.clear()
    _HEAD_PARENT_CACHE[key] = found
    return found


def detect_jsonl_owner(
    jsonl_path: Path, *, want_account: bool = True
) -> tuple[str | None, tuple[str, str] | None]:
    """``(organizationUuid, (accountUuid, org) | None)`` for one transcript, from
    one bounded 256 KiB tail read plus (when the tail names no account) a cached
    32 KiB head read. Never returns or logs transcript text."""
    got = _read_transcript_tail(jsonl_path)
    if got is None:
        return None, None
    data, start = got
    org = _extract_owner_org_from_tail(data, start=start)
    acct = _extract_owner_account_from_tail(data, start=start)
    if acct is None and start > 0 and want_account:
        acct = _head_owner_account(jsonl_path)
    return org, acct


def _identity_account_uuid(ident: Sequence[str] | None) -> str:
    if ident is None or len(ident) < 3:
        return ""
    return str(ident[2] or "")


def _slot_for_account(
    owner: tuple[str, str] | None,
    identities: Mapping[int, Sequence[str]],
    account_uuids: Mapping[int, str],
    *,
    current_slot: int | None,
) -> int | None:
    """The slot holding the transcript's ``(accountUuid, organizationUuid)``.

    Matched on the pair, because one person's account can sit in several
    organizations (one slot each): the account alone would pick a slot whose
    org drops thinking. A record with no org matches on the account alone. Among
    equal candidates the current slot wins, then the lowest number."""
    if owner is None:
        return None
    acct, acct_org = owner
    cands: list[int] = []
    for slot in sorted(identities):
        uuid = account_uuids.get(slot) or _identity_account_uuid(identities.get(slot))
        if not uuid or uuid != acct:
            continue
        ident = identities.get(slot)
        slot_org = str(ident[1] or "") if ident is not None and len(ident) > 1 else ""
        if acct_org and slot_org and slot_org != acct_org:
            continue
        cands.append(slot)
    if not cands:
        return None
    if current_slot is not None and current_slot in cands:
        return current_slot
    return cands[0]


def detect_workspace_owner(
    cwd: Path | str,
    identities: Mapping[int, Sequence[str]],
    *,
    current_slot: int | None = None,
    session_id: str | None = None,
    pid: int | None = None,
    projects_root: Path | None = None,
    tail_cache: Mapping[Path, tuple[bytes, int]] | None = None,
    account_uuids: Mapping[int, str] | None = None,
    allow_recent_fallback: bool = True,
    want_org: bool = True,
) -> tuple[int | None, bool, int | None, bool]:
    """``(owner_slot, org_shifted, owner_account_slot, account_shifted)`` for *cwd*.

    Org level (``owner_slot`` / ``org_shifted``) decides preserved thinking and keeps
    the shared-organization rule of :func:`detect_workspace_owner_slot`: a current
    slot in the owner's org is the owner. Account level (``owner_account_slot`` /
    ``account_shifted``) is the slot whose ``uuid`` + ``organizationUuid`` match the
    transcript's latest ``session-owner``: a session continued on any other slot
    asks which account to use (Claude Code 2.1.333+), same org or not.

    *identities* values are ``(email, org)`` or ``(email, org, accountUuid)``;
    *account_uuids* (``{slot: accountUuid}``) overrides the third element. Bounded
    reads only: a cached tail, else 256 KiB of tail, plus a once-per-file 32 KiB
    head read when no tail names an account. With *allow_recent_fallback* False
    only the session's own transcript is consulted (never "newest in the dir"):
    every caller whose answer can feed a gate that moves the default login passes
    False, because a neighbour's transcript is a guess and a guess is unknown.
    With *want_org* False (a pinned row, whose org answer is thrown away) the
    search stops as soon as the account is known, so a cached tail that already
    names the account costs no 256 KiB re-read on every pass.
    """
    acct_map: Mapping[int, str] = account_uuids or {}
    org_to_slots: dict[str, list[int]] = {}
    for slot in sorted(identities):
        ident = identities[slot]
        org = str(ident[1] or "") if len(ident) > 1 else ""
        if org:
            org_to_slots.setdefault(org, []).append(slot)
    has_accounts = any(acct_map.get(s) or _identity_account_uuid(identities[s]) for s in identities)
    if not org_to_slots and not has_accounts:
        return None, False, None, False

    cwd_str = str(cwd or "").strip()
    if not cwd_str:
        return None, False, None, False

    if projects_root is not None:
        root = projects_root
    else:
        override = os.environ.get(SESSIONS_DIR_ENV)
        root = (
            Path(override).parent / "projects"
            if override
            else (Path.home() / ".claude" / "projects")
        )
    if not root.is_dir():
        return None, False, None, False

    slugs = _candidate_project_slugs(cwd_str)

    pdirs = [root / s for s in slugs if (root / s).is_dir()]
    if not pdirs:
        return None, False, None, False

    sid = (session_id or "").strip()
    if not sid and pid is not None:
        reg_file = sessions_dir() / f"{pid}.json"
        if reg_file.is_file():
            try:
                sid = str(
                    json.loads(reg_file.read_text(encoding="utf-8", errors="replace")).get("sessionId")
                    or ""
                ).strip()
            except Exception:
                sid = ""

    owner_org: str | None = None
    owner_acct: tuple[str, str] | None = None
    if sid:
        for pdir in pdirs:
            cand = pdir / f"{sid}.jsonl"
            cached_tail = tail_cache.get(cand) if tail_cache is not None else None
            if cached_tail is not None:
                org = _extract_owner_org_from_tail(cached_tail[0], start=cached_tail[1])
                acct = _extract_owner_account_from_tail(cached_tail[0], start=cached_tail[1])
                if acct is not None and owner_acct is None:
                    owner_acct = acct
                if not want_org and owner_acct is not None:
                    break
                if org and org in org_to_slots:
                    owner_org = org
                    if owner_acct is None and cached_tail[1] > 0 and has_accounts:
                        owner_acct = _head_owner_account(cand)
                    break
                if cached_tail[1] == 0:
                    # Entire file was already read into tail_cache; no second read needed.
                    continue
            if cand.is_file():
                org, acct = detect_jsonl_owner(cand, want_account=has_accounts)
                if acct is not None and owner_acct is None:
                    owner_acct = acct
                if not want_org and owner_acct is not None:
                    break
                if org and org in org_to_slots:
                    owner_org = org
                    break

    if owner_org is None and allow_recent_fallback and want_org:
        newest: list[tuple[float, Path]] = []
        for pdir in pdirs:
            try:
                for p in pdir.glob("*.jsonl"):
                    try:
                        newest.append((p.stat().st_mtime, p))
                    except OSError:
                        continue
            except OSError:
                continue
        newest.sort(key=lambda item: item[0], reverse=True)
        for _mt, cand in newest[:3]:
            org, acct = detect_jsonl_owner(cand, want_account=has_accounts)
            if org and org in org_to_slots:
                owner_org = org
                if owner_acct is None:
                    owner_acct = acct
                break

    account_slot = _slot_for_account(owner_acct, identities, acct_map, current_slot=current_slot)
    account_shifted = bool(
        account_slot is not None and current_slot is not None and account_slot != current_slot
    )

    if owner_org is None:
        return None, False, account_slot, account_shifted

    slots_for_org = org_to_slots[owner_org]
    if current_slot is not None:
        cur_ident = identities.get(current_slot)
        cur_org = str(cur_ident[1] or "") if cur_ident is not None and len(cur_ident) > 1 else ""
        if cur_org and cur_org == owner_org:
            return current_slot, False, account_slot, account_shifted
        return slots_for_org[0], True, account_slot, account_shifted
    return slots_for_org[0], False, account_slot, account_shifted


def detect_workspace_owner_slot(
    cwd: Path | str,
    identities: Mapping[int, Sequence[str]],
    *,
    current_slot: int | None = None,
    session_id: str | None = None,
    pid: int | None = None,
    projects_root: Path | None = None,
    tail_cache: Mapping[Path, tuple[bytes, int]] | None = None,
    account_uuids: Mapping[int, str] | None = None,
    allow_recent_fallback: bool = True,
) -> tuple[int | None, bool]:
    """Return ``(owner_slot, org_shifted)`` for *cwd* using bounded tail reads.

    Shared-organization safe: when multiple slots belong to the same ``organizationUuid``
    and *current_slot* already shares that ``organizationUuid``, returns
    ``(current_slot, False)`` so same-org switches are never misreported as shifted.

    Account first: when the transcript's ``session-owner`` names an ``accountUuid``
    that a slot holds (``identities`` values carrying a third element, or
    *account_uuids*), that exact slot is the owner whenever the session sits outside
    the owner's org - never merely the first slot of the org. Without an account it
    falls back to ``organizationUuid`` exactly as before. *allow_recent_fallback*
    as in :func:`detect_workspace_owner`: pass False wherever the answer gates a
    move of the default login.
    """
    org_slot, org_shifted, account_slot, _acct_shifted = detect_workspace_owner(
        cwd,
        identities,
        current_slot=current_slot,
        session_id=session_id,
        pid=pid,
        projects_root=projects_root,
        tail_cache=tail_cache,
        account_uuids=account_uuids,
        allow_recent_fallback=allow_recent_fallback,
    )
    if account_slot is not None:
        if org_slot is not None and org_slot == current_slot and not org_shifted:
            # Same org as the owner: thinking is preserved, the current slot owns it.
            return org_slot, False
        acct_ident = identities.get(account_slot)
        cur_ident = identities.get(current_slot) if current_slot is not None else None
        acct_org = str(acct_ident[1] or "") if acct_ident is not None and len(acct_ident) > 1 else ""
        cur_org = str(cur_ident[1] or "") if cur_ident is not None and len(cur_ident) > 1 else ""
        if current_slot is not None and acct_org and acct_org == cur_org:
            return current_slot, False
        return account_slot, bool(current_slot is not None and account_slot != current_slot)
    return org_slot, org_shifted


def read_registry(directory: Path) -> tuple[tuple[dict[str, Any], ...], int]:
    """Live ``interactive`` records under *directory*, plus an unreadable count.

    Our own parser rather than ``process_detection.scan_sessions`` for one
    reason: that function's ``ClaudeSession`` drops the registry's ``name``
    field, and the whole point of a fleet row is that the operator recognises
    the session by its name. The liveness rule and the "count what you could
    not read" contract are copied from it deliberately.

    A folder that does not exist is no sessions: a Mac where Claude Code never
    ran has none. A folder that exists but cannot be listed (no read or search
    permission, or any other listing error) is ONE unreadable record, never no
    sessions: the compaction switch, the default-login rotation and the panel's
    Restore all treat an unreadable record as a live follower, and an empty
    answer from a folder we could not open would let them move the login under
    sessions we simply failed to see. ``Path.glob`` is not used to list because
    it swallows exactly that error and yields nothing.
    """
    records: list[dict[str, Any]] = []
    unreadable = 0
    try:
        with os.scandir(directory) as entries:
            paths = sorted(directory / entry.name for entry in entries if entry.name.endswith(".json"))
    except (FileNotFoundError, NotADirectoryError):
        return (), 0
    except OSError as exc:
        LOGGER.debug("fleet: session registry folder could not be listed: %r", type(exc).__name__)
        return (), 1
    for path in paths:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            pid = int(data["pid"])
        except FileNotFoundError:
            # Gone between glob and read: a session that exited during the
            # pass, not a record we failed to read.
            continue
        except (
            OSError,
            ValueError,  # JSONDecodeError, UnicodeDecodeError, bad int
            TypeError,
            KeyError,
            AttributeError,  # valid JSON that is not an object
            RecursionError,
            OverflowError,
        ) as exc:
            unreadable += 1
            LOGGER.debug("fleet: unreadable session record %s: %r", path, exc)
            continue
        if not _pid_alive(pid):
            continue
        if not _pid_matches_proc_start(pid, data.get("procStart")):
            continue
        if str(data.get("kind", "")) != INTERACTIVE_KIND:
            continue
        records.append({**data, "pid": pid})
    return tuple(records), unreadable


_INTERRUPTION_TAIL_BYTES = 16 * 1024
"""Maximum bytes read from the tail of a live session transcript when scanning
for usage-credits latches or rate-limit interruptions."""

_LATCH_CREDIT_SIGNATURES: tuple[str, ...] = (
    "now requires usage credits",
    "model_requires_usage_credits",
    "consent_unanswered",
    "out of usage credits",
    "you're out of usage credits",
)

_RATE_LIMIT_SIGNATURES: tuple[str, ...] = (
    "hit your fable limit",
    "hit your limit",
    "usage_limit_reached",
)


def _candidate_project_slugs(cwd: str) -> list[str]:
    """Claude Code project-directory slugs corresponding to *cwd*."""
    slugs: list[str] = []
    for cand_slug in (
        re.sub(r"[^a-zA-Z0-9-]", "-", cwd),
        cwd.replace("/", "-").replace(" ", "-"),
        cwd.replace("/", "-"),
    ):
        if cand_slug and cand_slug not in slugs:
            slugs.append(cand_slug)
    return slugs


def _default_projects_roots_for(sess_dir: Path) -> list[Path]:
    """Resolve Claude ``projects/`` roots for *sess_dir*.

    When ``CC_USAGE_WIDGET_SESSIONS_DIR`` is set (tests), stays strictly inside
    the test hierarchy and never touches ``~/.claude``.
    """
    roots: list[Path] = []
    sibling = Path(sess_dir).parent / "projects"
    if sibling.is_dir():
        roots.append(sibling)

    override = os.environ.get(SESSIONS_DIR_ENV)
    if override:
        env_projects = Path(override).parent / "projects"
        if env_projects.is_dir() and env_projects not in roots:
            roots.append(env_projects)
        return roots

    try:
        from claude_swap.paths import get_claude_config_home

        default_projects = Path(get_claude_config_home()) / "projects"
    except Exception:
        default_projects = Path.home() / ".claude" / "projects"
    if default_projects.is_dir() and default_projects not in roots:
        roots.append(default_projects)
    return roots


def _locate_session_jsonl(
    session_id: str,
    cwd: str,
    roots: list[Path],
    subdir_cache: dict[Path, list[Path]],
) -> Path | None:
    """Locate ``<session_id>.jsonl`` in O(1) via *cwd* slug, else scan root subdirs."""
    sid = session_id.strip()
    if not sid or "/" in sid or "\\" in sid or ".." in sid:
        return None
    filename = f"{sid}.jsonl"

    if cwd:
        slugs = _candidate_project_slugs(cwd)
        for root in roots:
            for slug in slugs:
                cand = root / slug / filename
                if cand.is_file():
                    return cand

    for root in roots:
        direct = root / filename
        if direct.is_file():
            return direct

    for root in roots:
        subdirs = subdir_cache.get(root)
        if subdirs is None:
            subdirs = []
            try:
                with os.scandir(root) as it:
                    for entry in it:
                        try:
                            if entry.is_dir():
                                subdirs.append(Path(entry.path))
                        except OSError:
                            continue
            except OSError:
                pass
            subdir_cache[root] = subdirs
        for subdir in subdirs:
            cand = subdir / filename
            if cand.is_file():
                return cand
    return None


def _int_or_zero(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        return int(value)
    return 0


def _has_assistant_content(msg: Mapping[str, Any]) -> bool:
    """True when an assistant ``message`` carries non-empty response content."""
    content = msg.get("content")
    if isinstance(content, str):
        return bool(content.strip())
    if isinstance(content, list):
        for item in content:
            if isinstance(item, str) and item.strip():
                return True
            if isinstance(item, Mapping):
                itype = str(item.get("type") or "").strip().lower()
                if itype in ("tool_use", "thinking"):
                    return True
                if itype == "text" and str(item.get("text") or "").strip():
                    return True
    return False


def _match_interruption_signatures(line_bytes: bytes) -> tuple[bool, bool]:
    """Check one JSONL record's bytes for latch/rate-limit signatures.

    Returns ``(latched_credits, hit_rate_limit)``. Never stores, logs, or
    returns any transcript text.
    """
    norm = (
        line_bytes.decode("utf-8", errors="replace")
        .replace("\u2019", "'")
        .replace("\\u2019", "'")
        .replace("\\'", "'")
        .lower()
    )
    latched = any(sig in norm for sig in _LATCH_CREDIT_SIGNATURES)
    rate_limited = any(sig in norm for sig in _RATE_LIMIT_SIGNATURES)
    return latched, rate_limited


_STOP = "stop"
_RELEASE = "release"
_NEUTRAL = ""

_WRAPPER_TAG = re.compile(r"^\s*<[a-z][a-z0-9_-]{0,40}>")
"""A user record whose text opens with a tag (``<command-name>``,
``<local-command-stdout>``, ``<task-notification>``) was written by Claude Code
around a slash command or a background task, not typed by the person. That the
person never starts a prompt this way is a judgment, not a measurement."""


def _record_timestamp(obj: Mapping[str, Any]) -> float | None:
    """A record's ``timestamp`` (ISO 8601 with a zone) as epoch seconds, else ``None``.
    A stamp with no zone is not guessed into one."""
    value = obj.get("timestamp")
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        stamp = datetime.fromisoformat(text)
    except ValueError:
        return None
    if stamp.tzinfo is None:
        return None
    seconds = stamp.timestamp()
    return seconds if math.isfinite(seconds) else None


def _is_persons_text(obj: Mapping[str, Any]) -> bool:
    """True for a ``user`` record the person typed: not a tool result, not a meta
    record, not a wrapper Claude Code writes around a command or a task notice."""
    if obj.get("isMeta") or obj.get("toolUseResult") is not None or obj.get("tool_use_id"):
        return False
    msg = obj.get("message")
    content = msg.get("content") if isinstance(msg, Mapping) else obj.get("content")
    text = ""
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        for item in content:
            if isinstance(item, Mapping):
                kind = str(item.get("type") or "").strip().lower()
                if kind == "tool_result":
                    return False
                if kind == "text" and isinstance(item.get("text"), str) and not text:
                    text = item["text"]
                elif kind == "image" and not text:
                    text = "[image]"
            elif isinstance(item, str) and not text:
                text = item
    if not text.strip():
        return False
    return not _WRAPPER_TAG.match(text)


def _classify_record(obj: Mapping[str, Any], line_bytes: bytes) -> tuple[str, bool, bool]:
    """What one transcript record means for a stop: ``(kind, credits, rate)``.

    ``kind`` is :data:`_STOP` for a record that carries a credits or rate-limit
    signature where an error can be (never a prompt, a tool result or a
    progress line, which can quote the words), :data:`_RELEASE` for the person's
    own text or an assistant reply that is not an error, and :data:`_NEUTRAL` for
    everything else: queued notices, scheduled-task and system records,
    snapshots, hook records (SPEC-CAPACITY 13.10)."""
    rec_type = str(obj.get("type") or "").strip().lower()
    if rec_type == "user":
        return (_RELEASE if _is_persons_text(obj) else _NEUTRAL), False, False
    if rec_type == "assistant":
        msg = obj.get("message")
        msg_map = msg if isinstance(msg, Mapping) else {}
        model = str(msg_map.get("model") or "").strip().lower()
        usage = msg_map.get("usage")
        usage_map = usage if isinstance(usage, Mapping) else {}
        has_real_tokens = (
            (
                _int_or_zero(usage_map.get("input_tokens")) > 0
                or _int_or_zero(usage_map.get("output_tokens")) > 0
                or _int_or_zero(usage_map.get("cache_read_input_tokens")) > 0
                or _int_or_zero(usage_map.get("cache_creation_input_tokens")) > 0
            )
            and bool(model)
            and model != "<synthetic>"
        )
        is_err_obj = bool(
            obj.get("isApiErrorMessage")
            or obj.get("is_error")
            or obj.get("error")
            or msg_map.get("error")
            or model == "<synthetic>"
        )
        if not is_err_obj and has_real_tokens:
            return _RELEASE, False, False
        m_latch, m_rl = _match_interruption_signatures(line_bytes)
        if m_latch or m_rl:
            return _STOP, m_latch, m_rl
        if not is_err_obj and _has_assistant_content(msg_map):
            return _RELEASE, False, False
        return _NEUTRAL, False, False

    subtype = str(obj.get("subtype") or "").strip().lower()
    is_explicit_err = bool(obj.get("isApiErrorMessage") or obj.get("is_error") or obj.get("error"))
    # Skip tool-result records (bash/test stderr mentioning rate limits) and
    # multi-line traceback payloads inside generic `result` records.
    if obj.get("tool_use_id") or obj.get("toolUseResult"):
        return _NEUTRAL, False, False
    is_result_err = False
    if rec_type == "result" and is_explicit_err:
        res_text = obj.get("result")
        if res_text is None:
            res_text = obj.get("error")
        if isinstance(res_text, str):
            low_res = res_text.lower()
            if (
                len(res_text) <= 400
                and "traceback (most recent call last)" not in low_res
                and "assertionerror" not in low_res
                and "\n  file \"" not in low_res
            ):
                is_result_err = True
        else:
            is_result_err = True
    is_error_candidate = (
        rec_type in ("error", "api_error")
        or (rec_type == "system" and (subtype in ("", "api_error", "error", "rate_limit") or is_explicit_err))
        or is_result_err
        or (rec_type == "" and is_explicit_err)
    )
    if not is_error_candidate:
        return _NEUTRAL, False, False
    m_latch, m_rl = _match_interruption_signatures(line_bytes)
    if m_latch or m_rl:
        return _STOP, m_latch, m_rl
    return _NEUTRAL, False, False


_StopState = tuple[bool, bool, "float | None"]
"""``(latched_credits, hit_rate_limit, limit_since)``."""

_NO_STOP: _StopState = (False, False, None)


def _is_sidechain(obj: Mapping[str, Any]) -> bool:
    """A record a subagent wrote (``isSidechain`` true). It neither sets nor clears
    the main session's stop latches, account ask or thinking drop: a subagent's
    refusal is not the person's to answer, and a subagent's good reply does not
    mean the main thread was answered (SPEC-CAPACITY 17.8). Only the literal
    ``true`` counts; a missing or odd value is a main-thread record, as before.
    Measured on 5 Dec 2026 over the newest 40 main transcripts on the build Mac:
    none held such a record (Claude Code writes subagents to files of their own),
    so this guards a format, not a daily event."""
    return obj.get("isSidechain") is True


def _context_of_record(obj: Mapping[str, Any]) -> int | None:
    """The context a good main-thread assistant reply was sent with: its usage's
    ``input_tokens`` + ``cache_read_input_tokens`` + ``cache_creation_input_tokens``.
    ``None`` for any other record (a sidechain, an error, a synthetic, no usage),
    so an unread context is never read as zero."""
    if _is_sidechain(obj) or str(obj.get("type") or "").strip().lower() != "assistant":
        return None
    msg = obj.get("message")
    msg_map = msg if isinstance(msg, Mapping) else {}
    model = str(msg_map.get("model") or "").strip().lower()
    if (
        not model
        or model == "<synthetic>"
        or obj.get("isApiErrorMessage")
        or obj.get("is_error")
        or obj.get("error")
        or obj.get("apiError")
        or msg_map.get("error")
    ):
        return None
    usage = msg_map.get("usage")
    if not isinstance(usage, Mapping):
        return None
    total = (
        _int_or_zero(usage.get("input_tokens"))
        + _int_or_zero(usage.get("cache_read_input_tokens"))
        + _int_or_zero(usage.get("cache_creation_input_tokens"))
    )
    return total if total > 0 else None


def _fold_context(lines: Iterable[bytes], current: int | None) -> int | None:
    """*current* moved forward by *lines*: the latest record that names a context wins."""
    for raw_line in lines:
        line_bytes = raw_line.strip()
        if not line_bytes or b'"usage"' not in line_bytes or b'"assistant"' not in line_bytes:
            continue
        try:
            obj = json.loads(line_bytes.decode("utf-8", errors="replace"))
        except Exception:
            continue
        if not isinstance(obj, Mapping):
            continue
        tokens = _context_of_record(obj)
        if tokens is not None:
            current = tokens
    return current


def _analyze_context_tail(raw_tail: bytes, *, truncated: bool) -> int | None:
    """:func:`_fold_context` over a bounded tail (its cut first line dropped)."""
    if not raw_tail:
        return None
    if truncated:
        nl = raw_tail.find(b"\n")
        if nl == -1:
            return None
        raw_tail = raw_tail[nl + 1 :]
    return _fold_context(raw_tail.splitlines(), None)


def _fold_records(lines: Iterable[bytes], state: _StopState) -> _StopState:
    """Apply transcript records in order to a stop state. A stop sets its flag and,
    when no stop is already held, its own time; the person's text or a good reply
    clears both; any other record leaves the state as it was."""
    credits, rate, since = state
    for raw_line in lines:
        line_bytes = raw_line.strip()
        if not line_bytes:
            continue
        try:
            obj = json.loads(line_bytes.decode("utf-8", errors="replace"))
        except Exception:
            continue
        if not isinstance(obj, Mapping) or _is_sidechain(obj):
            continue
        kind, m_latch, m_rl = _classify_record(obj, line_bytes)
        if kind == _RELEASE:
            credits, rate, since = False, False, None
        elif kind == _STOP:
            held = credits or rate
            credits, rate = credits or m_latch, rate or m_rl
            if not held or since is None:
                since = _record_timestamp(obj)
    return credits, rate, since


_OwnState = tuple[bool, bool]
"""``(awaiting_account_choice, thinking_dropped)``."""

_ASK = "ask"
_THINKING_NOTICE = "thinking"
_REPLY = "reply"
_THINKING_REPLY = "thinking-reply"

_REFUSAL_API_ERROR = "stored_login_refused"
"""Claude Code's machine-readable refusal enum on the synthetic assistant record
it writes when a session belongs to another account (E3)."""

_REFUSAL_TEXT = "this session belongs to another account"
"""Fallback for a refusal record without ``apiError``. Matched ONLY inside an
assistant API-error record, never across arbitrary lines: the bare phrase
"nothing was sent" matched 69 user prompts in the local corpus (E3)."""

_THINKING_DROP_TEXT = "can't use thinking from another organization"
"""The informational system notice Claude Code writes when prior thinking was
signed by another organization (E4)."""


def _assistant_text_lower(msg: Mapping[str, Any]) -> str:
    """Lower-cased text items of an assistant message, joined, apostrophes folded.
    Used for one containment test and dropped; never stored or logged."""
    content = msg.get("content")
    parts: list[str] = []
    if isinstance(content, str):
        parts.append(content)
    elif isinstance(content, list):
        for item in content[:8]:
            if isinstance(item, Mapping) and isinstance(item.get("text"), str):
                parts.append(item["text"][:512])
            elif isinstance(item, str):
                parts.append(item[:512])
    return " ".join(parts).replace("\u2019", "'").lower()


def _has_thinking_block(msg: Mapping[str, Any]) -> bool:
    content = msg.get("content")
    if not isinstance(content, list):
        return False
    return any(
        isinstance(item, Mapping) and str(item.get("type") or "").strip().lower() in ("thinking", "redacted_thinking")
        for item in content
    )


def _ownership_signal(obj: Mapping[str, Any]) -> str:
    """What one transcript record says about ownership, from structured fields only.

    :data:`_ASK` for Claude Code's synthetic refusal (``type == "assistant"`` and
    ``apiError == "stored_login_refused"``, or an ``isApiErrorMessage`` record whose
    text says the session belongs to another account); :data:`_THINKING_NOTICE` for
    the ``system``/``informational`` thinking-drop notice; :data:`_THINKING_REPLY` /
    :data:`_REPLY` for a good assistant reply with / without a thinking block;
    ``""`` for everything else - user prompts above all, which can quote any of it."""
    rec_type = str(obj.get("type") or "").strip().lower()
    if rec_type == "assistant":
        msg = obj.get("message")
        msg_map = msg if isinstance(msg, Mapping) else {}
        if obj.get("apiError") == _REFUSAL_API_ERROR:
            return _ASK
        if obj.get("isApiErrorMessage") is True and _REFUSAL_TEXT in _assistant_text_lower(msg_map):
            return _ASK
        model = str(msg_map.get("model") or "").strip().lower()
        is_err = bool(
            obj.get("isApiErrorMessage")
            or obj.get("is_error")
            or obj.get("error")
            or obj.get("apiError")
            or msg_map.get("error")
            or model == "<synthetic>"
        )
        if is_err or not _has_assistant_content(msg_map):
            return ""
        return _THINKING_REPLY if _has_thinking_block(msg_map) else _REPLY
    if rec_type == "system" and str(obj.get("subtype") or "").strip().lower() == "informational":
        content = obj.get("content")
        if isinstance(content, str) and _THINKING_DROP_TEXT in content[:1024].replace("\u2019", "'").lower():
            return _THINKING_NOTICE
    return ""


def _fold_ownership(lines: Iterable[bytes], state: _OwnState) -> _OwnState:
    """Apply transcript records in order to an ownership state. A refusal sets
    ``awaiting_account_choice`` and any good assistant reply clears it; a
    thinking-drop notice sets ``thinking_dropped`` and an assistant reply that
    carries a thinking block (thinking works again) clears it."""
    asking, thinking = state
    for raw_line in lines:
        line_bytes = raw_line.strip()
        if not line_bytes:
            continue
        # Cheap pre-filter: only assistant and system records can signal.
        if b'"assistant"' not in line_bytes and b'"informational"' not in line_bytes:
            continue
        try:
            obj = json.loads(line_bytes.decode("utf-8", errors="replace"))
        except Exception:
            continue
        if not isinstance(obj, Mapping) or _is_sidechain(obj):
            continue
        sig = _ownership_signal(obj)
        if sig == _ASK:
            asking = True
        elif sig == _THINKING_NOTICE:
            thinking = True
        elif sig == _REPLY:
            asking = False
        elif sig == _THINKING_REPLY:
            asking = False
            thinking = False
    return asking, thinking


def _analyze_ownership_tail(raw_tail: bytes, *, truncated: bool) -> _OwnState:
    """:func:`_fold_ownership` over a bounded tail (its cut first line dropped)."""
    if not raw_tail:
        return False, False
    if truncated:
        nl = raw_tail.find(b"\n")
        if nl == -1:
            return False, False
        raw_tail = raw_tail[nl + 1 :]
    return _fold_ownership(raw_tail.splitlines(), (False, False))


def _analyze_interruption_tail(raw_tail: bytes, *, truncated: bool) -> tuple[bool, bool]:
    """Scan bounded transcript tail bytes in chronological order.

    A later successful assistant response, or the person's own text, clears any
    earlier latch or rate-limit flag in the tail. Prompts and tool results never
    raise a flag, so editing code or discussing errors is no false positive.
    """
    credits, rate, _since = _analyze_tail_state(raw_tail, truncated=truncated)
    return credits, rate


def _analyze_tail_state(raw_tail: bytes, *, truncated: bool) -> _StopState:
    """:func:`_analyze_interruption_tail` with the stop's own time."""
    if not raw_tail:
        return _NO_STOP
    if truncated:
        nl = raw_tail.find(b"\n")
        if nl == -1:
            return _NO_STOP
        raw_tail = raw_tail[nl + 1 :]
    return _fold_records(raw_tail.splitlines(), _NO_STOP)


LIMIT_LATCH_MAX_ENTRIES = 4096
"""Hard cap on the latch's memory. A pass prunes it to the processes still running;
the cap holds even for a caller that never prunes (a session per entry, a few
hundred bytes: no transcript text, at most three org ids)."""

_LATCH_CATCHUP_BYTES = 256 * 1024
"""While a stop is held, a pass reads at most this much of what the transcript grew
by since the last pass, so a release written among a burst of records is not
missed. More than this unseen means the pass lost track: the state is then
derived again from what it read, as on a first sighting."""


@dataclass
class _LatchEntry:
    """What the latch remembers about one (pid, session id): where its transcript
    was read up to, and the stop it holds."""

    path: str
    offset: int
    """Bytes of the transcript already applied: the end of the last whole record read."""
    seen_size: int
    seen_mtime_ns: int
    credits: bool = False
    rate: bool = False
    since: float | None = None
    proc_start: str | None = None
    """The registry's ``procStart`` for this pid when the entry was made: a pid that
    later shows another start is another process, and the entry is not its."""
    owner_marks: tuple[tuple[int, str] | None, ...] = (None, None, None)
    """Per :data:`_OWNER_NEEDLES`, the latest whole record read that carries the
    needle and names an org: ``(offset of the record's line, org)``. Enough for the
    owner lookup to get, with no read, the answer it would get from the last 16 KiB
    (:func:`_owner_hint`); no transcript text is kept, only an org id."""
    account_mark: tuple[str, str] | None = None
    """The latest ``(accountUuid, organizationUuid)`` of any whole record this entry
    has read (``session-owner``), wherever it sat: ownership changes only through a
    new such record, so it is never aged out by the 16 KiB window. Ids only."""
    asking: bool = False
    """The session's latest ownership signal is a ``stored_login_refused`` refusal
    (E3) with no good assistant reply after it."""
    thinking: bool = False
    """A "can't use thinking from another organization" notice (E4) with no assistant
    reply carrying a thinking block after it."""
    context: int | None = None
    """The latest main-thread context this entry has read (:func:`_context_of_record`),
    kept so an unchanged or slowly growing transcript still has one; ``None`` = not read."""


_OWNER_ORG_MAX_CHARS = 128
"""An org longer than this is no identity's org (those are UUIDs) and is not kept,
so a strange record cannot make a latch entry large."""


def _latest_owner_marks(
    data: bytes, base: int, marks: tuple[tuple[int, str] | None, ...]
) -> tuple[tuple[int, str] | None, ...]:
    """*marks* moved forward by *data*: whole records starting at transcript offset
    *base* (on a line boundary). Searched from the end, as the owner lookup does."""
    out = list(marks)
    for index, needle in enumerate(_OWNER_NEEDLES):
        pos = data.rfind(needle)
        while pos != -1:
            line_start = data.rfind(b"\n", 0, pos) + 1
            line_end = data.find(b"\n", pos)
            if line_end == -1:
                line_end = len(data)
            org = _org_of_line(data[line_start:line_end])
            if org is not None and len(org) <= _OWNER_ORG_MAX_CHARS:
                out[index] = (base + line_start, org)
                break
            if line_start <= 0:
                break
            pos = data.rfind(needle, 0, line_start - 1)
    return tuple(out)


def _owner_hint(entry: "_LatchEntry", size: int) -> tuple[bytes, int]:
    """A ``tail_cache`` value from which :func:`detect_workspace_owner_slot` gets the
    answer it would get from the transcript's last 16 KiB, without reading it.

    The window starts at ``size - 16 KiB``; a record counts when its line starts
    inside it (any record when the window holds the whole file), as in
    :func:`_extract_owner_org_from_tail`. No org in the window gives an empty buffer
    with the window's start, so the lookup falls back to its 256 KiB read exactly
    when it did with the bytes in hand."""
    window = max(0, size - _INTERRUPTION_TAIL_BYTES)
    # The account line carries its org under a key no org needle matches, so the
    # org lookup sees exactly what it would see in the real 16 KiB tail.
    head = b""
    if entry.account_mark is not None:
        acct, acct_org = entry.account_mark
        head = b"\n" + json.dumps({"accountUuid": acct, _HINT_ACCOUNT_ORG_KEY: acct_org}).encode("utf-8")
    for mark in entry.owner_marks:
        if mark is not None and (window == 0 or mark[0] > window):
            return head + b"\n" + json.dumps({"organizationUuid": mark[1]}).encode("utf-8"), window
    return head, window


def _registry_process_running(pid: int, proc_start: str | None) -> bool:
    """The check :func:`read_registry` makes for a record, and no other: the pid is
    alive and its start is the one the record gave."""
    return _pid_alive(pid) and _pid_matches_proc_start(pid, proc_start)


class LimitLatch:
    """A stop at a limit or on credits, held for as long as its process lives.

    Measured over 900 transcripts (SPEC-CAPACITY 13.10): a stopped session goes on
    writing queued notices of background tasks, scheduled-task and system records
    while it waits, and the person comes back after a median of 1,180 s. So once a
    stop is seen for a (pid, session id) its flag holds until a later record is the
    person's own text or an assistant reply that is not an error; no time window
    ends it, and growth alone does not. Each pass reads only what a transcript grew
    by (bounded), and :meth:`prune` keeps the memory to the sessions that are live.
    Safe to share between threads."""

    def __init__(self, max_entries: int = LIMIT_LATCH_MAX_ENTRIES) -> None:
        self._max = max(1, int(max_entries))
        self._entries: dict[tuple[int, str], _LatchEntry] = {}
        self._lock = threading.Lock()

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)

    def _get(self, key: tuple[int, str]) -> _LatchEntry | None:
        with self._lock:
            return self._entries.get(key)

    def _put(self, key: tuple[int, str], entry: _LatchEntry) -> None:
        with self._lock:
            self._entries.pop(key, None)
            while len(self._entries) >= self._max:
                self._entries.pop(next(iter(self._entries)))
            self._entries[key] = entry

    def prune(
        self,
        live: Iterable[tuple[int, str]],
        *,
        running: Callable[[int, str | None], bool] | None = None,
    ) -> None:
        """Forget the stop of every process that ended: a new process starts from
        what its transcript says.

        *live* are the (pid, session id) pairs this pass read; they are kept. With no
        *running*, every other entry is forgotten (the caller vouches that *live* is
        the whole fleet). With *running* (what :func:`collect` passes), an entry this
        pass did not read is kept while ``running(pid, proc_start)`` says that same
        process still runs: a registry record unreadable for one pass, or pinned
        profiles not scanned, must not drop a held stop (SPEC-CAPACITY 13.10). It is
        forgotten when the process is gone, when the pid now has another start, or
        when this pass read the pid's record and it names another session."""
        keep = {(int(pid), str(sid)) for pid, sid in live}
        live_pids = {pid for pid, _sid in keep}
        with self._lock:
            absent = [(key, entry.proc_start) for key, entry in self._entries.items() if key not in keep]
        drop = [
            key
            for key, proc_start in absent
            if running is None or key[0] in live_pids or not running(key[0], proc_start)
        ]
        with self._lock:
            for key in drop:
                self._entries.pop(key, None)


_LIMIT_LATCH = LimitLatch()
"""The latch :func:`collect` uses: one per process, so a stop outlives the pass that saw it."""


def _read_span(path: Path, start: int, size: int) -> bytes | None:
    try:
        with path.open("rb") as fh:
            fh.seek(start)
            return fh.read(max(0, size - start))
    except OSError:
        return None


def _latched_state(
    cand: Path,
    st: os.stat_result,
    key: tuple[int, str],
    latch: LimitLatch,
    tail_cache: dict[Path, tuple[bytes, int]] | None,
    proc_start: Any = None,
    notices: dict[tuple[int, str], "_OwnState"] | None = None,
    contexts: dict[tuple[int, str], int | None] | None = None,
) -> _StopState:
    """The stop state of one live session, reading only what its transcript grew by.

    Also leaves in *tail_cache* what the owner lookup needs (:func:`_owner_hint`),
    so an unchanged transcript costs no read there either, and in *contexts* the
    session's latest main-thread context (``None`` when none was read)."""
    path = str(cand)
    size = int(st.st_size)
    start_text = str(proc_start).strip() if proc_start else None
    entry = latch._get(key)
    if entry is not None and entry.proc_start and start_text and entry.proc_start != start_text:
        # The pid came back with another start: another process, not this entry's.
        entry = None
    if (
        entry is not None
        and entry.path == path
        and entry.seen_size == size
        and entry.seen_mtime_ns == st.st_mtime_ns
    ):
        if tail_cache is not None:
            tail_cache[cand] = _owner_hint(entry, size)
        if notices is not None:
            notices[key] = (entry.asking, entry.thinking)
        if contexts is not None:
            contexts[key] = entry.context
        return entry.credits, entry.rate, entry.since
    grows = entry is not None and entry.path == path and size >= entry.offset
    if grows:
        assert entry is not None
        held = entry.credits or entry.rate
        bound = _LATCH_CATCHUP_BYTES if held else _INTERRUPTION_TAIL_BYTES
        start = max(entry.offset, size - bound)
        lost = start > entry.offset
        state: _StopState = _NO_STOP if lost else (entry.credits, entry.rate, entry.since)
        own: _OwnState = (False, False) if lost else (entry.asking, entry.thinking)
        # Kept even when the pass lost track: a context does not shrink without a
        # compaction, keeping it only makes a hold longer, and the next main-thread
        # reply read replaces it (a burst of subagent records names none).
        context: int | None = entry.context
        cut_head = lost
    else:
        start = max(0, size - _INTERRUPTION_TAIL_BYTES)
        state = _NO_STOP
        own = (False, False)
        context = None
        cut_head = start > 0
    raw = _read_span(cand, start, size) if size > start else b""
    if raw is None:
        if grows and entry is not None:
            if notices is not None:
                notices[key] = (entry.asking, entry.thinking)
            if contexts is not None:
                contexts[key] = entry.context
            return entry.credits, entry.rate, entry.since
        return _NO_STOP
    body_start = 0
    if cut_head:
        nl = raw.find(b"\n")
        body_start = len(raw) if nl == -1 else nl + 1
    body = raw[body_start:]
    last_nl = body.rfind(b"\n")
    whole, rest = (body[: last_nl + 1], body[last_nl + 1 :]) if last_nl != -1 else (b"", body)
    lines = whole.splitlines()
    applied = start + body_start + len(whole)
    if rest.strip():
        # A last record with no newline yet is applied only once it parses whole;
        # half a line still being written waits for the next pass.
        try:
            json.loads(rest.decode("utf-8", errors="replace"))
        except Exception:
            pass
        else:
            lines.append(rest)
            applied = size
    state = _fold_records(lines, state)
    own = _fold_ownership(lines, own)
    context = _fold_context(lines, context)
    body_offset = start + body_start
    applied_body = body[: applied - body_offset]
    marks = _latest_owner_marks(
        applied_body,
        body_offset,
        entry.owner_marks if grows and entry is not None else (None, None, None),
    )
    account_mark = _extract_owner_account_from_tail(b"\n" + applied_body, start=1)
    if account_mark is None and entry is not None and entry.path == path:
        account_mark = entry.account_mark
    fresh = _LatchEntry(
        path=path,
        offset=applied,
        seen_size=size,
        seen_mtime_ns=int(st.st_mtime_ns),
        credits=state[0],
        rate=state[1],
        since=state[2],
        proc_start=start_text,
        owner_marks=marks,
        account_mark=account_mark,
        asking=own[0],
        thinking=own[1],
        context=context,
    )
    latch._put(key, fresh)
    if tail_cache is not None:
        tail_cache[cand] = _owner_hint(fresh, size)
    if notices is not None:
        notices[key] = own
    if contexts is not None:
        contexts[key] = context
    return state


def detect_session_interruptions(
    sessions_dir: Path,
    projects_roots: Iterable[Path] | None = None,
    *,
    max_age_s: float = 180.0,
    now: float | None = None,
    records: Sequence[Mapping[str, Any]] | None = None,
    tail_cache: dict[Path, tuple[bytes, int]] | None = None,
    latch: LimitLatch | None = None,
    notices: dict[int, dict[str, Any]] | None = None,
    contexts: dict[int, int] | None = None,
    parents: dict[int, str] | None = None,
) -> dict[int, dict[str, Any]]:
    """Detect usage-credits latches and hard rate-limit hits in live sessions.

    With *parents* (a dict the caller owns) each located transcript's head also gives
    ``{pid: parent session id}`` for a session copied from another
    (:func:`_head_parent_session`: one cached read per file); one that was not copied is
    absent.

    With *contexts* (a dict the caller owns) the same bounded reads also fill
    ``{pid: tokens}`` with each session's latest main-thread context
    (:attr:`SessionRow.context_tokens`); a session whose context was not read is
    absent, never ``0``.

    With *notices* (a dict the caller owns) the same bounded reads also fill
    ``{pid: {"session_id", "awaiting_account_choice", "thinking_dropped"}}`` for
    sessions whose transcript shows an unanswered ownership refusal (E3) or a
    pending cross-organization thinking drop (E4); structured fields only.

    Reads ``sessionId`` from live interactive ``<pid>.json`` records under
    *sessions_dir* (or reuses pre-read *records*) and locates each
    ``<sessionId>.jsonl`` across *projects_roots*.

    With a *latch* (what :func:`collect` passes) a stop holds while its process
    lives, until the person's own text or a good reply follows it; *max_age_s* is
    not applied, and each pass reads only what a transcript grew by, at most
    16 KiB, or 256 KiB while a stop is held. Without one, a file older than
    *max_age_s* is skipped and the 16 KiB tail is judged alone.

    Never reads whole transcripts and never logs or returns prompt or
    transcript text. Returns ``{pid: {"session_id": str, "latched_credits": bool,
    "hit_rate_limit": bool, "limit_since": float | None}}`` for sessions
    currently in an interrupted state; ``limit_since`` is the stop record's own
    ``timestamp``.
    """
    sess_path = Path(sessions_dir)
    if records is None:
        records, _unreadable = read_registry(sess_path)
    if not records:
        return {}

    if projects_roots is None:
        roots = _default_projects_roots_for(sess_path)
    else:
        roots = [Path(r) for r in projects_roots if Path(r).is_dir()]
    if not roots:
        return {}

    now_ts = time.time() if now is None else float(now)
    subdir_cache: dict[Path, list[Path]] = {}
    out: dict[int, dict[str, Any]] = {}

    for record in records:
        pid = int(record["pid"])
        sid = str(record.get("sessionId") or "").strip()
        if not sid:
            continue
        cwd = str(record.get("cwd") or "").strip()
        cand = _locate_session_jsonl(sid, cwd, roots, subdir_cache)
        if cand is None:
            continue
        try:
            st = cand.stat()
        except OSError:
            continue
        if parents is not None:
            parent = _head_parent_session(cand, sid)
            if parent:
                parents[pid] = parent
        own: _OwnState = (False, False)
        context: int | None = None
        if latch is not None:
            own_out: dict[tuple[int, str], _OwnState] = {}
            ctx_out: dict[tuple[int, str], int | None] = {}
            latched, rate_limited, since = _latched_state(
                cand, st, (pid, sid), latch, tail_cache, record.get("procStart"), own_out, ctx_out
            )
            own = own_out.get((pid, sid), (False, False))
            context = ctx_out.get((pid, sid))
        else:
            if max_age_s >= 0.0 and (now_ts - st.st_mtime) > max_age_s:
                continue
            try:
                with cand.open("rb") as fh:
                    fh.seek(0, os.SEEK_END)
                    size = fh.tell()
                    if size <= 0:
                        continue
                    start = max(0, size - _INTERRUPTION_TAIL_BYTES)
                    fh.seek(start)
                    raw_tail = fh.read(_INTERRUPTION_TAIL_BYTES)
            except OSError:
                continue
            if tail_cache is not None:
                tail_cache[cand] = (raw_tail, start)
            latched, rate_limited, since = _analyze_tail_state(raw_tail, truncated=(start > 0))
            if notices is not None:
                own = _analyze_ownership_tail(raw_tail, truncated=(start > 0))
            if contexts is not None:
                context = _analyze_context_tail(raw_tail, truncated=(start > 0))
        if contexts is not None and context is not None:
            contexts[pid] = int(context)
        if notices is not None and (own[0] or own[1]):
            notices[pid] = {
                "session_id": sid,
                "awaiting_account_choice": bool(own[0]),
                "thinking_dropped": bool(own[1]),
            }
        if latched or rate_limited:
            prev = out.get(pid)
            if prev is not None:
                out[pid] = {
                    "session_id": sid,
                    "latched_credits": bool(prev["latched_credits"] or latched),
                    "hit_rate_limit": bool(prev["hit_rate_limit"] or rate_limited),
                    "limit_since": prev.get("limit_since") if prev.get("limit_since") is not None else since,
                }
            else:
                out[pid] = {
                    "session_id": sid,
                    "latched_credits": latched,
                    "hit_rate_limit": rate_limited,
                    "limit_since": since,
                }
            LOGGER.debug(
                "fleet: session interruption pid=%d latched_credits=%s hit_rate_limit=%s",
                pid,
                latched,
                rate_limited,
            )
    return out


_MONTHS = {
    name: index
    for index, name in enumerate(
        ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"), start=1
    )
}


def _status_since(value: Any, *, now: float) -> float | None:
    """``statusUpdatedAt`` as epoch seconds. Only a positive number above 1e11
    (milliseconds) counts; a bool, a text, a seconds-sized number, a value that
    is not finite or a time after *now* is ``None``, never a guess."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number) or number <= 1e11:
        return None
    seconds = number / 1000.0
    if seconds > now:
        return None
    return seconds


def _proc_start(value: Any) -> float | None:
    """``procStart`` (``'Tue Dec  1 09:03:23 2026'``, local time) as epoch seconds.

    Parsed by hand with English month names, so a process locale cannot change
    the answer; anything else is ``None``."""
    if not isinstance(value, str):
        return None
    parts = value.split()
    if len(parts) != 5:
        return None
    _weekday, month_name, day, clock, year = parts
    month = _MONTHS.get(month_name)
    pieces = clock.split(":")
    if month is None or len(pieces) != 3 or not all(p.isdigit() for p in (day, year, *pieces)):
        return None
    hour, minute, second = (int(p) for p in pieces)
    if not (1 <= int(day) <= 31 and hour < 24 and minute < 60 and second < 61 and 1970 <= int(year) < 3000):
        return None
    try:
        return float(time.mktime((int(year), month, int(day), hour, minute, second, 0, 0, -1)))
    except (OverflowError, ValueError):
        return None


def _row_from_record(
    record: Mapping[str, Any],
    *,
    slot: int | None,
    pinned: bool,
    interruption: Mapping[str, Any] | None = None,
    now: float | None = None,
    notice: Mapping[str, Any] | None = None,
    context_tokens: int | None = None,
    parent_session_id: str | None = None,
) -> SessionRow:
    started = record.get("startedAt", 0)
    try:
        started_at = float(started) / 1000.0 if started else 0.0
    except (TypeError, ValueError):
        started_at = 0.0
    sid = str(record.get("sessionId", "") or "").strip()
    latched = False
    hit_rl = False
    limit_since: float | None = None
    if interruption:
        intr_sid = str(interruption.get("session_id") or "").strip()
        if not intr_sid or not sid or intr_sid == sid:
            latched = bool(interruption.get("latched_credits", False))
            hit_rl = bool(interruption.get("hit_rate_limit", False))
            stamp = interruption.get("limit_since")
            if (latched or hit_rl) and isinstance(stamp, (int, float)) and not isinstance(stamp, bool):
                limit_since = float(stamp) if math.isfinite(float(stamp)) else None
    asking = thinking = False
    if notice:
        notice_sid = str(notice.get("session_id") or "").strip()
        if not notice_sid or not sid or notice_sid == sid:
            asking = bool(notice.get("awaiting_account_choice", False))
            thinking = bool(notice.get("thinking_dropped", False))
    return SessionRow(
        pid=int(record["pid"]),
        cwd=str(record.get("cwd", "") or ""),
        name=str(record.get("name", "") or ""),
        status=str(record.get("status") or ""),
        started_at=started_at,
        slot=slot,
        pinned=pinned,
        session_id=sid,
        latched_credits=latched,
        hit_rate_limit=hit_rl,
        status_since=_status_since(
            record.get("statusUpdatedAt"), now=time.time() if now is None else float(now)
        ),
        entrypoint=str(record.get("entrypoint") or ""),
        proc_start=_proc_start(record.get("procStart")),
        limit_since=limit_since,
        awaiting_account_choice=asking,
        thinking_dropped=thinking,
        context_tokens=(
            int(context_tokens)
            if isinstance(context_tokens, int) and not isinstance(context_tokens, bool) and context_tokens > 0
            else None
        ),
        parent_session_id=(
            str(parent_session_id).strip()
            if isinstance(parent_session_id, str) and parent_session_id.strip() != sid
            else ""
        ),
    )


# ---------------------------------------------------------------------------
# claude-swap side: identities, profiles, mappings
# ---------------------------------------------------------------------------


def account_identities(backup_dir: Path | None) -> dict[int, tuple[str, str]]:
    """``{slot: (email, organizationUuid)}`` from ``<backup>/sequence.json``.

    Read directly rather than through ``switcher``: constructing a switcher is
    the heavy path (Keychain, migrations), while this is the same plain JSON
    that ``switcher._find_account_slot`` scans. Unreadable file -> ``{}``, and
    every caller then degrades to "slot unknown" rather than to a guess.
    """
    if backup_dir is None:
        return {}
    path = Path(backup_dir) / "sequence.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    accounts = data.get("accounts")
    if not isinstance(accounts, dict):
        return {}
    out: dict[int, tuple[str, str]] = {}
    for key, record in accounts.items():
        if not isinstance(record, Mapping):
            continue
        try:
            slot = int(key)
        except (TypeError, ValueError):
            continue
        email = str(record.get("email", "") or "")
        if not email:
            continue
        out[slot] = (email, str(record.get("organizationUuid", "") or ""))
    return out


def account_full_identities(backup_dir: Path | None) -> dict[int, tuple[str, str, str]]:
    """``{slot: (email, organizationUuid, accountUuid)}`` from ``<backup>/sequence.json``.

    The account-level companion of :func:`account_identities` (which keeps its
    two-element shape for every existing caller): ``accountUuid`` is the record's
    ``uuid``, ``""`` when absent. Same read, same "unreadable -> ``{}``" rule.
    """
    if backup_dir is None:
        return {}
    path = Path(backup_dir) / "sequence.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    accounts = data.get("accounts")
    if not isinstance(accounts, dict):
        return {}
    out: dict[int, tuple[str, str, str]] = {}
    for key, record in accounts.items():
        if not isinstance(record, Mapping):
            continue
        try:
            slot = int(key)
        except (TypeError, ValueError):
            continue
        email = str(record.get("email", "") or "")
        if not email:
            continue
        out[slot] = (
            email,
            str(record.get("organizationUuid", "") or ""),
            str(record.get("uuid", "") or record.get("accountUuid", "") or ""),
        )
    return out


def account_uuids(backup_dir: Path | None) -> dict[int, str]:
    """``{slot: accountUuid}`` for every slot whose record carries one."""
    return {slot: ident[2] for slot, ident in account_full_identities(backup_dir).items() if ident[2]}


def identity_for_slot(backup_dir: Path | None, slot: int) -> tuple[str, str] | None:
    """``(email, org_uuid)`` for *slot*, or ``None`` when it is unknown.

    A pin is stored by identity, so a slot whose identity we cannot read must
    fail the pin loudly — writing a mapping with a guessed org silently
    produces one that never resolves.
    """
    return account_identities(backup_dir).get(int(slot))


def profile_sessions_dir(backup_dir: Path, slot: int, email: str) -> Path | None:
    """Registry directory inside slot *slot*'s ``cswap run`` profile.

    The ``<num>-<slug>`` naming is upstream's (``session.session_dir_for``);
    it is imported rather than reimplemented so a rename there lands as "no
    pinned sessions found", not as a confidently wrong directory.
    """
    try:
        from claude_swap.session import session_dir_for
    except Exception:  # pragma: no cover - claude-swap absent
        return None
    try:
        return Path(session_dir_for(Path(backup_dir), str(slot), email)) / "sessions"
    except Exception:  # pragma: no cover - upstream signature change
        return None


def _normalize_path(value: str | Path) -> str:
    """Mapping key normalisation, matching ``claude_swap.mappings``."""
    try:
        resolved = Path(value).expanduser().resolve()
    except OSError:  # pragma: no cover - unresolvable path
        resolved = Path(value)
    return os.path.normcase(str(resolved))


def load_mappings(
    backup_dir: Path | None, identities: Mapping[int, tuple[str, str]] | None = None
) -> tuple[MappingRow, ...]:
    """Directory pins from ``<backup>/mappings.json``, resolved to slots.

    Resolution is by **identity** — ``(email, organizationUuid)`` — because slot
    numbers are reused when an account is removed and re-added; that is
    upstream's own rule (``mappings.py`` module docstring). An entry whose
    identity matches no live account keeps ``slot=None`` and renders as such.
    """
    if backup_dir is None:
        return ()
    path = Path(backup_dir) / "mappings.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ()
    if not isinstance(data, dict):
        return ()
    entries = data.get("mappings")
    if not isinstance(entries, dict):
        return ()
    if identities is None:
        identities = account_identities(backup_dir)
    rows: list[MappingRow] = []
    for key, entry in entries.items():
        if not isinstance(entry, Mapping):
            continue
        email = str(entry.get("email", "") or "")
        org = str(entry.get("organizationUuid", "") or "")
        slot = None
        for candidate, (cand_email, cand_org) in identities.items():
            if cand_email == email and cand_org == org:
                slot = candidate
                break
        rows.append(MappingRow(path=str(key), email=email, org_uuid=org, slot=slot))
    return tuple(sorted(rows, key=lambda row: row.path))


def _mapping_for(cwd: str, mappings: Iterable[MappingRow]) -> MappingRow | None:
    """The longest mapped ancestor of *cwd*, mirroring ``MappingStore.resolve``."""
    if not cwd:
        return None
    target = Path(_normalize_path(cwd))
    best: MappingRow | None = None
    for row in mappings:
        candidate = Path(row.path)
        if candidate == target or candidate in target.parents:
            if best is None or len(row.path) > len(best.path):
                best = row
    return best


def exact_mapping(cwd: str, mappings: Iterable[MappingRow]) -> MappingRow | None:
    """The pin on *cwd* ITSELF, never one it merely inherits from an ancestor.

    ``Unpin`` must only offer to remove a mapping this directory owns:
    ``MappingStore.remove`` is an exact-key delete, so offering it for an
    inherited pin would either no-op (confusing) or invite removing a parent's
    mapping that governs other directories too.
    """
    key = _normalize_path(cwd) if cwd else ""
    if not key:
        return None
    for row in mappings:
        if row.path == key:
            return row
    return None


def set_mapping(backup_dir: Path, path: str | Path, email: str, org_uuid: str) -> None:
    """Pin *path* to ``(email, org_uuid)`` via upstream's atomic writer.

    Never hand-rolled: ``mappings.json`` is claude-swap's file, and its
    tempfile+replace write (and 0600/0700 modes) are part of the contract.
    """
    from claude_swap.mappings import MappingStore

    MappingStore(Path(backup_dir)).set(path, email, org_uuid)


def clear_mapping(backup_dir: Path, path: str | Path) -> bool:
    """Remove the pin for *path*. Returns whether one was there."""
    from claude_swap.mappings import MappingStore

    return bool(MappingStore(Path(backup_dir)).remove(path))


# ---------------------------------------------------------------------------
# Ownership summaries (pure, or bounded and content-free)
# ---------------------------------------------------------------------------


def is_interactive_follower(row: Any) -> bool:
    """A live default-profile session a person drives: unpinned and not another
    tool's ``sdk-*`` helper (Claude Code shows no account dialog in subprocess
    mode, E8). Reads attributes defensively so any row-like object works."""
    if bool(getattr(row, "pinned", False)):
        return False
    entry = str(getattr(row, "entrypoint", "") or "").strip().lower()
    return not entry.startswith("sdk")


def _slot_or_none(value: Any) -> int | None:
    """An owner field as a slot number; ``None`` for a missing, boolean or non-numeric one."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def followers_by_owner(sessions: Iterable[Any], *, unreadable: int = 0) -> dict[int | None, int]:
    """``{owner slot: live follower count}`` over *sessions* (no I/O).

    The ONE rule behind every move of the default login (the panel's Restore,
    ``bswap fix-thinking``): a restore to ``#N`` is safe only when this returns
    exactly ``{N: count}``, because moving the default login to one owner strands
    every follower owned elsewhere. The owner is the account-level owner when
    known, else the org-level owner, else ``None`` (unknown); ``sdk-*`` helpers
    and pinned rows are not followers (:func:`is_interactive_follower`).

    *unreadable* is the number of registry records that could not be read
    (:func:`unreadable_records` of a pass's notes): each one may be a live
    follower, so each counts under ``None`` - a reading that could not be made
    is never read as "no follower there".
    """
    out: dict[int | None, int] = {}
    for row in sessions:
        if not is_interactive_follower(row):
            continue
        owner = _slot_or_none(getattr(row, "owner_account_slot", None))
        if owner is None:
            owner = _slot_or_none(getattr(row, "owner_slot", None))
        out[owner] = out.get(owner, 0) + 1
    try:
        missing = max(0, int(unreadable))
    except (TypeError, ValueError):
        missing = 1
    if missing:
        out[None] = out.get(None, 0) + missing
    return out


_UNREADABLE_NOTE_RE = re.compile(r"^(\d+) session records? unreadable\b")


def unreadable_records(notes: Iterable[str]) -> int:
    """How many registry records :func:`collect` could not read, from its own notes.

    The panel only sees a pass's notes (``UiSnapshot.fleet_notes``), so this reads
    back the one note :func:`collect` writes for them. Pinned and default records
    are counted together: an unreadable pinned record blocks a restore too, which
    errs on the side of moving nobody.
    """
    total = 0
    for note in notes or ():
        match = _UNREADABLE_NOTE_RE.match(str(note or ""))
        if match:
            total += int(match.group(1))
    return total


_CROSSING_MAX_FILES = 400
_CROSSING_MAX_AGE_S = 7 * 86400.0


def count_session_crossings(
    projects_dir: Path | str | None = None,
    *,
    max_age_s: float = _CROSSING_MAX_AGE_S,
    max_files: int = _CROSSING_MAX_FILES,
    now: float | None = None,
) -> dict[str, int]:
    """Recent cross-account crossings in local transcripts, as counts only.

    Scans at most *max_files* of the newest ``<projects>/<slug>/*.jsonl`` files
    modified within *max_age_s*, reading only each file's last 16 KiB, and counts
    records by structured fields (:func:`_ownership_signal`): ownership refusals
    (``stored_login_refused``, E3) and cross-organization thinking drops (E4).
    Returns ``{"files_scanned", "account_choice_events", "account_choice_sessions",
    "thinking_dropped_events", "thinking_dropped_sessions"}`` - integers, never a
    path, an id or a byte of transcript text. Never raises.
    """
    out = {
        "files_scanned": 0,
        "account_choice_events": 0,
        "account_choice_sessions": 0,
        "thinking_dropped_events": 0,
        "thinking_dropped_sessions": 0,
    }
    if projects_dir is None:
        roots = _default_projects_roots_for(sessions_dir())
        root = roots[0] if roots else None
    else:
        root = Path(projects_dir)
    if root is None:
        return out
    moment = time.time() if now is None else float(now)
    horizon = moment - max(0.0, float(max_age_s))
    found: list[tuple[float, str]] = []
    try:
        with os.scandir(root) as top:
            subdirs = [entry.path for entry in top if entry.is_dir(follow_symlinks=False)]
    except OSError:
        return out
    for sub in subdirs:
        try:
            with os.scandir(sub) as it:
                for entry in it:
                    if not entry.name.endswith(".jsonl"):
                        continue
                    try:
                        mtime = entry.stat().st_mtime
                    except OSError:
                        continue
                    if mtime >= horizon:
                        found.append((mtime, entry.path))
        except OSError:
            continue
    found.sort(reverse=True)
    for _mtime, path in found[: max(0, int(max_files))]:
        got = _read_transcript_tail(Path(path), _INTERRUPTION_TAIL_BYTES)
        if got is None:
            continue
        data, start = got
        out["files_scanned"] += 1
        if start > 0:
            nl = data.find(b"\n")
            data = b"" if nl == -1 else data[nl + 1 :]
        if b"stored_login_refused" not in data and b"another account" not in data and b"another organization" not in data:
            continue
        asks = drops = 0
        for line in data.splitlines():
            if b'"assistant"' not in line and b'"informational"' not in line:
                continue
            try:
                obj = json.loads(line.decode("utf-8", errors="replace"))
            except Exception:
                continue
            if not isinstance(obj, Mapping):
                continue
            if _is_sidechain(obj):
                continue  # a subagent's record is not the session's ask or drop (SPEC 17.8)
            sig = _ownership_signal(obj)
            if sig == _ASK:
                asks += 1
            elif sig == _THINKING_NOTICE:
                drops += 1
        out["account_choice_events"] += asks
        out["thinking_dropped_events"] += drops
        out["account_choice_sessions"] += 1 if asks else 0
        out["thinking_dropped_sessions"] += 1 if drops else 0
    return out


# ---------------------------------------------------------------------------
# The pass
# ---------------------------------------------------------------------------


def collect(
    *,
    backup_dir: Path | None,
    active_slot: int | None,
    emails: Mapping[int, str] | None = None,
    latch: LimitLatch | None = None,
) -> FleetSnapshot:
    """One fleet pass. Never raises; anything it could not learn becomes a note.

    Args:
        backup_dir: claude-swap's backup root, or ``None`` when claude-swap is
            not wired — the default-profile fleet is still reported.
        active_slot: the slot the default login currently points at. Every
            default-profile session is attributed to it, and to nothing else.
        emails: ``{slot: email}`` from the widget's own rows, merged with the
            identities on disk so a slot missing from either source is still
            scanned for pinned sessions.
        latch: where a stop at a limit is remembered between passes; the
            process's own :data:`_LIMIT_LATCH` by default. At the end of every
            pass it forgets the processes that ended (or whose pid now has
            another start); a session this pass did not read, but whose process
            still runs, keeps its stop.
    """
    notes: list[str] = []
    rows: list[SessionRow] = []
    stops = _LIMIT_LATCH if latch is None else latch
    live_keys: set[tuple[int, str]] = set()

    default_dir = sessions_dir()
    records, unreadable = read_registry(default_dir)
    tail_cache: dict[Path, tuple[bytes, int]] = {}
    default_interruptions: dict[int, dict[str, Any]] = {}
    default_notices: dict[int, dict[str, Any]] = {}
    default_contexts: dict[int, int] = {}
    default_parents: dict[int, str] = {}
    if records:
        try:
            default_interruptions = detect_session_interruptions(
                default_dir,
                records=records,
                tail_cache=tail_cache,
                latch=stops,
                notices=default_notices,
                contexts=default_contexts,
                parents=default_parents,
            )
        except Exception:
            default_interruptions = {}
    rows.extend(
        _row_from_record(
            record,
            slot=active_slot,
            pinned=False,
            interruption=default_interruptions.get(int(record["pid"])),
            notice=default_notices.get(int(record["pid"])),
            context_tokens=default_contexts.get(int(record["pid"])),
            parent_session_id=default_parents.get(int(record["pid"])),
        )
        for record in records
    )

    full_identities = account_full_identities(backup_dir)
    identities: dict[int, tuple[str, str]] = {
        slot: (ident[0], ident[1]) for slot, ident in full_identities.items()
    }
    acct_uuids: dict[int, str] = {slot: ident[2] for slot, ident in full_identities.items() if ident[2]}
    pinned_roots: dict[tuple[int, int], Path] = {}
    known: dict[int, str] = {slot: email for slot, (email, _org) in identities.items()}
    for slot, email in (emails or {}).items():
        if email:
            known.setdefault(int(slot), str(email))

    pinned_scanned = False
    if backup_dir is None:
        notes.append("claude-swap backup directory unknown — pinned sessions not scanned")
    elif not known:
        notes.append("account identities unreadable — pinned sessions not scanned")
    else:
        missing_upstream = False
        for slot in sorted(known):
            directory = profile_sessions_dir(Path(backup_dir), slot, known[slot])
            if directory is None:
                missing_upstream = True
                break
            profile_records, profile_unreadable = read_registry(directory)
            unreadable += profile_unreadable
            prof_interruptions: dict[int, dict[str, Any]] = {}
            prof_notices: dict[int, dict[str, Any]] = {}
            prof_contexts: dict[int, int] = {}
            prof_parents: dict[int, str] = {}
            if profile_records:
                try:
                    prof_interruptions = detect_session_interruptions(
                        directory,
                        records=profile_records,
                        tail_cache=tail_cache,
                        latch=stops,
                        notices=prof_notices,
                        contexts=prof_contexts,
                        parents=prof_parents,
                    )
                except Exception:
                    prof_interruptions = {}
                prof_projects = Path(directory).parent / "projects"
                for record in profile_records:
                    pinned_roots[(slot, int(record["pid"]))] = prof_projects
            rows.extend(
                _row_from_record(
                    record,
                    slot=slot,
                    pinned=True,
                    interruption=prof_interruptions.get(int(record["pid"])),
                    notice=prof_notices.get(int(record["pid"])),
                    context_tokens=prof_contexts.get(int(record["pid"])),
                    parent_session_id=prof_parents.get(int(record["pid"])),
                )
                for record in profile_records
            )
        if missing_upstream:
            notes.append(
                "claude-swap session module unavailable — pinned sessions not scanned"
            )
        else:
            pinned_scanned = True

    for row in rows:
        if row.session_id:
            live_keys.add((row.pid, row.session_id))
    stops.prune(live_keys, running=_registry_process_running)

    mappings = load_mappings(backup_dir, identities)
    resolved: list[SessionRow] = []
    for row in rows:
        mapping = None if row.pinned else _mapping_for(row.cwd, mappings)
        # An unresolvable mapping (its account is gone) is always pending:
        # with no active slot known, `None != None` would hide a dead pin.
        pending = mapping is not None and (mapping.slot is None or mapping.slot != row.slot)
        own = exact_mapping(row.cwd, mappings) is not None if mappings else False
        owner_slot: int | None = row.slot if row.pinned else None
        org_shifted = False
        account_slot: int | None = None
        account_shifted = False
        if not row.pinned and identities and row.cwd:
            # A follower's owner gates every move of the default login (Restore,
            # ``bswap fix-thinking``), so only its own transcript counts: a
            # neighbour's newest transcript is a guess, and a guess is unknown.
            try:
                owner_slot, org_shifted, account_slot, account_shifted = detect_workspace_owner(
                    row.cwd,
                    full_identities,
                    current_slot=row.slot,
                    session_id=row.session_id or None,
                    pid=row.pid,
                    tail_cache=tail_cache,
                    account_uuids=acct_uuids,
                    allow_recent_fallback=False,
                )
            except Exception:
                owner_slot, org_shifted, account_slot, account_shifted = None, False, None, False
        elif row.pinned and acct_uuids and row.cwd and row.session_id:
            # A pinned session spends its own slot (owner_slot stays that slot), but
            # it may have been resumed from another account's transcript: then it
            # asks too. Only its own transcript counts - never "newest in the dir".
            root = pinned_roots.get((row.slot if row.slot is not None else -1, row.pid))
            try:
                _o, _s, account_slot, account_shifted = detect_workspace_owner(
                    row.cwd,
                    full_identities,
                    current_slot=row.slot,
                    session_id=row.session_id,
                    projects_root=root if root is not None and root.is_dir() else None,
                    tail_cache=tail_cache,
                    account_uuids=acct_uuids,
                    allow_recent_fallback=False,
                    want_org=False,
                )
            except Exception:
                account_slot, account_shifted = None, False
        if pending or own or owner_slot is not None or org_shifted or account_slot is not None:
            # ``replace``, never a field-by-field rebuild: the row is the registry's
            # record plus what this pass learned. A rebuild that listed its fields
            # dropped ``status_since``, ``entrypoint`` and ``proc_start`` for every
            # row with a pin or an owner (15 of 15 on the Mac it was built for).
            row = replace(
                row,
                mapped_slot=mapping.slot if pending else None,
                mapped_email=(
                    mapping.email if pending and mapping.slot is None else ""
                ),
                pinned_here=own,
                owner_slot=owner_slot,
                org_shifted=org_shifted,
                owner_account_slot=account_slot,
                account_shifted=account_shifted,
            )
        resolved.append(row)

    if unreadable:
        notes.append(
            f"{unreadable} session record{'s' if unreadable != 1 else ''} unreadable — "
            "the fleet may be larger than this"
        )

    resolved.sort(key=lambda row: (row.slot is None, row.slot or 0, row.cwd, row.pid))
    return FleetSnapshot(
        sessions=tuple(resolved),
        mappings=mappings,
        notes=tuple(notes),
        pinned_scanned=pinned_scanned,
    )
