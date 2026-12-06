"""Stdlib-only Claude Code hook installer, status inspector, and version checks (F8 / E8).

Manages opt-in Belkins ``PreCompact`` and ``SessionStart`` (matcher ``"compact"``)
hooks inside ``~/.claude/settings.json``:

- Atomic, backup-first merge that never modifies user hooks or unrelated settings.
- Written through the real file: a ``settings.json`` that is a symlink (a dotfiles
  setup; E7 shows every ``cswap run`` profile links to it) stays a symlink, and the
  edit lands on the file it points to.
- Read-modify-write under a lock, with a re-read right before the write: when
  Claude Code (``/model`` saving a default) changed the file since it was read, the
  edit is made again on the new bytes instead of overwriting them.
- Idempotent ``install_hooks()`` and clean ``uninstall_hooks()`` with byte-identical
  round-trip restoration when no other keys changed between ``on`` and ``off``.
- Pure POSIX shell one-liners (zero Python startup, zero transcript reads/writes,
  fail-open ``exit 0``, silent under ``claude -p`` / missing state files).
- Shared cross-worker file contracts under ``WIDGET_HOME``:
    - ``.compact_marks.jsonl`` (``0o600``, bounded to 200 lines / <= 256 KB)
    - ``.compact_armed.json``  (``0o600``, written by the background worker)
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

# The ONE version gate for CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG lives in accounts
# (review SHOULD 5): these names are that function and that constant, re-exported
# so `bswap` callers that read them from here get the same answer as the engine.
from .accounts import (  # noqa: F401  (re-exported)
    MIN_CLAUDE_CODE_VERSION_ACCOUNT_DIALOG_OFF,
    account_dialog_off_supported,
    default_profile_sh,
    is_default_profile_dir,
)

MARKS_FILENAME = ".compact_marks.jsonl"
ARMED_FILENAME = ".compact_armed.json"
MAX_MARKS_LINES = 200
MAX_MARKS_BYTES = 256 * 1024

HOOK_MARKER_PREFIX = "# belkins-compact-hook:"
PRECOMPACT_MARKER = f"{HOOK_MARKER_PREFIX}PreCompact"
SESSIONSTART_MARKER = f"{HOOK_MARKER_PREFIX}SessionStart"

_SEMVER_RE = re.compile(r"(\d+)\.(\d+)\.(\d+)")


def default_settings_path() -> Path:
    """Return the default Claude Code user settings path (``~/.claude/settings.json``)."""
    return Path.home() / ".claude" / "settings.json"


def default_widget_home() -> Path:
    """Return ``WIDGET_HOME`` (honoring ``CC_USAGE_WIDGET_HOME`` if set)."""
    override = os.environ.get("CC_USAGE_WIDGET_HOME", "").strip()
    if override:
        return Path(override).expanduser()
    return Path(__file__).resolve().parents[1]


def marks_file_path(widget_home: Path | None = None) -> Path:
    """Return ``WIDGET_HOME / '.compact_marks.jsonl'``."""
    return (widget_home or default_widget_home()) / MARKS_FILENAME


def armed_file_path(widget_home: Path | None = None) -> Path:
    """Return ``WIDGET_HOME / '.compact_armed.json'``."""
    return (widget_home or default_widget_home()) / ARMED_FILENAME


def backup_settings_path(settings_path: Path) -> Path:
    """Return the backup path for *settings_path* written before first edit."""
    return settings_path.with_name(f"{settings_path.name}.belkins.bak")


def parse_semver(version: str | None) -> tuple[int, int, int] | None:
    """Extract the first ``major.minor.patch`` tuple from *version*, or ``None``."""
    if not version:
        return None
    m = _SEMVER_RE.search(str(version))
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def claude_code_version(
    claude_bin: str | Path | None = None,
    *,
    timeout: float = 2.0,
) -> str | None:
    """Return the installed Claude Code semver string (e.g. ``'2.1.337'``), or ``None``."""
    exe = str(claude_bin) if claude_bin else (shutil.which("claude") or "")
    if not exe:
        return None
    try:
        proc = subprocess.run(
            [exe, "--version"],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except Exception:
        return None
    out = (proc.stdout or "") + "\n" + (proc.stderr or "")
    parsed = parse_semver(out)
    if parsed is None:
        return None
    return f"{parsed[0]}.{parsed[1]}.{parsed[2]}"


def _atomic_write_bytes(path: Path, data: bytes, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


MARK_PINNED = "pinned"
"""A mark's ``config_dir`` for any profile but the default (which is ``""``). A
mark never holds a path: a profile folder carries the home folder and the
account's name. Marks an earlier build wrote hold the path there; the reader
takes any non-default value as a pinned session and drops the path
(``accounts._scrub_compact_mark``)."""


def _mark_profile_sh() -> str:
    """POSIX ``sh`` setting ``mc`` (the mark's ``config_dir``: ``""`` or
    :data:`MARK_PINNED`) and ``ms`` (the mark's ``slot``: the leading digits of the
    profile folder's own name, which claude-swap names ``<N>-<slug>``; ``""`` for
    the default profile or a folder whose name starts with no digit) from ``cfg``,
    after :func:`accounts.default_profile_sh`. ``cfg`` itself is left as it is for
    the pinned advisory, which never writes it anywhere. No Python starts."""
    return (
        'mc=""; ms=""; '
        'if [ -n "$cfg" ]; then '
        f"mc={MARK_PINNED}; "
        "ms=$(printf \"%s\" \"$cfg\" | sed -nE 's|/*$||; s|.*/||; s/^([0-9]+).*/\\1/p'); "
        "fi; "
    )


def build_precompact_command(widget_home: Path | None = None) -> str:
    """Build the pure POSIX ``sh`` one-liner for the ``PreCompact`` hook.

    - Zero Python startup; zero transcript reads/writes; fail-open (``exit 0``).
    - Appends one bounded JSONL line to ``WIDGET_HOME/.compact_marks.jsonl``
      under ``umask 077`` (capped at 200 lines).
    - ``CLAUDE_CONFIG_DIR`` unset, blank, ``~/.claude`` or ``~/.claude/`` (or the
      same with the home folder written out) is the default profile, by
      :func:`accounts.is_default_profile_dir`'s rule (:func:`accounts.default_profile_sh`),
      and is written to the mark as ``""``. Any other profile is written as
      :data:`MARK_PINNED` with its slot number in ``slot`` (:func:`_mark_profile_sh`):
      a mark never holds a path.
    - When ``.compact_armed.json`` has ``"armed": true`` and the session is on the
      default profile (follower) and not under ``claude -p``, prints concise
      compaction-summary instructions to stdout.
    - When ``CLAUDE_CONFIG_DIR`` matches a slot in ``pinned_warn_slots``, prints
      a one-line advisory to stdout (silent under ``claude -p``).
    """
    home = widget_home or default_widget_home()
    q_marks = shlex.quote(str(marks_file_path(home)))
    q_armed = shlex.quote(str(armed_file_path(home)))
    # Pure POSIX sh one-liner — no bashisms, no Python.
    return (
        "umask 077; "
        f"m={q_marks}; a={q_armed}; "
        'in=$(head -c 4096 2>/dev/null | tr "\\r\\n" "  " || true); '
        'sid=$(printf "%s" "$in" | sed -nE \'s/.*"session_id"[[:space:]]*:[[:space:]]*"([^"]*)".*/\\1/p\' | tr -d \'"\\\\\'); '
        'src=$(printf "%s" "$in" | sed -nE \'s/.*"trigger"[[:space:]]*:[[:space:]]*"([^"]*)".*/\\1/p\' | tr -d \'"\\\\\'); '
        '[ -z "$src" ] && src=$(printf "%s" "$in" | sed -nE \'s/.*"source"[[:space:]]*:[[:space:]]*"([^"]*)".*/\\1/p\' | tr -d \'"\\\\\'); '
        '[ -z "$src" ] && src=compact; '
        'cfg=$(printf "%s" "${CLAUDE_CONFIG_DIR:-}" | tr -d \'"\\\\\\r\\n\'); '
        + default_profile_sh("cfg")
        + _mark_profile_sh()
        + 'ts=$(date +%s 2>/dev/null || echo 0); '
        'mkdir -p "$(dirname "$m")" 2>/dev/null || true; '
        'printf \'{"ts":%s,"event":"PreCompact","source":"%s","session_id":"%s","config_dir":"%s","slot":"%s"}\\n\' "$ts" "$src" "$sid" "$mc" "$ms" >> "$m" 2>/dev/null || true; '
        f'tail -n {MAX_MARKS_LINES} "$m" > "$m.tmp.$$" 2>/dev/null && mv -f "$m.tmp.$$" "$m" 2>/dev/null || rm -f "$m.tmp.$$" 2>/dev/null; '
        'p=0; '
        'case "${CLAUDE_CODE_PRINT:-}:${CLAUDE_CODE_ENTRYPOINT:-}" in 1:*|*:print|*:sdk-cli) p=1 ;; esac; '
        'if [ "$p" = 0 ]; then '
        '  pa=$(ps -o args= -p "$PPID" 2>/dev/null || true); '
        '  case " $pa " in *" -p "*|*" --print "*) p=1 ;; esac; '
        'fi; '
        'if [ "$p" = 0 ] && [ -r "$a" ]; then '
        '  if [ -z "$cfg" ]; then '
        '    if grep -q \'"armed"[[:space:]]*:[[:space:]]*true\' "$a" 2>/dev/null; then '
        '      printf "%s\\n" "Belkins: preserve key decisions, current state of the tree, and exact next step in the compaction summary so a clean handoff or resume needs no rework."; '
        '    fi; '
        '  else '
        '    slot=$(printf "%s" "$cfg" | sed -nE \'s|.*/sessions/([0-9]+)-[^/]*/*$|\\1|p\'); '
        '    if [ -n "$slot" ]; then '
        '      pw=$(tr "\\r\\n" "  " < "$a" 2>/dev/null | sed -nE \'s/.*"pinned_warn_slots"[[:space:]]*:[[:space:]]*\\[([^]]*)\\].*/\\1/p\'); '
        '      case ",$(printf "%s" "$pw" | tr -d " ")," in *",$slot,"*) '
        '        printf "Belkins: slot #%s nearing limit — finish or run /handoff\\n" "$slot" ;; '
        '      esac; '
        '    fi; '
        '  fi; '
        'fi; '
        f"exit 0 {PRECOMPACT_MARKER}"
    )


def build_sessionstart_command(widget_home: Path | None = None) -> str:
    """Build the pure POSIX ``sh`` one-liner for ``SessionStart`` (matcher ``'compact'``)."""
    home = widget_home or default_widget_home()
    q_marks = shlex.quote(str(marks_file_path(home)))
    return (
        "umask 077; "
        f"m={q_marks}; "
        'in=$(head -c 4096 2>/dev/null | tr "\\r\\n" "  " || true); '
        'sid=$(printf "%s" "$in" | sed -nE \'s/.*"session_id"[[:space:]]*:[[:space:]]*"([^"]*)".*/\\1/p\' | tr -d \'"\\\\\'); '
        'src=$(printf "%s" "$in" | sed -nE \'s/.*"source"[[:space:]]*:[[:space:]]*"([^"]*)".*/\\1/p\' | tr -d \'"\\\\\'); '
        '[ -z "$src" ] && src=compact; '
        'cfg=$(printf "%s" "${CLAUDE_CONFIG_DIR:-}" | tr -d \'"\\\\\\r\\n\'); '
        + default_profile_sh("cfg")
        + _mark_profile_sh()
        + 'ts=$(date +%s 2>/dev/null || echo 0); '
        'mkdir -p "$(dirname "$m")" 2>/dev/null || true; '
        'printf \'{"ts":%s,"event":"SessionStart","source":"%s","session_id":"%s","config_dir":"%s","slot":"%s"}\\n\' "$ts" "$src" "$sid" "$mc" "$ms" >> "$m" 2>/dev/null || true; '
        f'tail -n {MAX_MARKS_LINES} "$m" > "$m.tmp.$$" 2>/dev/null && mv -f "$m.tmp.$$" "$m" 2>/dev/null || rm -f "$m.tmp.$$" 2>/dev/null; '
        f"exit 0 {SESSIONSTART_MARKER}"
    )


def _is_belkins_hook_entry(entry: Any) -> bool:
    if not isinstance(entry, dict):
        return False
    cmd = entry.get("command")
    return isinstance(cmd, str) and HOOK_MARKER_PREFIX in cmd


def _group_contains_belkins_hook(group: Any) -> bool:
    if not isinstance(group, dict):
        return False
    inner = group.get("hooks")
    if isinstance(inner, list):
        return any(_is_belkins_hook_entry(item) for item in inner)
    return _is_belkins_hook_entry(group)


def _belkins_commands(groups: list[Any]) -> list[str]:
    """Every command of ours under one event, in either layout (a group holding
    ``hooks``, or a bare entry)."""
    out: list[str] = []
    for group in groups:
        if not isinstance(group, dict):
            continue
        inner = group.get("hooks")
        items = inner if isinstance(inner, list) else [group]
        out.extend(item["command"] for item in items if _is_belkins_hook_entry(item))
    return out


def _strip_belkins_hooks(data: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """Return a deep-copied dict with all Belkins compact hooks removed, plus ``removed`` flag."""
    cloned = json.loads(json.dumps(data))
    hooks_obj = cloned.get("hooks")
    if not isinstance(hooks_obj, dict):
        return cloned, False

    removed = False
    for event_name in list(hooks_obj.keys()):
        groups = hooks_obj.get(event_name)
        if not isinstance(groups, list):
            continue
        # Per event, not per file: an event emptied by stripping OUR hook goes, while a
        # user's own empty list under another event is the user's and stays.
        event_removed = False
        new_groups: list[Any] = []
        for group in groups:
            if not isinstance(group, dict):
                new_groups.append(group)
                continue
            if _is_belkins_hook_entry(group):
                event_removed = True
                continue
            inner = group.get("hooks")
            if isinstance(inner, list):
                filtered = [item for item in inner if not _is_belkins_hook_entry(item)]
                if len(filtered) != len(inner):
                    event_removed = True
                if filtered:
                    g_copy = dict(group)
                    g_copy["hooks"] = filtered
                    new_groups.append(g_copy)
                elif len(filtered) == len(inner):
                    # Preserve pre-existing empty user hook group untouched.
                    new_groups.append(group)
            else:
                new_groups.append(group)
        removed = removed or event_removed
        if new_groups:
            hooks_obj[event_name] = new_groups
        elif event_removed:
            hooks_obj.pop(event_name, None)

    if removed and not hooks_obj:
        cloned.pop("hooks", None)
    return cloned, removed


def hooks_status(
    settings_path: Path | None = None,
    *,
    widget_home: Path | None = None,
) -> dict[str, Any]:
    """Inspect *settings_path* with zero subprocesses and report installed Belkins hooks.

    ``installed`` is true for any text of ours, this build's or an earlier one:
    an earlier hook still writes marks. ``older`` says that at least one of ours
    is not the text this build writes (an earlier build's, which read the
    default profile only from an empty ``CLAUDE_CONFIG_DIR``, or wrote a pinned
    profile's path into the mark); ``bswap hooks on``
    replaces it and ``off`` removes either. ``current`` is installed and not older.
    """
    s_path = settings_path or default_settings_path()
    home = widget_home or default_widget_home()
    events: list[str] = []
    older = False
    if s_path.is_file():
        try:
            raw = json.loads(s_path.read_text(encoding="utf-8"))
        except Exception:
            raw = None
        if isinstance(raw, dict):
            hooks_obj = raw.get("hooks")
            if isinstance(hooks_obj, dict):
                desired = _desired_hook_groups(home)
                for event_name in ("PreCompact", "SessionStart"):
                    groups = hooks_obj.get(event_name)
                    if isinstance(groups, list) and any(
                        _group_contains_belkins_hook(g) for g in groups
                    ):
                        events.append(event_name)
                        want = desired[event_name]["hooks"][0]["command"]
                        older = older or any(cmd != want for cmd in _belkins_commands(groups))
    installed = "PreCompact" in events and "SessionStart" in events
    return {
        "installed": installed,
        "older": older,
        "current": installed and not older,
        "events": events,
        "marks_path": str(marks_file_path(home)),
        "armed_path": str(armed_file_path(home)),
        "settings_path": str(s_path),
    }


def _desired_hook_groups(widget_home: Path | None = None) -> dict[str, dict[str, Any]]:
    return {
        "PreCompact": {
            "matcher": "",
            "hooks": [
                {
                    "type": "command",
                    "command": build_precompact_command(widget_home),
                }
            ],
        },
        "SessionStart": {
            "matcher": "compact",
            "hooks": [
                {
                    "type": "command",
                    "command": build_sessionstart_command(widget_home),
                }
            ],
        },
    }


_LOCK_WAIT_S = 5.0
_WRITE_ATTEMPTS = 3


def _settings_target(path: Path) -> Path:
    """The file an edit of *path* must land on: the link's target when *path* is a symlink.

    ``os.replace`` on a symlink swaps the link itself for a regular file, cutting a
    dotfiles-managed ``settings.json`` off from its source; writing the target keeps the
    link. A link to nothing (dangling, or a loop) is refused rather than guessed at.
    """
    if not path.is_symlink():
        return path
    target = Path(os.path.realpath(path))
    if not target.is_file():
        raise ValueError(f"{path.name} is a link to a missing file; nothing was written")
    return target


def _read_bytes_or_none(path: Path) -> bytes | None:
    """The file's bytes, or ``None`` when there is no file (a fresh install)."""
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


@contextlib.contextmanager
def _settings_lock(path: Path, *, wait_s: float | None = None) -> Iterator[None]:
    """Hold an exclusive lock beside *path* so two ``bswap hooks`` runs never interleave.

    Claude Code does not take this lock; the re-read before each write is what protects
    its writes. Bounded: after *wait_s* the edit is refused instead of hanging.
    """
    lock_path = path.with_name(f".{path.name}.belkins.lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lock_path), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        deadline = time.monotonic() + max(0.0, _LOCK_WAIT_S if wait_s is None else wait_s)
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise ValueError(
                        f"{path.name} is being edited by another bswap; nothing was written"
                    ) from None
                time.sleep(0.05)
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _edit_settings(
    s_path: Path,
    plan: Callable[[bytes | None, Path], tuple[bytes, int] | None],
) -> bool:
    """Read-modify-write *s_path* safely; ``True`` when it was written.

    *plan(current_bytes, target)* returns ``(new_bytes, mode)`` or ``None`` for no change.
    Under the lock, the target is re-read right before the write: when its bytes moved
    since *plan* saw them (Claude Code wrote it meanwhile), the plan runs again on the new
    bytes, so that write is kept. After :data:`_WRITE_ATTEMPTS` moving reads, nothing is
    written and the edit is refused.
    """
    with _settings_lock(s_path):
        for _attempt in range(_WRITE_ATTEMPTS):
            target = _settings_target(s_path)
            before = _read_bytes_or_none(target)
            planned = plan(before, target)
            if planned is None:
                return False
            new_bytes, mode = planned
            if _read_bytes_or_none(target) != before:
                continue
            _atomic_write_bytes(target, new_bytes, mode=mode)
            return True
    raise ValueError(f"{s_path.name} kept changing while bswap edited it; nothing was written")


def _parse_settings(raw: bytes, s_path: Path) -> dict[str, Any]:
    try:
        data = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise ValueError(f"Cannot parse {s_path.name}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in {s_path.name}")
    return data


def _file_mode(path: Path) -> int:
    try:
        return path.stat().st_mode & 0o777
    except OSError:
        return 0o600


def install_hooks(
    settings_path: Path | None = None,
    *,
    widget_home: Path | None = None,
) -> dict[str, Any]:
    """Atomically install Belkins ``PreCompact`` & ``SessionStart`` hooks into *settings_path*.

    Creates a ``0o600`` backup of *settings_path* before first edit. Idempotent:
    re-running when already installed with identical commands is a no-op. A symlinked
    *settings_path* stays a symlink (the edit lands on its target); an unparseable one
    is refused untouched, with no backup written.
    """
    s_path = settings_path or default_settings_path()
    home = widget_home or default_widget_home()
    bak_path = backup_settings_path(s_path)
    desired = _desired_hook_groups(home)

    def plan(orig_bytes: bytes | None, target: Path) -> tuple[bytes, int] | None:
        data = _parse_settings(orig_bytes, s_path) if orig_bytes is not None else {}
        orig_mode = _file_mode(target) if orig_bytes is not None else 0o600
        stripped, already_had_belkins = _strip_belkins_hooks(data)

        merged = json.loads(json.dumps(stripped))
        hooks_obj = merged.get("hooks")
        if not isinstance(hooks_obj, dict):
            hooks_obj = {}
            merged["hooks"] = hooks_obj
        for event_name, group in desired.items():
            existing_groups = hooks_obj.get(event_name)
            if not isinstance(existing_groups, list):
                existing_groups = []
            existing_groups.append(group)
            hooks_obj[event_name] = existing_groups

        if already_had_belkins and merged == data:
            return None
        # Save backup before first edit (only when transitioning from uninstalled -> installed).
        if orig_bytes is not None and not already_had_belkins:
            _atomic_write_bytes(bak_path, orig_bytes, mode=0o600)
        rendered = (json.dumps(merged, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        return rendered, orig_mode

    changed = _edit_settings(s_path, plan)
    status = hooks_status(s_path, widget_home=home)
    status["changed"] = changed
    status["backup_path"] = str(bak_path) if bak_path.is_file() else None
    return status


def uninstall_hooks(
    settings_path: Path | None = None,
    *,
    widget_home: Path | None = None,
) -> dict[str, Any]:
    """Remove Belkins compact hooks cleanly, restoring exact original bytes when unchanged."""
    s_path = settings_path or default_settings_path()
    home = widget_home or default_widget_home()
    bak_path = backup_settings_path(s_path)

    if not s_path.is_file():
        status = hooks_status(s_path, widget_home=home)
        status["changed"] = False
        status["restored_exact"] = False
        return status

    restored: list[bool] = [False]

    def plan(cur_bytes: bytes | None, target: Path) -> tuple[bytes, int] | None:
        restored[0] = False
        if cur_bytes is None:
            return None
        cur_mode = _file_mode(target)
        cur_data = _parse_settings(cur_bytes, s_path)
        stripped, removed = _strip_belkins_hooks(cur_data)
        if not removed:
            return None
        if bak_path.is_file():
            try:
                bak_bytes = bak_path.read_bytes()
                bak_data = json.loads(bak_bytes.decode("utf-8"))
                if isinstance(bak_data, dict):
                    bak_without_empty_hooks = (
                        {k: v for k, v in bak_data.items() if k != "hooks"}
                        if bak_data.get("hooks") == {}
                        else bak_data
                    )
                    if stripped == bak_data or stripped == bak_without_empty_hooks:
                        restored[0] = True
                        return bak_bytes, cur_mode
            except Exception:
                restored[0] = False
        rendered = (json.dumps(stripped, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        return rendered, cur_mode

    changed = _edit_settings(s_path, plan)
    status = hooks_status(s_path, widget_home=home)
    status["changed"] = changed
    status["restored_exact"] = bool(changed and restored[0])
    return status
