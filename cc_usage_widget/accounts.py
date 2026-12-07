"""Thin adapter over ``claude_swap`` - accounts, quota windows, autoswitch.

This module implements :class:`~cc_usage_widget.contracts.AccountSource`
(SPEC 3.1). Its whole job is **translation**: it maps claude-swap's shapes onto
our :class:`~cc_usage_widget.contracts.AccountRow` and forwards actions back.
It deliberately contains no account, usage, or autoswitch *logic* of its own:

===========================  =================================================
account list / active slot   ``switcher.accounts_snapshot()`` via
                             ``claude_swap.snapshot_source.SnapshotSource``
per-window percentages       ``UsageEntry.last_good`` - the same dict
                             ``oauth.build_usage_result`` produced
reset strings                ``claude_swap.oauth.fresh_reset_strings``
reset-passed check           ``claude_swap.oauth.window_reset_passed`` (1.3+)
autoswitch                   ``claude_swap.autoswitch.AutoSwitchEngine``
autoswitch policy            ``claude_swap.settings.load_settings``
switching                    ``switcher.switch_to``
===========================  =================================================

Why ``SnapshotSource`` and not the usage API
--------------------------------------------

``SnapshotSource.take()`` runs exactly the pass ``cswap list`` runs; claude-swap's
usage **store** decides whether any account is even eligible for a network fetch
(``SERVE_TTL_S`` = 180 s, plus per-account poll plans and backoff). So calling it
on our 60 s UI tick adds **no API cadence of our own** - it is the paced read
path (SPEC 3.1, SPEC 3.5). While our autoswitch engine is running it already
collects on its own schedule, so the display read drops to ``store_only=True``
(no network eligibility at all) - the same rule upstream's menu bar uses.

One source of truth for the toggle
----------------------------------

Autoswitch *policy* (threshold, interval, cooldown, hysteresis, strategy,
model) is read from claude-swap's ``settings.json`` on every engine (re)build,
so ``cswap config set autoswitch.*`` takes effect without restarting us. The
on/off flag itself has no upstream spec, so it is persisted as
``autoswitch.enabled`` **inside claude-swap's own settings.json** - the same
file and section ``cswap config`` writes, whose reader preserves unknown keys
across a round trip. Our ``settings.json``'s ``autoswitch_enabled`` is only a
first-run default and the fallback when that key is absent.

Failure policy
--------------

Every ``claude_swap`` call is wrapped. An upstream rename, a locked Keychain, a
corrupt state file - anything - degrades to "accounts unavailable"
(:data:`ACCOUNTS_UNAVAILABLE`, with :attr:`SwapAccountSource.last_error` naming
the cause) and never propagates into the widget. A previously good snapshot is
kept and re-rendered rather than blanked.

Threading
---------

Every method here may block (file locks, Keychain subprocesses, network) and so
must be called from the background worker, never the AppKit main thread
(SPEC 2.3). The rows it returns are frozen dataclasses, which is what makes
handing them to the main thread safe. Two concurrent refreshes are collapsed by
an in-flight guard instead of queueing behind each other.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import importlib
import io
import json
import logging
import math
import os
import re
import stat
import sys
import tempfile
import threading
import time
from collections import deque
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Final

from .contracts import (
    ALERT_ACCOUNT_CHOICE,
    ALERT_ACCOUNT_QUARANTINED,
    ALERT_ALL_EXHAUSTED,
    ALERT_ERROR,
    ALERT_EXTERNAL_SWITCH,
    ALERT_GHOST_FLIP,
    ALERT_NO_TARGET,
    ALERT_UNMANAGED_LOGIN,
    FETCH_FAILING_MIN_FAILURES,
    GHOST_FLIP_FIGHT_COUNT,
    GHOST_FLIP_WINDOW_SECONDS,
    AccountRow,
    Pct,
    WIDGET_HOME,
    normalize_settings,
)

__all__ = [
    "LOGGER",
    "ACCOUNTS_UNAVAILABLE",
    "AUTOSWITCH_SECTION",
    "AUTOSWITCH_ENABLED_KEY",
    "FETCH_FAILING_KIND",
    "AccountMonitor",
    "DEFAULT_PINNED_ADMISSION_MAX_PCT",
    "DEFAULT_PINNED_ADMISSION_MIN_ETA_MIN",
    "SwapAccountSource",
    "create_account_source",
    "fleet_exhausted_scoped_models",
    "fleet_has_fable_accounts",
    "harvest_best_slot",
    "pinned_admission_rejection",
    "read_account_priorities",
    "read_autoswitch_strategy",
    "record_cli_switch_marker",
    "row_has_fable_quota",
    "row_lacks_fable_quota",
    "set_account_priority",
    "set_autoswitch_strategy",
    "slot_is_pinned_admissible",
    "supported_autoswitch_strategies",
]

LOGGER: Final[logging.Logger] = logging.getLogger("cc_usage_widget.accounts")
"""Module logger. Callers may hand a different one to the constructor."""

ACCOUNTS_UNAVAILABLE: Final[str] = "accounts unavailable"
"""Exact menu text when claude-swap cannot be read at all. Defined here so the
adapter and ``app.py`` cannot disagree about the wording."""

ENGINE_UNAVAILABLE_PREFIX: Final[str] = "autoswitch engine unavailable: "
"""Prefix of the alert this adapter raises when the engine will not construct.

Ours, not upstream's — so a later successful construction can retract exactly
that alert without touching an ``error`` verdict the engine itself emitted."""

AUTOSWITCH_SECTION: Final[str] = "autoswitch"
"""Section of claude-swap's ``settings.json`` that holds autoswitch keys."""

AUTOSWITCH_ENABLED_KEY: Final[str] = "enabled"
"""Our on/off key inside that section - ``autoswitch.enabled``. Upstream has no
spec for it, so ``cswap config set`` will not accept it by name; upstream's
reader does preserve it verbatim across its own writes, which is what makes the
file a safe shared home for the flag."""

_ROWS_MAX_AGE_S: Final[float] = 45.0
"""How old a cached snapshot may be before :meth:`SwapAccountSource.rows`
refreshes on its own. Below the 60 s UI tick, so a caller that only ever calls
``rows()`` still gets fresh data, while ``refresh()`` + ``rows()`` in one tick
costs exactly one snapshot pass."""

_MIN_TAKE_INTERVAL_S: Final[float] = 5.0
"""Floor between unforced snapshot passes. Not a network guard (the store owns
that) - it stops a chatty caller from re-hitting the Keychain."""

_TICK_DELAY_FLOOR_S: Final[float] = 15.0
"""Lower clamp on the autoswitch re-evaluation delay; matches the floor
``autoswitch.intervalSeconds`` itself allows."""

_TICK_DELAY_CEILING_S: Final[float] = 3600.0
"""Upper clamp on the autoswitch re-evaluation delay."""

_BACKEND_RETRY_S: Final[float] = 60.0
"""Wait before retrying a failed ``claude_swap`` import/construction, so a
transient failure is not permanent and a hard failure is not a hot loop."""

_EVENT_LOG_LIMIT: Final[int] = 20
"""How many recent autoswitch event lines :meth:`SwapAccountSource.recent_events`
keeps."""

_NO_TARGET_REASONS: Final[frozenset[str]] = frozenset(
    {"no-viable-target", "no-candidates", "no-verified-target"}
)
"""``NoSwitchEvent.reason`` values that are a STANDING problem, not a shrug.

Every other reason ("below-threshold", "cooldown", "active-idle", ...) means the
engine looked and had nothing to do. These mean it wanted to move and could not
(including claude-swap 1.3+ ``no-verified-target`` blind/rate-limited failover)
- the state behind tonight's ``main 100% ⛔ exhausted`` sitting silent, since a
plain ``no-switch`` also CLEARS whatever alert was standing."""

_ANY_SLOT: Final[str] = "*"
"""``_expect_active`` value meaning "we switched, target slot unknown".

Set when a manual switch names an alias claude-swap owns and we cannot map back
to a number. It suppresses the external-switch verdict for exactly one pass -
mislabelling our own click as a rival actor would be a lie, and the click is
already in the log two lines up."""

_QUIET_EVENT_KINDS: Final[frozenset[str]] = frozenset({"poll", "sleep"})
"""Event kinds kept out of :meth:`SwapAccountSource.recent_events`.

They carry no verdict and the engine emits one of them on nearly every tick, so
including them would push every real line out of the 20-slot deque within ~20
minutes - i.e. the "Recent switches" menu block would show no switches. They are
still DEBUG-logged, which is where a cadence question is answered."""

_TIMESTAMP_TAIL_RE: Final[re.Pattern[str]] = re.compile(
    r"(\d{4}-\d{2}-\d{2})T[\d:.]+Z?"
)
"""Matches an ISO instant and keeps only its date - see :func:`_episode_key`."""

_TESTED_CLAUDE_SWAP_PREFIX: Final[tuple[str, ...]] = (
    "0.26.",
    "0.27.",
    "0.28.",
    "0.29.",
    "0.30.",
    "1.0.",
    "1.1.",
    "1.2.",
    "1.3.",
    "1.4.",
    "1.5.",
)
"""claude-swap versions this adapter's upstream symbol reach-ins were verified
against (tests/test_ops.py contract; 0.26.0..1.5.x; 1.4.0 checked on 5 December 2026,
and 1.5.0 on 6 December 2026 with the whole suite in a throwaway environment).
A mismatch WARNS (never refuses): the failure policy already degrades gracefully, this
just makes the degradation datable."""

FETCH_FAILING_KIND: Final[str] = "fetch-failing"
"""Sentinel kind (:meth:`SwapAccountSource.sentinel_kinds`) for a slot whose
usage polls keep being refused with a 4xx other than 401/429, an org-level
OAuth refusal (``oauth_not_allowed_for_organization``), or a standing TLS
certificate failure (``tls-cert``). OURS, not an upstream sentinel key:
claude-swap records the failure (``last_error``, ``consecutive_failures``) but
names no state for it, so slot 6 rendered ``5h 88% · 7d 0%`` for twelve days of
HTTP 403 with no cause (2026-09-25)."""

_HTTP_ERROR_RE: Final[re.Pattern[str]] = re.compile(r"^http-(\d{3})\b")
"""claude-swap's ``UsageEntry.last_error`` for an HTTP failure: ``http-403``,
``http-429, retry-after 3600s (...)``. Anything else (``network``,
``timeout``) is not an answer from the account."""

_ORG_OAUTH_DISALLOWED_ERROR: Final[str] = "oauth_not_allowed_for_organization"
"""claude-swap v1.1+ (#424) distinct ``last_error`` code for org-blocked 403s."""

_TLS_CERT_ERROR: Final[str] = "tls-cert"
"""claude-swap v1.1+ (#407) distinct ``last_error`` code for TLS CA failures."""

_DEFAULT_AUTOSWITCH_STRATEGIES: Final[tuple[str, ...]] = ("best", "consume-first")
"""Fallback strategy allowlist when ``claude_swap`` is v0.28 or absent."""

_KNOWN_V12_STRATEGIES: Final[tuple[str, ...]] = (
    "best",
    "weekly-first",
    "consume-first",
    "priority-consume-first",
)
"""Known upstream autoswitch strategies through claude-swap v1.2+."""

ACCOUNT_PRIORITY_MIN: Final[int] = 0
ACCOUNT_PRIORITY_MAX: Final[int] = 1000

_SETTINGS_LOCAL_FILENAME: Final[str] = "settings.local.json"
"""Optional local overlay file beside ``settings.json`` (claude-swap 1.3+, #494)."""

_FileStamp = tuple[int, int, int]
"""``(st_ino, st_mtime_ns, st_size)`` file-change key (claude-swap #503)."""


def _file_stat_key(path: Path | None) -> _FileStamp | None:
    """Return ``(st_ino, st_mtime_ns, st_size)`` for *path*, or ``None`` if absent."""
    if path is None:
        return None
    try:
        st = path.stat()
    except OSError:
        return None
    return (int(st.st_ino), int(st.st_mtime_ns), int(st.st_size))


def _local_settings_path(settings_file: Path | None) -> Path | None:
    """Sibling ``settings.local.json`` beside *settings_file*, or ``None``."""
    if settings_file is None:
        return None
    return settings_file.with_name(_SETTINGS_LOCAL_FILENAME)


def _settings_stat_key(
    settings_file: Path | None,
) -> tuple[_FileStamp | None, _FileStamp | None]:
    """Combined ``(ino, mtime_ns, size)`` stamp for ``settings.json`` and
    ``settings.local.json`` so an edit to either invalidates cached state."""
    return (
        _file_stat_key(settings_file),
        _file_stat_key(_local_settings_path(settings_file)),
    )

_COLD_BACKOFF_MIN_AGE_S: Final[float] = 86400.0
"""How long without a good fetch turns upstream's 429 backoff into a standing
refusal on its own (:func:`_cold_backoff_code`). The backoff lasts an hour and
follows every four 403s, so a slot that has not fetched for a DAY is not being
throttled back to health; a fresh process that starts inside the backoff hour
has no 403 of its own to remember (2026-09-25 slot 6: ``http-429``, 803
failures, last good fetch Sep 12)."""

LOGIN_FIGHT_MARK: Final[str] = "login fight:"
"""The words that set the standing login-fight line apart from a per-flip
ghost line; both carry :data:`ALERT_GHOST_FLIP`. The title badges the fight
and not a single benign flip (``app.CCUsageWidgetApp._title_alert_kind``)."""

_SWAP_LOG_NAME: Final[str] = "claude-swap.log"
"""claude-swap's own log inside ``backup_dir`` (``logging_config``), where every
real ``cswap`` switch writes ``Switched from account X to Y``."""

_SWAP_LOG_TAIL_BYTES: Final[int] = 64 * 1024
"""How much of claude-swap.log the flip classifier reads - the tail only."""

_SWAP_LOG_SLACK_S: Final[float] = 15.0
"""Clock slack around the inter-pass interval when matching a switch line."""

_SWAP_LOG_SWITCH_RE: Final[re.Pattern[str]] = re.compile(
    r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),\d+ - \w+ - "
    r"Switched from account (\d+) to (\d+)\s*$",
    re.MULTILINE,
)
"""A ``%(asctime)s - %(levelname)s - %(message)s`` switch line (local time)."""

_CLI_SWITCH_MARKER_NAME: Final[str] = ".bswap_switch_marker"
_CLI_SWITCH_MARKER_MAX_AGE_S: Final[float] = 60.0


def record_cli_switch_marker(backup_dir: Path | None, target: str = "*") -> None:
    """Stamp a short-lived marker in *backup_dir* so the running widget treats
    an intentional ``bswap`` CLI switch as operator-owned instead of raising
    :data:`ALERT_EXTERNAL_SWITCH`. Best-effort; never raises."""
    if backup_dir is None:
        return
    import os

    try:
        root = Path(backup_dir)
        if not root.is_dir():
            return
        marker = root / _CLI_SWITCH_MARKER_NAME
        tmp = root / f".{_CLI_SWITCH_MARKER_NAME}.{os.getpid()}.tmp"
        payload = json.dumps({"ts": time.time(), "target": str(target or "*")}).encode("utf-8")
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, payload)
        finally:
            os.close(fd)
        os.replace(tmp, marker)
    except Exception:
        return


def _hours_until_reset_label(label: str | None, now_epoch: float) -> float | None:
    """Best-effort hours until a window reset label (ISO, ``HH:MM``, ``Tom HH:MM``,
    ``Mon HH:MM``, or ``Mon D HH:MM``)."""
    if not label or not isinstance(label, str):
        return None
    text = label.strip()
    if not text:
        return None
    iso_val = _iso_ts(text)
    if iso_val is not None:
        diff = (iso_val - now_epoch) / 3600.0
        return diff if diff > 0 else None
    try:
        from .resets import parse_reset_epoch

        parsed_epoch = parse_reset_epoch(text, now=now_epoch)
        if parsed_epoch is not None:
            diff = (parsed_epoch - now_epoch) / 3600.0
            return diff if diff > 0 else None
    except Exception:
        pass
    now_dt = dt.datetime.fromtimestamp(now_epoch)
    try:
        if len(text) == 5 and text[2] == ":":
            hh, mm = int(text[:2]), int(text[3:])
            cand = now_dt.replace(hour=hh, minute=mm, second=0, microsecond=0)
            if cand <= now_dt:
                cand += dt.timedelta(days=1)
            return (cand.timestamp() - now_epoch) / 3600.0
        parsed = dt.datetime.strptime(f"{now_dt.year} {text}", "%Y %b %d %H:%M")
        if parsed.timestamp() < now_epoch - 86400.0 * 180:
            parsed = parsed.replace(year=now_dt.year + 1)
        diff = (parsed.timestamp() - now_epoch) / 3600.0
        return diff if diff > 0 else None
    except ValueError:
        return None


def _row_window_expired(row: Any, window_key: str) -> bool:
    """True when *window_key* is listed in ``row.expired_windows``."""
    raw = getattr(row, "expired_windows", ()) or ()
    if not raw:
        return False
    target = str(window_key).strip().lower()
    for item in raw:
        if str(item).strip().lower() == target:
            return True
    return False


def _row_fable_pct(row: Any) -> float | None:
    """Return the ``Fable`` scoped utilization percentage for *row*, or ``None``."""
    for name, pct in getattr(row, "scoped_windows", ()) or ():
        if pct is not None and str(name).strip().lower().startswith("fable"):
            try:
                val = float(pct)
            except (TypeError, ValueError):
                continue
            if math.isfinite(val):
                return val
    return None


def _row_live_fable_pct(row: Any) -> float | None:
    """Return the live (non-expired) ``Fable`` utilization percentage, or ``None``."""
    for name, pct in getattr(row, "scoped_windows", ()) or ():
        if (
            pct is not None
            and str(name).strip().lower().startswith("fable")
            and not _row_window_expired(row, name)
        ):
            try:
                val = float(pct)
            except (TypeError, ValueError):
                continue
            if math.isfinite(val):
                return val
    return None


def _is_ultra_plan(plan_type: Any) -> bool:
    """True when *plan_type* identifies a Claude Ultra subscription."""
    return "ultra" in str(plan_type or "").strip().lower()


def row_has_fable_quota(row: Any) -> bool:
    """True when *row* reports an included ``Fable`` weekly allowance (or active Ultra plan)."""
    if bool(getattr(row, "plan_expired", False)):
        return False
    if _row_fable_pct(row) is not None:
        return True
    return _is_ultra_plan(getattr(row, "plan_type", None))


def row_lacks_fable_quota(row: Any) -> bool:
    """True when *row* is proven to lack an included ``Fable`` weekly allowance
    (e.g. a lapsed/expired plan, or a ``claude_team`` / ``claude_pro`` /
    ``claude_enterprise`` seat without a ``Fable`` scoped window, where Fable
    5.2 fails with ``requires usage credits`` and permanently latches running
    Claude Code sessions until restart).

    Active Ultra plans (weekly-only, ``five_hour=None``) are Fable-capable.
    Rows whose ``plan_type`` is unknown (e.g. minimal test stubs) return ``False``.
    """
    if bool(getattr(row, "plan_expired", False)):
        return True
    if row_has_fable_quota(row):
        return False
    plan = str(getattr(row, "plan_type", None) or "").strip().lower()
    if not plan:
        return False
    if _is_ultra_plan(plan):
        return False
    if not (plan.startswith("claude_max") or plan.startswith("max")):
        return True
    return (
        getattr(row, "five_hour_pct", None) is not None
        or getattr(row, "seven_day_pct", None) is not None
    )


def fleet_has_fable_accounts(
    rows: Iterable[Any], *, sentinels: Mapping[int, str] | None = None
) -> bool:
    """True when at least one switchable, non-disabled, non-sentinel, non-lapsed row has a Fable window."""
    smap = sentinels or {}
    for r in rows:
        if getattr(r, "slot", -1) < 0 or getattr(r, "disabled", False) or not getattr(r, "switchable", True):
            continue
        if bool(getattr(r, "plan_expired", False)):
            continue
        if getattr(r, "attention_note", "") or getattr(r, "slot", -1) in smap:
            continue
        if row_has_fable_quota(r):
            return True
    return False


def _row_weekly_reset_label(row: AccountRow) -> str | None:
    """Best live weekly reset label for *row*: non-expired 7-day reset, else Fable reset."""
    if row.seven_day_resets_at and not _row_window_expired(row, "seven_day"):
        return row.seven_day_resets_at
    for name, label in getattr(row, "scoped_resets_at", ()) or ():
        if (
            label
            and str(name).strip().lower().startswith("fable")
            and not _row_window_expired(row, name)
        ):
            return str(label)
    return None


def _usage_has_general_headroom(
    usage: Mapping[str, Any],
    wall_now: float,
    backend: Any | None = None,
) -> bool:
    """True when *usage* has non-exhausted ``5h``/``7d`` general-pool headroom."""
    rejected = usage.get("rejected")
    if isinstance(rejected, Mapping) and not _window_reset_passed(rejected, wall_now, backend):
        return False
    saw_general = False
    for key in ("five_hour", "seven_day"):
        win = usage.get(key)
        if not isinstance(win, Mapping):
            continue
        pct = win.get("pct")
        if isinstance(pct, bool) or not isinstance(pct, (int, float)):
            continue
        saw_general = True
        if _window_reset_passed(win, wall_now, backend):
            continue
        if float(pct) >= 100.0:
            return False
    return saw_general


def _usage_scoped_exhausted(
    usage: Mapping[str, Any],
    model_lower: str,
    wall_now: float,
    backend: Any | None = None,
) -> bool | None:
    """Return ``True`` if *usage* has live ``model_lower >= 100%``, ``False`` if
    present and not exhausted (expired or ``< 100%``), or ``None`` if absent."""
    scoped = usage.get("scoped")
    if not isinstance(scoped, (list, tuple)):
        return None
    saw_match = False
    live_exhausted = False
    for item in scoped:
        if not isinstance(item, Mapping):
            continue
        name = item.get("name")
        if not isinstance(name, str) or name.strip().lower() != model_lower:
            continue
        pct = item.get("pct")
        if isinstance(pct, bool) or not isinstance(pct, (int, float)):
            continue
        saw_match = True
        if _window_reset_passed(item, wall_now, backend):
            return False
        if float(pct) < 100.0:
            return False
        live_exhausted = True
    if not saw_match:
        return None
    return live_exhausted


def fleet_exhausted_scoped_models(
    rows: Iterable[AccountRow],
    *,
    models: Iterable[str] = ("all",),
    sentinels: Mapping[int, str] | None = None,
    require_fable_if_fleet_has_it: bool = True,
) -> tuple[str, ...]:
    """Return scoped model names (e.g. ``("Fable",)``) that are ``>= 100%``
    (non-expired) on every measured switchable seat while at least one candidate
    still has ``5h``/``7d`` general-pool headroom.

    When non-empty, callers watching ``models`` can safely drop those
    universally-exhausted scoped windows and rotate on ``5h``/``7d`` (Opus,
    Sonnet, Haiku) until any seat's scoped window resets.
    """
    row_list = list(rows)
    if len(row_list) < 2:
        return ()
    wanted = {str(m).strip().lower() for m in models if m and str(m).strip()}
    if not wanted:
        return ()
    match_all = "all" in wanted
    sentinel_map = sentinels or {}

    exclude_non_fable = require_fable_if_fleet_has_it and fleet_has_fable_accounts(
        row_list, sentinels=sentinel_map
    )

    active_row = next((r for r in row_list if r.is_active), None)
    candidates: list[AccountRow] = []
    for r in row_list:
        if r.slot < 0 or r.disabled or not r.switchable:
            continue
        if bool(getattr(r, "plan_expired", False)):
            continue
        if r.attention_note or r.slot in sentinel_map:
            continue
        if active_row is not None and r.slot == active_row.slot:
            continue
        if exclude_non_fable and row_lacks_fable_quota(r):
            continue
        candidates.append(r)

    if not candidates:
        return ()

    def _row_has_usage(r: AccountRow) -> bool:
        return (
            r.five_hour_pct is not None
            or r.seven_day_pct is not None
            or any(pct is not None for _n, pct in (r.scoped_windows or ()))
        )

    if not all(_row_has_usage(c) for c in candidates):
        return ()

    def _row_has_general_headroom(r: AccountRow) -> bool:
        if r.five_hour_pct is None and r.seven_day_pct is None:
            return False
        fh = 0.0 if _row_window_expired(r, "five_hour") else float(r.five_hour_pct or 0.0)
        sd = 0.0 if _row_window_expired(r, "seven_day") else float(r.seven_day_pct or 0.0)
        return fh < 100.0 and sd < 100.0

    if not any(_row_has_general_headroom(c) for c in candidates):
        return ()

    observed: dict[str, str] = {}
    scan_rows = [*candidates, active_row] if active_row is not None else list(candidates)
    for r in scan_rows:
        for name, pct in r.scoped_windows or ():
            if pct is None:
                continue
            low = str(name).strip().lower()
            if not low:
                continue
            if match_all or low in wanted:
                observed.setdefault(low, str(name).strip())

    if not observed:
        return ()

    def _row_scoped_exhausted(r: AccountRow, model_low: str) -> bool | None:
        saw = False
        for name, pct in r.scoped_windows or ():
            if pct is None or str(name).strip().lower() != model_low:
                continue
            saw = True
            if _row_window_expired(r, name):
                return False
            if float(pct) < 100.0:
                return False
        return True if saw else None

    exhausted: list[str] = []
    for low, display in observed.items():
        if not all(_row_scoped_exhausted(c, low) is True for c in candidates):
            continue
        if active_row is not None and _row_scoped_exhausted(active_row, low) is False:
            continue
        exhausted.append(display)
    return tuple(exhausted)


DEFAULT_PINNED_ADMISSION_MAX_PCT: Final[float] = 85.0
"""Default binding weekly/scoped ceiling (%) for launching a pinned session.

Pinned sessions cannot be moved by autoswitch after launch, so they require
a tighter admission floor than reactive default-login switching.
"""

DEFAULT_PINNED_ADMISSION_MIN_ETA_MIN: Final[float] = 45.0
"""Default minimum EWMA Fable burn ETA (minutes) for launching a pinned session."""


def _fmt_admission_pct(value: float) -> str:
    rounded = round(float(value), 1)
    if rounded == int(rounded):
        return f"{int(rounded)}%"
    return f"{rounded:.1f}%"


def pinned_admission_rejection(
    row: AccountRow | None,
    *,
    sentinels: Mapping[int, str] | None = None,
    fleet_rows: Iterable[AccountRow] | None = None,
    fable_guard: bool = True,
    max_pct: float = DEFAULT_PINNED_ADMISSION_MAX_PCT,
    max_5h_pct: float = 92.0,
    min_eta_min: float = DEFAULT_PINNED_ADMISSION_MIN_ETA_MIN,
    burn_eta_min: float | None = None,
    ignore_scoped: bool = False,
) -> str | None:
    """Return a concise rejection reason if *row* should not admit a pinned launch, else ``None``.

    Enforces:
    1. Basic seat health (present, enabled, switchable, non-expired plan, no sentinel/attention).
    2. Fable Guard (when enabled and the fleet carries Fable-capable seats).
    3. Binding live weekly/scoped window ``< max_pct`` (respecting ``expired_windows``
       and fleet-wide ``ignore_scoped`` fallback where ``7d`` becomes the binding window),
       plus live ``5h < max_5h_pct``.
    4. Known EWMA Fable burn ETA ``>= min_eta_min`` (skipped in ``ignore_scoped`` fallback).
    """
    if row is None:
        return "slot unavailable"
    if row.disabled:
        return "slot disabled"
    if not row.switchable:
        return "missing credentials/backup"
    if bool(getattr(row, "plan_expired", False)):
        return "plan expired"
    sentinel_map = sentinels or {}
    if row.slot in sentinel_map:
        return str(sentinel_map[row.slot] or "re-login needed")
    if row.attention_note:
        return str(row.attention_note)
    if fable_guard and row_lacks_fable_quota(row) and fleet_rows is not None:
        if fleet_has_fable_accounts(fleet_rows, sentinels=sentinel_map):
            return "no included Fable quota (Team/Pro)"

    ceiling = float(max_pct)
    fh_ceiling = float(max_5h_pct)
    fh = 0.0 if _row_window_expired(row, "five_hour") else float(row.five_hour_pct or 0.0)
    wk = 0.0 if _row_window_expired(row, "seven_day") else float(row.seven_day_pct or 0.0)

    if not ignore_scoped:
        worst_scoped_name = ""
        worst_scoped_pct = -1.0
        for name, pct in row.scoped_windows or ():
            if pct is None or _row_window_expired(row, name):
                continue
            val = float(pct)
            if val > worst_scoped_pct:
                worst_scoped_pct = val
                worst_scoped_name = str(name).strip() or "Scoped"
        if worst_scoped_pct >= ceiling:
            return (
                f"{worst_scoped_name} {_fmt_admission_pct(worst_scoped_pct)} "
                f">= {_fmt_admission_pct(ceiling)} admission ceiling"
            )

    if wk >= ceiling:
        return f"7d {_fmt_admission_pct(wk)} >= {_fmt_admission_pct(ceiling)} admission ceiling"
    if fh >= fh_ceiling:
        return f"5h {_fmt_admission_pct(fh)} >= {_fmt_admission_pct(fh_ceiling)} ceiling"

    if not ignore_scoped and burn_eta_min is not None:
        try:
            eta_val = float(burn_eta_min)
        except (TypeError, ValueError):
            eta_val = math.nan
        if math.isfinite(eta_val) and eta_val < float(min_eta_min):
            return f"ETA {eta_val:.0f}m < {float(min_eta_min):.0f}m minimum"

    return None


def slot_is_pinned_admissible(
    row: AccountRow | None,
    *,
    sentinels: Mapping[int, str] | None = None,
    fleet_rows: Iterable[AccountRow] | None = None,
    fable_guard: bool = True,
    max_pct: float = DEFAULT_PINNED_ADMISSION_MAX_PCT,
    max_5h_pct: float = 92.0,
    min_eta_min: float = DEFAULT_PINNED_ADMISSION_MIN_ETA_MIN,
    burn_eta_min: float | None = None,
    ignore_scoped: bool = False,
) -> bool:
    """Return True when *row* passes pinned launch admission checks."""
    return (
        pinned_admission_rejection(
            row,
            sentinels=sentinels,
            fleet_rows=fleet_rows,
            fable_guard=fable_guard,
            max_pct=max_pct,
            max_5h_pct=max_5h_pct,
            min_eta_min=min_eta_min,
            burn_eta_min=burn_eta_min,
            ignore_scoped=ignore_scoped,
        )
        is None
    )


def harvest_best_slot(
    rows: tuple[AccountRow, ...] | list[AccountRow],
    *,
    sentinels: Mapping[int, str] | None = None,
    identities: Mapping[int, tuple[str, str]] | None = None,
    prefer_org: str | None = None,
    models: tuple[str, ...] | list[str] = (),
    now: float | None = None,
    require_fable_if_fleet_has_it: bool = True,
    allow_scoped_fallback: bool = False,
) -> AccountRow | None:
    """Smart Perishable-Quota, Fable-Safe & Org-Aware Claude slot selector.

    1. Filters out disabled, unswitchable, sentinel-flagged, or attention-flagged slots.
    2. When *require_fable_if_fleet_has_it* is True and the fleet carries Fable-capable
       seats, excludes seats proven to lack a Fable allowance (e.g. ``claude_team``
       seats that require paid usage credits for Fable 5.2).
    3. Evaluates 5-hour, 7-day, AND per-model ``scoped_windows`` (e.g. ``Fable``) so
       exhausted model sub-quotas are never chosen, while ignoring windows in
       ``expired_windows`` whose reset instant already passed (claude-swap 1.3+).
       When *allow_scoped_fallback* is True and Pass 1 finds no eligible seat
       because every switchable seat is ``>= 100%`` on a scoped model window,
       Pass 2 re-evaluates on general-pool ``5h`` + ``7d`` headroom while still
       honoring Fable Guard, perishable urgency, and same-org affinity.
    4. Applies a Perishable-Quota Urgency bonus to seats with ``>= 15%`` remaining
       weekly capacity expiring within ``<= 48h`` ("Consume-Expiring-First").
    5. Applies a Same-Organization bonus when *prefer_org* matches a healthy candidate,
       preventing ``thinking_drop`` and 1-hour prompt-cache invalidation across orgs.
    """
    moment = time.time() if now is None else float(now)
    wanted_models = {m.strip().lower() for m in models if m and m.strip()}
    match_all = "all" in wanted_models
    sentinel_map = sentinels or {}
    id_map = identities or {}

    def _window_metrics(r: AccountRow, *, include_scoped: bool) -> tuple[float, float, bool]:
        has_usage = (
            r.five_hour_pct is not None
            or r.seven_day_pct is not None
            or (include_scoped and any(pct is not None for _n, pct in (r.scoped_windows or ())))
        )
        fh = 0.0 if _row_window_expired(r, "five_hour") else float(r.five_hour_pct or 0.0)
        wk = 0.0 if _row_window_expired(r, "seven_day") else float(r.seven_day_pct or 0.0)
        if include_scoped:
            for name, pct in r.scoped_windows or ():
                if pct is None or _row_window_expired(r, name):
                    continue
                val = float(pct)
                if not wanted_models or match_all or name.strip().lower() in wanted_models or val >= 99.0:
                    if val > wk:
                        wk = val
        return fh, wk, has_usage

    fable_fleet = require_fable_if_fleet_has_it and fleet_has_fable_accounts(
        rows, sentinels=sentinel_map
    )

    def _collect_eligible(*, include_scoped: bool) -> list[tuple[AccountRow, float, float, bool]]:
        found: list[tuple[AccountRow, float, float, bool]] = []
        for r in rows:
            if r.slot < 0 or r.disabled or not r.switchable:
                continue
            if bool(getattr(r, "plan_expired", False)):
                continue
            if r.attention_note or r.slot in sentinel_map:
                continue
            fh, wk, has_usage = _window_metrics(r, include_scoped=include_scoped)
            if fh >= 100.0 or wk >= 100.0:
                continue
            found.append((r, fh, wk, has_usage))
        if not found:
            return []
        if require_fable_if_fleet_has_it and (
            any(row_has_fable_quota(r) for r, _f, _w, _u in found) or fable_fleet
        ):
            found = [(r, fh, wk, u) for (r, fh, wk, u) in found if not row_lacks_fable_quota(r)]
        return found

    eligible = _collect_eligible(include_scoped=True)
    if not eligible and allow_scoped_fallback:
        eligible = _collect_eligible(include_scoped=False)
    if not eligible:
        return None

    measured = [item for item in eligible if item[3]]
    if measured:
        eligible = measured

    comfortable = [(r, fh, wk) for (r, fh, wk, _u) in eligible if fh < 95.0 and wk < 99.0]
    pool = comfortable if comfortable else [(r, fh, wk) for (r, fh, wk, _u) in eligible]

    best_row: AccountRow | None = None
    best_score: float = -1e9
    for r, fh, wk in pool:
        base_headroom = 100.0 - max(fh, wk * 0.85)
        perishable_bonus = 0.0
        hours_left = _hours_until_reset_label(_row_weekly_reset_label(r), moment)
        rem_wk = max(0.0, 100.0 - wk)
        if hours_left is not None and 0.0 < hours_left <= 48.0 and rem_wk >= 15.0 and fh < 80.0:
            perishable_bonus = min(35.0, (rem_wk / max(hours_left, 4.0)) * 2.5)

        same_org_bonus = 0.0
        if prefer_org and fh < 88.0 and wk < 95.0:
            ident = id_map.get(r.slot)
            if ident and ident[1] and ident[1] == prefer_org:
                same_org_bonus = 20.0

        score = base_headroom + perishable_bonus + same_org_bonus
        if score > best_score:
            best_score = score
            best_row = r
    return best_row


# ---------------------------------------------------------------------------
# Small pure helpers (no claude_swap involved)
# ---------------------------------------------------------------------------


def _as_mapping(settings: Any) -> Mapping[str, Any] | None:
    """Coerce whatever the caller passed as settings into a mapping.

    Accepts our ``state.SettingsStore`` (anything with ``as_dict()``), a plain
    mapping, or ``None``. Anything else is ignored rather than raising - a bad
    settings object must not stop the widget from listing accounts.
    """
    if settings is None:
        return None
    as_dict = getattr(settings, "as_dict", None)
    if callable(as_dict):
        try:
            value = as_dict()
        except Exception:  # pragma: no cover - defensive
            return None
        return value if isinstance(value, Mapping) else None
    return settings if isinstance(settings, Mapping) else None



def _stamp() -> str:
    """Local ``HH:MM`` for a forensic line.

    Local, not UTC: the operator reads these against the wall clock next to the
    menu bar. Upstream's own lines are UTC ISO instants, which is exactly why
    the all-exhausted line needed rewriting (SPEC 4.3 - show a time a human can
    act on, never a number they must convert).
    """
    return time.strftime("%H:%M")


_AGE_TAIL_RE: Final[re.Pattern[str]] = re.compile(r"\bread \d+m ago\b")
"""Matches the rolling minute-age counter in claude-swap 1.3+ blind-active
``NoSwitchEvent`` lines (``read 12m ago``) so repeat ticks dedupe cleanly."""


def _episode_key(line: str) -> str:
    """Jitter-free identity for a repeating engine event line.

    Engine event text carries an ISO reset instant whose sub-second part (and
    therefore sometimes its whole second, minute and hour) moves between
    emissions of the SAME episode, or (claude-swap 1.3+) a rolling ``read Nm
    ago`` counter on blind-active ticks. Collapse both so repeat detection is
    stable; a genuinely new episode almost always carries a different reset
    date, and the hourly re-WARN covers the rest.
    """
    return _AGE_TAIL_RE.sub("read <age> ago", _TIMESTAMP_TAIL_RE.sub(r"\1", line))


def _safe_int(value: Any, default: int = 0) -> int:
    """``int(value)`` or *default*. claude-swap slot numbers are strings."""
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def _pct(window: Any) -> Pct | None:
    """The 0-100 utilization of one usage window, or ``None`` if not reported.

    claude-swap stores the API's ``utilization`` verbatim under ``pct``, already
    0-100, so this is a range-preserving read and never a rescale.
    """
    if not isinstance(window, Mapping):
        return None
    raw = window.get("pct")
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    return float(raw)


def _window(usage: Mapping[str, Any] | None, key: str) -> Mapping[str, Any] | None:
    """One named window (``five_hour`` / ``seven_day``) out of a usage dict."""
    if not isinstance(usage, Mapping):
        return None
    window = usage.get(key)
    return window if isinstance(window, Mapping) else None


def _iso_ts(raw: Any) -> float | None:
    """POSIX time of a stored ISO ``resets_at``, parsed the way upstream's
    ``menubar._resets_at_ts`` parses it; ``None`` when missing or bad."""
    if not isinstance(raw, str) or not raw:
        return None
    try:
        return dt.datetime.fromisoformat(raw).timestamp()
    except (ValueError, OverflowError, OSError):
        return None


def _reset_passed(window: Any, now: float) -> bool:
    """Whether a usage window's stored reset instant is already behind us."""
    if not isinstance(window, Mapping):
        return False
    ts = _iso_ts(window.get("resets_at"))
    return ts is not None and ts <= now


def _window_reset_passed(
    window: Any, now: float, backend: Any | None = None
) -> bool:
    """Whether a usage window's stored reset instant has passed.

    Prefers upstream ``claude_swap.oauth.window_reset_passed(window, now)``
    (claude-swap 1.3+, #625), falling back to :func:`_reset_passed` on older
    releases or when ``claude_swap`` is unavailable.
    """
    if not isinstance(window, Mapping):
        return False
    checker = getattr(backend, "window_reset_passed", None) if backend is not None else None
    if callable(checker):
        try:
            arg = window if isinstance(window, dict) else dict(window)
            return bool(checker(arg, now))
        except Exception:
            pass
    return _reset_passed(window, now)


def _loads_settings_json(text: str) -> Any:
    """Parse a claude-swap settings file where an empty/touched file means ``{}``.

    Matches upstream ``claude_swap.settings`` (#494): creating an empty 0-byte
    ``settings.local.json`` (e.g. ``touch settings.local.json``) opts into the
    local overlay and must be accepted as an empty JSON object on read and write.
    """
    return json.loads(text.strip() or "{}")


def _normalize_error_token(raw_error: Any) -> str:
    """Leading error identifier from ``UsageEntry.last_error`` (lowercased)."""
    text = str(raw_error or "").strip().lower()
    if not text:
        return ""
    return re.split(r"[\s:,;]+", text, maxsplit=1)[0]


def _load_upstream_error_notes(backend: Any | None = None) -> dict[str, str]:
    """Collect upstream ``ERROR_NOTES`` mapping when exposed by ``claude_swap`` (v1.1+)."""
    notes: dict[str, str] = {}
    if backend is not None:
        raw = getattr(backend, "error_notes", None)
        if isinstance(raw, Mapping):
            for k, v in raw.items():
                if isinstance(k, str) and isinstance(v, str) and k and v:
                    notes[k] = v
    for mod_name in ("claude_swap.oauth", "claude_swap.usage_store", "claude_swap.switcher"):
        try:
            mod = importlib.import_module(mod_name)
        except Exception:
            continue
        raw = getattr(mod, "ERROR_NOTES", None)
        if isinstance(raw, Mapping):
            for k, v in raw.items():
                if isinstance(k, str) and isinstance(v, str) and k and v and k not in notes:
                    notes[k] = v
    return notes


def _fetch_failing_code(entry: Any) -> int | str | None:
    """Status/code of a standing usage-fetch refusal, or ``None``.

    Recognises:
    - Any HTTP 4xx other than 401 (credential problem upstream names itself)
      and 429 (throttling, which heals on its own), returning the integer code;
    - ``oauth_not_allowed_for_organization`` (claude-swap v1.1+, #424),
      treated as a standing ``403`` refusal;
    - ``tls-cert`` (claude-swap v1.1+, #407), returning ``"tls-cert"``.

    All require at least :data:`FETCH_FAILING_MIN_FAILURES` consecutive
    failures. A network error or a timeout says nothing about the account.
    """
    if entry is None:
        return None
    failures = getattr(entry, "consecutive_failures", 0)
    if isinstance(failures, bool) or not isinstance(failures, int):
        return None
    if failures < FETCH_FAILING_MIN_FAILURES:
        return None
    raw_error = str(getattr(entry, "last_error", None) or "").strip()
    if not raw_error:
        return None
    token = _normalize_error_token(raw_error)
    if token == _ORG_OAUTH_DISALLOWED_ERROR or raw_error.lower().startswith(
        _ORG_OAUTH_DISALLOWED_ERROR
    ):
        return 403
    if token == _TLS_CERT_ERROR or raw_error.lower().startswith(_TLS_CERT_ERROR):
        return _TLS_CERT_ERROR
    match = _HTTP_ERROR_RE.match(raw_error)
    if match is None:
        return None
    code = int(match.group(1))
    if not 400 <= code < 500 or code in (401, 429):
        return None
    return code


def _cold_backoff_code(entry: Any, now: float) -> int | None:
    """``429`` for a throttled slot that has not fetched for a day, or ``None``.

    Upstream's hourly 429 backoff on its own heals, so :func:`_fetch_failing_code`
    ignores it. But a 429 after at least :data:`FETCH_FAILING_MIN_FAILURES`
    consecutive failures with ``fetched_at`` over
    :data:`_COLD_BACKOFF_MIN_AGE_S` old is a refusal that has stood for days;
    without this a widget started inside the backoff hour showed live-looking
    figures for that slot until the next 403.
    """
    if entry is None:
        return None
    match = _HTTP_ERROR_RE.match(str(getattr(entry, "last_error", None) or ""))
    if match is None or int(match.group(1)) != 429:
        return None
    failures = getattr(entry, "consecutive_failures", 0)
    if isinstance(failures, bool) or not isinstance(failures, int):
        return None
    if failures < FETCH_FAILING_MIN_FAILURES:
        return None
    fetched = getattr(entry, "fetched_at", None)
    if isinstance(fetched, bool) or not isinstance(fetched, (int, float)):
        return None
    return 429 if now - float(fetched) >= _COLD_BACKOFF_MIN_AGE_S else None


def _spend(raw: Any) -> tuple[float, float, float, str] | None:
    """``(used, limit, pct, currency)`` from ``lastGood['spend']``, or ``None``.

    All four or nothing: a partial entry must never render as ``$0``.
    ``currency`` is passed through verbatim.
    """
    if not isinstance(raw, Mapping):
        return None
    numbers: list[float] = []
    for key in ("used", "limit", "pct"):
        value = raw.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        if not math.isfinite(float(value)):
            return None
        numbers.append(float(value))
    currency = raw.get("currency")
    if not isinstance(currency, str) or not currency:
        return None
    return numbers[0], numbers[1], numbers[2], currency


def _read_switch_lines(path: Path) -> tuple[tuple[float, str, str], ...]:
    """``(epoch, from, to)`` for every switch line in the log's tail.

    Raises on an unreadable file; the caller turns that into "cannot tell".
    """
    with path.open("rb") as handle:
        handle.seek(0, 2)
        size = handle.tell()
        start = max(0, size - _SWAP_LOG_TAIL_BYTES)
        handle.seek(start)
        text = handle.read().decode("utf-8", errors="replace")
    if start > 0:
        # The first line of the window is almost certainly cut in half.
        text = text.split("\n", 1)[1] if "\n" in text else ""
    out: list[tuple[float, str, str]] = []
    for match in _SWAP_LOG_SWITCH_RE.finditer(text):
        try:
            when = time.mktime(time.strptime(match.group(1), "%Y-%m-%d %H:%M:%S"))
        except (ValueError, OverflowError):
            continue
        out.append((when, match.group(2), match.group(3)))
    return tuple(out)


def _parse_policy_models(policy: Any) -> tuple[str, ...]:
    """``autoswitch.model`` of an already-loaded policy, via upstream's parser.

    No file read: *policy* is the object the engine was just built from.
    Any failure is ``()`` ("compare 5h/7d only"), as in ``_policy_models``.
    """
    try:
        from claude_swap.settings import parse_model_names

        return tuple(parse_model_names(getattr(policy, "model", None)))
    except Exception as exc:
        LOGGER.debug("autoswitch model limits unreadable (%r)", exc)
        return ()


_BUSY_SESSION_MAX_AGE_S: Final[float] = 300.0
"""Max staleness for a ``status == 'busy'`` Claude session record.

Claude Code leaves ``status = 'busy'`` in ``~/.claude/sessions/<pid>.json``
for hours when a background shell or subagent remains open after a turn ends;
ignoring ``busy`` stamps older than 5 minutes prevents stuck holds."""


def _fresh_busy_session_count(
    records: Iterable[Mapping[str, Any]],
    *,
    now_s: float | None = None,
    max_age_s: float = _BUSY_SESSION_MAX_AGE_S,
) -> int:
    """Count actively mid-turn ``busy`` sessions, skipping stale lingering records."""
    now_ms = (time.time() if now_s is None else float(now_s)) * 1000.0
    count = 0
    for r in records:
        if str(r.get("status") or "").lower() != "busy":
            continue
        ts_raw = r.get("statusUpdatedAt")
        if ts_raw is None:
            ts_raw = r.get("updatedAt")
        if isinstance(ts_raw, (int, float)) and not isinstance(ts_raw, bool) and ts_raw > 0:
            # Timestamps in ~/.claude/sessions/*.json are epoch milliseconds.
            ts_ms = float(ts_raw) if float(ts_raw) > 1e11 else float(ts_raw) * 1000.0
            if (now_ms - ts_ms) > max_age_s * 1000.0:
                continue
        count += 1
    return count


WARM_CONTEXT_FLOOR_TOKENS: Final[int] = 200_000
"""Context (tokens) at and below which a follower changes nothing about the
Thinking Guard's hold. 200k is the standard context window; above it a session is
in long-context work, where a cold cache costs the most. A judgment, not a
measurement."""

WARM_HOLD_MAX_FACTOR: Final[float] = 2.0
"""The longest a warm follower can make a hold: twice its base (90 s becomes at
most 180 s), reached at twice :data:`WARM_CONTEXT_FLOOR_TOKENS` (400k tokens)."""


def warm_hold_s(base_s: float, contexts: Iterable[Any]) -> float:
    """The Thinking Guard's hold made longer by the warmest live follower.

    The rule: ``base × min(2, max(1, warmest / 200,000))``, where *warmest* is the
    largest known context among *contexts* (:attr:`fleet.SessionRow.context_tokens`
    of the live interactive followers). Why: a switch of the default login makes
    every follower's next turn write its whole context to a cold cache on the other
    account, so the larger that context, the more it is worth waiting for the turn
    boundary. Three bounds keep the old safety: the hold is never shorter than
    *base* (the factor floors at 1), at most double (it caps at 2), and an unread
    context (``None``, a bool, zero or a negative) is no evidence and changes
    nothing. The busy percentage caps still release a hold at any length."""
    try:
        base = float(base_s)
    except (TypeError, ValueError):
        return base_s
    if not math.isfinite(base) or base <= 0.0:
        return base_s
    known = [
        int(value)
        for value in contexts
        if isinstance(value, int) and not isinstance(value, bool) and value > 0
    ]
    if not known:
        return base
    factor = min(WARM_HOLD_MAX_FACTOR, max(1.0, max(known) / float(WARM_CONTEXT_FLOOR_TOKENS)))
    return base * factor


# ---------------------------------------------------------------------------
# Session ownership: followers, the account-choice alert, compaction boundary
# ---------------------------------------------------------------------------

MIN_CLAUDE_CODE_VERSION_ACCOUNT_DIALOG_OFF: Final[str] = "2.1.337"
"""First Claude Code build verified (E8, docs/OWNERSHIP.md) to honour
``CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG``."""

DEFAULT_WEEKLY_LINE_PCT: Final[float] = 88.0
"""The weekly/Fable proactive line when the autoswitch policy sets no
``weekly_threshold``: the Thinking Guard, the compaction plan and the
thresholds the plan caches all read this one value."""

COMPACT_MARKS_FILENAME: Final[str] = ".compact_marks.jsonl"
"""``WIDGET_HOME`` file the ``bswap hooks`` PreCompact / SessionStart(compact)
hooks append one JSON line to: ``{"ts", "event", "source", "session_id",
"config_dir", "slot"}`` (``config_dir`` ``""`` or ``"pinned"``, never a path:
:func:`_scrub_compact_mark`). Read here, never written."""

COMPACT_ARMED_FILENAME: Final[str] = ".compact_armed.json"
"""``WIDGET_HOME`` file published here (``0o600``, atomic) for the hooks:
``{"armed", "ts", "from_slot", "to_slot", "cross_org", "pinned_warn_slots"}``."""

ACCOUNT_CHOICE_ALERT_TTL_S: Final[float] = 1800.0
"""How long an :data:`ALERT_ACCOUNT_CHOICE` verdict stands after its switch."""

COMPACTION_SWITCH_COOLDOWN_S: Final[float] = 120.0
"""No compaction-boundary switch within this long of the previous switch."""

COMPACTION_MANUAL_GRACE_S: Final[float] = 180.0
"""Documented twin of the manual-switch hold :meth:`SwapAccountSource.switch_to`
sets: no compaction-boundary switch inside it."""

_COMPACT_MARK_MAX_AGE_S: Final[float] = 600.0
_COMPACT_MARK_TS_FLOOR_SLACK_S: Final[float] = 1.5
_COMPACT_MARKS_MAX_READ: Final[int] = 256 * 1024
_REGISTRY_STASH_MAX_AGE_S: Final[float] = 30.0
_OWNERSHIP_REREAD_TTL_S: Final[float] = 300.0


_CLAUDE_CODE_VERSION_RE: Final[re.Pattern[str]] = re.compile(r"(\d+)\.(\d+)\.(\d+)")


def claude_code_version_tuple(text: Any) -> tuple[int, int, int] | None:
    """The first ``X.Y.Z`` anywhere in *text* as ints, or ``None``.

    The ONE version parser for the account-dialog gate: ``claude --version``
    prints ``2.1.337 (Claude Code)``, other surfaces say ``Claude Code 2.1.337``,
    and the registry stores a bare ``2.1.337``. An anchored parser read the
    second form as "no version" while the CLI read it as 2.1.337, so the engine,
    the CLI and the panel could disagree about whether the dialog is off."""
    match = _CLAUDE_CODE_VERSION_RE.search(str(text or ""))
    if not match:
        return None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)))


def account_dialog_off_min_version() -> tuple[int, int, int] | None:
    """:data:`MIN_CLAUDE_CODE_VERSION_ACCOUNT_DIALOG_OFF` as a tuple (``None``
    only if that literal were ever mistyped, which makes the gate refuse)."""
    return claude_code_version_tuple(MIN_CLAUDE_CODE_VERSION_ACCOUNT_DIALOG_OFF)


def account_dialog_off_supported(version_text: Any) -> bool:
    """Whether the Claude Code named in *version_text* honours
    ``CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG`` (the ONE gate; E8).

    Reads a version anywhere in the text (``Claude Code 2.1.337`` and
    ``2.1.337 (Claude Code)`` alike). A missing or unparsable version is
    ``False``: the prompt is never suppressed on a guess."""
    have = claude_code_version_tuple(version_text)
    need = account_dialog_off_min_version()
    return bool(have is not None and need is not None and have >= need)


DIALOG_OFF_ENV: Final[str] = "CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG"
DIALOG_OFF_TRUE_VALUES: Final[frozenset[str]] = frozenset({"1", "true", "yes", "on"})
"""Values counted as "this process was started with the dialog off". Anything else,
including a value Claude Code might also accept, counts as asking: a guess here would
move the default login under a session that then asks."""


def follower_dialog_off(record: Mapping[str, Any], env_value: Callable[[int, str], str | None] | None) -> bool:
    """Whether this follower is KNOWN not to ask which account to use when the default
    login moves: its registry ``version`` honours ``CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG``
    AND its own start-up environment carries the variable (*env_value*, read from the
    process; E8: the variable acts only inside a process started with it, so the opt-in
    setting alone proves nothing about a session someone started with plain ``claude``).
    No version, no pid, no reader, or an environment that could not be read: it asks.
    The ONE rule for the panel's alert and the CLI's rotation refusal (review of the
    ownership fixes, 5 Dec 2026: the engine had trusted the version alone)."""
    if not account_dialog_off_supported(record.get("version")) or env_value is None:
        return False
    pid = record.get("pid")
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    try:
        value = env_value(pid, DIALOG_OFF_ENV)
    except Exception:
        return False
    return str(value or "").strip().lower() in DIALOG_OFF_TRUE_VALUES


def _is_follower_record(record: Mapping[str, Any]) -> bool:
    """A live default-profile registry record a person drives (``sdk-*`` helpers
    run in subprocess mode, where Claude Code shows no account dialog)."""
    if str(record.get("kind") or "interactive") != "interactive":
        return False
    return not str(record.get("entrypoint") or "").strip().lower().startswith("sdk")


def count_live_followers(records: Iterable[Mapping[str, Any]]) -> int:
    """Live interactive default-profile followers in *records* (no I/O)."""
    return sum(1 for record in records if isinstance(record, Mapping) and _is_follower_record(record))


def count_asking_followers(
    records: Iterable[Mapping[str, Any]],
    *,
    account_dialog_off: bool = False,
    owner_by_pid: Mapping[int, int | None] | None = None,
    target_slot: int | None = None,
    env_value: Callable[[int, str], str | None] | None = None,
) -> int:
    """Followers that will ask which account to use after the default login moves.

    Every live interactive follower asks, except:

    * only when *account_dialog_off* is explicitly on - one known not to ask
      (:func:`follower_dialog_off`: its version honours the variable AND its own
      start-up environment, read through *env_value*, carries it);
    * one whose account-level owner (*owner_by_pid*, from the fleet rows'
      ``owner_account_slot``) IS *target_slot*: Claude Code's dialog is an
      ownership-mismatch prompt (E3), so a restore to a follower's own account
      asks nothing of it. An owner that could not be read still asks."""
    owners = owner_by_pid or {}
    target = target_slot if isinstance(target_slot, int) and not isinstance(target_slot, bool) else None
    count = 0
    for record in records:
        if not isinstance(record, Mapping) or not _is_follower_record(record):
            continue
        if account_dialog_off and follower_dialog_off(record, env_value):
            continue
        if target is not None:
            pid = record.get("pid")
            owner = owners.get(pid) if isinstance(pid, int) and not isinstance(pid, bool) else None
            if isinstance(owner, int) and not isinstance(owner, bool) and owner == target:
                continue
        count += 1
    return count


def account_choice_alert_line(alias: str, count: int) -> str:
    """The journal line for a switch that makes followers ask (alias + a count).

    For the adapter's own "Recent switches" journal and log, which already name
    accounts by alias. Never a surface's alert text: that is
    :func:`account_choice_sentence`, built from the structured verdict."""
    name = str(alias or "the new account").strip() or "the new account"
    plural = "session" if int(count) == 1 else "sessions"
    return (
        f"Switched to {name}. {int(count)} {plural} will ask which account to use: "
        f"choose Copy to {name} and continue, or exit them."
    )


@dataclass(frozen=True)
class AccountChoice:
    """The structured :data:`ALERT_ACCOUNT_CHOICE` verdict of one switch episode.

    ``slot``: the switch target's slot number (``None`` when it could not be
    resolved - then no target is named, never an alias). ``count``: followers
    that will ask. ``episode``: the switch's wall time in milliseconds, so two
    switches that happen to share a slot and a count are still two episodes and
    one episode is one notification however often it is re-read."""

    slot: int | None
    count: int
    episode: int


def account_choice_sentence(count: int, slot: int | None = None) -> str:
    """The ONE :data:`ALERT_ACCOUNT_CHOICE` sentence, formatted from structure.

    A slot number and a count only: no alias, email, folder or id, so it is safe
    on a screen someone shares. Every surface shows this text verbatim."""
    target = f" (switched to #{slot})" if isinstance(slot, int) and not isinstance(slot, bool) and slot > 0 else ""
    if int(count) > 1:
        return f"{int(count)} sessions are asking which account to use{target} — send each a message to choose"
    return f"A session is asking which account to use{target} — send it a message to choose"


def _row_weekly_peak(row: AccountRow, exclude_scoped: Collection[str] = ()) -> float:
    """Highest live weekly-class reading (7d or a non-excluded scoped window)."""
    excluded = {str(m).strip().lower() for m in exclude_scoped if m}
    peak = 0.0 if _row_window_expired(row, "seven_day") else float(row.seven_day_pct or 0.0)
    for name, pct in row.scoped_windows or ():
        if pct is None or _row_window_expired(row, name) or str(name).strip().lower() in excluded:
            continue
        peak = max(peak, float(pct))
    return peak


def _row_five_hour(row: AccountRow) -> float:
    return 0.0 if _row_window_expired(row, "five_hour") else float(row.five_hour_pct or 0.0)


DEFAULT_PROFILE_DIR_SUFFIXES: Final[tuple[str, ...]] = ("/.claude", "/.claude/")
"""``CLAUDE_CONFIG_DIR`` spellings that name the default profile, after ``~`` or
the home folder: a session started with ``CLAUDE_CONFIG_DIR=~/.claude`` (or its
expanded form) follows the default login exactly like one with the variable
unset or empty (SPEC-CAPACITY 17.8). The ONE rule: :func:`is_default_profile_dir`
reads it, and :func:`default_profile_sh` writes it into the hook line."""


def is_default_profile_dir(value: Any, *, home: str | None = None) -> bool:
    """Whether a ``CLAUDE_CONFIG_DIR`` value means the default profile.

    Unset (``None``), empty or blank, ``~/.claude``, ``~/.claude/``, and the same
    two with the home folder written out (*home*, else ``$HOME`` as the hook's
    shell sees it). Anything else (a ``cswap run`` profile, another folder) is not
    the default, and is never guessed into it."""
    text = "" if value is None else str(value)
    if not text.strip():
        return True
    if text in {"~" + suffix for suffix in DEFAULT_PROFILE_DIR_SUFFIXES}:
        return True
    root = os.environ.get("HOME", "") if home is None else str(home)
    return bool(root) and text in {root + suffix for suffix in DEFAULT_PROFILE_DIR_SUFFIXES}


def default_profile_sh(var: str) -> str:
    """POSIX ``sh`` that empties the shell variable *var* when it names the default
    profile, by :func:`is_default_profile_dir`'s rule (quoted patterns: no tilde or
    glob expansion; ``$HOME`` only when set). No Python starts in the hook."""
    tilde = "|".join(f'"~{suffix}"' for suffix in DEFAULT_PROFILE_DIR_SUFFIXES)
    homes = "|".join(f'"$HOME{suffix}"' for suffix in DEFAULT_PROFILE_DIR_SUFFIXES)
    return (
        f'case "${var}" in *[![:space:]]*) ;; *) {var}="" ;; esac; '
        f'case "${var}" in {tilde}) {var}="" ;; esac; '
        f'if [ -n "${{HOME:-}}" ]; then case "${var}" in {homes}) {var}="" ;; esac; fi; '
    )


def _scrub_compact_mark(mark: dict[str, Any]) -> dict[str, Any]:
    """*mark* with no path in it: ``config_dir`` becomes ``""`` (the default profile,
    by :func:`is_default_profile_dir`) or ``"pinned"`` (anything else), and ``slot``
    stays only as a string of at most 6 digits, else ``""``. This build's hook lines
    already write that; a mark an earlier build wrote holds the profile's full path
    in ``config_dir``, which names the home folder and the account, so it means a
    pinned session and goes no further than this function."""
    out = dict(mark)
    out["config_dir"] = "" if is_default_profile_dir(mark.get("config_dir")) else "pinned"
    slot = mark.get("slot")
    out["slot"] = slot if isinstance(slot, str) and slot.isdigit() and slot.isascii() and len(slot) <= 6 else ""
    return out


def _compaction_mark_qualifies(mark: Mapping[str, Any], *, now: float, platform: str) -> bool:
    """A mark from a default-profile follower (``config_dir`` the default profile
    by :func:`is_default_profile_dir`: an older hook wrote ``~/.claude`` verbatim),
    recent, of the right event for this platform: ``PreCompact`` on macOS (the
    ~30 s Keychain cache expires while it compacts), ``SessionStart`` with
    ``source == "compact"`` elsewhere."""
    if not is_default_profile_dir(mark.get("config_dir")):
        return False
    ts = mark.get("ts")
    if isinstance(ts, bool) or not isinstance(ts, (int, float)) or not math.isfinite(float(ts)):
        return False
    if (
        float(ts) > now + 60.0
        or now - float(ts) > _COMPACT_MARK_MAX_AGE_S + _COMPACT_MARK_TS_FLOOR_SLACK_S
    ):
        return False
    event = str(mark.get("event") or "")
    if platform == "darwin":
        return event == "PreCompact"
    return event == "SessionStart" and str(mark.get("source") or "") == "compact"


def _float_or(value: Any, default: float) -> float:
    """*value* as a finite float, else *default* (bools are not numbers here)."""
    if isinstance(value, bool) or value is None:
        return float(default)
    try:
        out = float(value)
    except (TypeError, ValueError):
        return float(default)
    return out if math.isfinite(out) else float(default)


def _write_private_json_atomic(path: Path, payload: Mapping[str, Any]) -> bool:
    """Write *payload* to *path* atomically at ``0o600`` (mkstemp + fsync + replace).
    Never raises; ``False`` when the write did not land."""
    tmp_path: Path | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
        tmp_path = Path(tmp_name)
        try:
            os.fchmod(fd, 0o600)
        except OSError:
            pass
        with os.fdopen(fd, "wb") as handle:
            handle.write((json.dumps(dict(payload), sort_keys=True) + "\n").encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
        tmp_path = None
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        return True
    except OSError:
        return False
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink()
            except OSError:
                pass


def _is_real_claude_swap(backend: Any) -> bool:
    """True when *backend.switcher* is a live ``claude_swap`` switcher instance."""
    sw = getattr(backend, "switcher", None)
    return bool(sw is not None and type(sw).__module__.startswith("claude_swap"))


def _snapshot_active_at_limit(
    snapshot: Any,
    *,
    now: float | None = None,
    backend: Any | None = None,
    exclude_scoped: Collection[str] = (),
) -> bool:
    """True when the active account in *snapshot* has any live (non-expired)
    window (5h, 7d, or non-excluded scoped) >= 99%."""
    active_num = getattr(snapshot, "active_number", None)
    if not active_num:
        return False
    moment = time.time() if now is None else float(now)
    excluded_low = {str(m).strip().lower() for m in exclude_scoped if m}
    for acc in getattr(snapshot, "accounts", ()) or ():
        if str(getattr(acc, "number", "")) != str(active_num):
            continue
        entry = getattr(acc, "usage", None)
        data = getattr(entry, "last_good", None) if entry is not None else None
        if not isinstance(data, Mapping):
            return False
        for key in ("five_hour", "seven_day"):
            w = data.get(key)
            if (
                isinstance(w, Mapping)
                and not _window_reset_passed(w, moment, backend)
                and not isinstance(w.get("pct"), bool)
                and isinstance(w.get("pct"), (int, float))
                and float(w["pct"]) >= 99.0
            ):
                return True
        scoped = data.get("scoped")
        if isinstance(scoped, list):
            for s in scoped:
                if not isinstance(s, Mapping):
                    continue
                sname = s.get("name")
                if isinstance(sname, str) and sname.strip().lower() in excluded_low:
                    continue
                if (
                    not _window_reset_passed(s, moment, backend)
                    and not isinstance(s.get("pct"), bool)
                    and isinstance(s.get("pct"), (int, float))
                    and float(s["pct"]) >= 99.0
                ):
                    return True
        return False
    return False


def _seed_default_model_policy(
    path: Path,
    write_json: Callable[[Path, dict], None],
    *,
    schema_version: int = 1,
) -> bool:
    """Seed ``autoswitch.model = 'all'`` when absent/null so per-model limits (e.g. ``Fable``)
    trigger proactive auto-switching out of the box without overriding explicit user choices.

    On that one-time migration, also relaxes any legacy ``weeklyThreshold >= 92``
    down to ``88.0`` (leaving a 12% proactive buffer so multi-agent Fable turns never
    hit 100% or trip Claude Code's permanent in-process usage-credits latch), caps
    ``cooldownSeconds >= 1800`` to ``120.0``, and sets ``intervalSeconds <= 30.0`` when unset.
    """
    try:
        raw = _loads_settings_json(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (OSError, ValueError, UnicodeDecodeError):
        return False
    if not isinstance(raw, dict):
        return False
    section_raw = raw.get(AUTOSWITCH_SECTION)
    if section_raw is not None and not isinstance(section_raw, Mapping):
        return False
    section = dict(section_raw) if isinstance(section_raw, Mapping) else {}
    if "model" in section and section.get("model") is not None:
        return False
    section["model"] = "all"
    wt = section.get("weeklyThreshold")
    if isinstance(wt, (int, float)) and not isinstance(wt, bool) and float(wt) >= 92.0:
        section["weeklyThreshold"] = 88.0
    cd = section.get("cooldownSeconds")
    if isinstance(cd, (int, float)) and not isinstance(cd, bool) and float(cd) >= 1800.0:
        section["cooldownSeconds"] = 120.0
    if "intervalSeconds" not in section:
        section["intervalSeconds"] = 30.0
    raw[AUTOSWITCH_SECTION] = section
    raw.setdefault("schemaVersion", schema_version)
    try:
        write_json(path, raw)
        return True
    except Exception:
        return False


_FABLE_BURN_ALPHA: Final[float] = 0.45
"""EWMA smoothing factor for per-slot Fable burn velocity (pct/min)."""

_FABLE_BURN_MIN_DT_S: Final[float] = 5.0
"""Minimum seconds between distinct samples to compute an instantaneous burn rate
(filters stale repeats with identical ``fetched_at`` and sub-5s jitter)."""

_FABLE_BURN_MAX_GAP_S: Final[float] = 1800.0
"""Maximum seconds between consecutive samples (30 min) before resetting the
burn baseline rather than smearing velocity across idle gaps."""

_FABLE_BURN_MAX_RATE: Final[float] = 25.0
"""Upper clamp on instantaneous Fable burn velocity (pct/min)."""

_FABLE_FAST_BURN_THRESHOLD: Final[float] = 0.8
"""Active Fable burn rate (pct/min) at or above which predictive pre-switching
shifts the weekly threshold down and shrinks busy hold caps."""

_FABLE_PREDICTIVE_FLOOR: Final[float] = 75.0
"""Floor (%) for burn-shifted proactive weekly thresholds."""

_ACTIVE_STALE_OK_S: Final[float] = 300.0
"""Matches ``claude_swap.usage_store.STALE_OK_S``: age past which a 429-refused
active usage reading becomes blind to ``AutoSwitchEngine``."""

_ACTIVE_STALE_HOLD_MAX_S: Final[float] = 7200.0
"""Matches ``claude_swap.usage_store.RATE_LIMIT_TRUST_MAX_AGE_S``: the longest the
active-stale follower hold keeps the default login on one account after its
reading first went 429-blind below its switch line; past it the engine's own
stale-reading failover resumes."""


def _entry_is_429_blind(entry: Any, now: float) -> bool:
    """True when *entry* matches ``claude_swap.autoswitch._active_reading_blind``
    on a usage-API 429 refusal (no sentinel, not held by an adopted reading,
    ``last_error`` is ``http-429``, and ``age_s`` is missing or ``> 300s``)."""
    if entry is None:
        return False
    if getattr(entry, "sentinel", None) is not None:
        return False
    err = str(getattr(entry, "last_error", "") or "").strip().lower()
    if not (err == "http-429" or err.startswith("http-429,") or err.startswith("http-429 ")):
        return False
    held_fn = getattr(entry, "held", None)
    if callable(held_fn):
        try:
            if held_fn(now):
                return False
        except Exception:
            pass
    else:
        held_until = getattr(entry, "held_until", None)
        if (
            isinstance(held_until, (int, float))
            and not isinstance(held_until, bool)
            and now < float(held_until)
        ):
            return False
    age_s = getattr(entry, "age_s", None)
    if age_s is None:
        return True
    if isinstance(age_s, bool) or not isinstance(age_s, (int, float)):
        return True
    return float(age_s) > _ACTIVE_STALE_OK_S


def _entry_over_switch_line(
    entry: Any,
    *,
    five_line: float,
    weekly_line: float,
    models: Collection[str],
    exclude_scoped: Collection[str],
    now: float,
    backend: Any | None = None,
) -> bool:
    """True when *entry*'s decision-trusted reading is already at/over its switch line
    (or rejected/at-limit), so ``AutoSwitchEngine`` runs ``proactive``/``at-limit``
    rather than ``active-stale``."""
    if entry is None:
        return False
    dec_fn = getattr(entry, "decision_value", None)
    val = dec_fn() if callable(dec_fn) else None
    if not isinstance(val, Mapping):
        last_good = getattr(entry, "last_good", None)
        age_s = getattr(entry, "age_s", None)
        trust_ext = bool(getattr(entry, "trust_extended", False))
        if isinstance(last_good, Mapping) and (
            trust_ext
            or (
                isinstance(age_s, (int, float))
                and not isinstance(age_s, bool)
                and float(age_s) <= _ACTIVE_STALE_OK_S
            )
        ):
            val = last_good
        else:
            return False
    rejected = val.get("rejected")
    if isinstance(rejected, Mapping) and not _window_reset_passed(rejected, now, backend):
        return True
    fh = val.get("five_hour")
    if isinstance(fh, Mapping) and not _window_reset_passed(fh, now, backend):
        pct = fh.get("pct")
        if isinstance(pct, (int, float)) and not isinstance(pct, bool) and math.isfinite(float(pct)):
            if float(pct) >= five_line or float(pct) >= 99.0:
                return True
    sd = val.get("seven_day")
    if isinstance(sd, Mapping) and not _window_reset_passed(sd, now, backend):
        pct = sd.get("pct")
        if isinstance(pct, (int, float)) and not isinstance(pct, bool) and math.isfinite(float(pct)):
            if float(pct) >= weekly_line or float(pct) >= 99.0:
                return True
    wanted_low = {str(m).strip().lower() for m in models if m and str(m).strip()}
    excluded_low = {str(m).strip().lower() for m in exclude_scoped if m and str(m).strip()}
    if wanted_low:
        match_all = "all" in wanted_low
        scoped = val.get("scoped")
        if isinstance(scoped, (list, tuple)):
            for item in scoped:
                if not isinstance(item, Mapping):
                    continue
                name = item.get("name")
                if not isinstance(name, str) or not name.strip():
                    continue
                low = name.strip().lower()
                if low in excluded_low or (not match_all and low not in wanted_low):
                    continue
                if _window_reset_passed(item, now, backend):
                    continue
                pct = item.get("pct")
                if isinstance(pct, (int, float)) and not isinstance(pct, bool) and math.isfinite(float(pct)):
                    if float(pct) >= weekly_line or float(pct) >= 99.0:
                        return True
    return False

_FABLE_JUMP_RELEASE_DELTA: Final[float] = 3.0
"""Single-interval Fable percentage jump that triggers immediate release."""

_FABLE_JUMP_RELEASE_MIN_PCT: Final[float] = 82.0
"""Minimum active Fable utilization (%) for single-interval jump release."""


@dataclass
class _FableBurnSample:
    """In-memory EWMA burn-velocity state for one account slot."""

    last_pct: float
    last_ts: float
    recorded_mono: float
    ewma_rate: float | None = None
    last_jump: float = 0.0
    last_jump_mono: float = 0.0


def _claude_config_lock_ctx(cfg_path: Path):
    """Acquire ``claude-swap``'s cooperative ``proper_lockfile`` for *cfg_path* when available."""
    try:
        locks_mod = importlib.import_module("claude_swap.claude_locks")
        proper_lockfile = getattr(locks_mod, "proper_lockfile", None)
        staleness = float(getattr(locks_mod, "CONFIG_STALENESS_S", 10.0))
        if callable(proper_lockfile):
            return proper_lockfile(
                cfg_path.with_name(cfg_path.name + ".lock"),
                timeout=3.0,
                staleness=staleness,
            )
    except Exception:
        pass
    return contextlib.nullcontext()


def _clear_stale_credit_cache(switcher: Any) -> bool:
    """Drop stale ``cachedExtraUsageDisabledReason`` from ``~/.claude.json`` after
    switching onto a Fable-capable seat so resuming sessions do not inherit a prior
    Team/capped seat's ``out_of_credits`` / ``org_level_disabled`` flag.

    Rejects symlinks, cooperates with ``claude-swap``'s config lock when
    available, preserves all other ``~/.claude.json`` keys untouched, and writes
    atomically via ``mkstemp`` (``0o600`` -> original mode) + ``fsync`` +
    ``os.replace``. Returns ``True`` when the key was present and cleared.
    """
    tmp: Path | None = None
    try:
        config_getter = getattr(switcher, "_get_claude_config_path", None)
        cfg_path = Path(config_getter()) if callable(config_getter) else Path.home() / ".claude.json"
        try:
            st = cfg_path.lstat()
        except OSError:
            return False
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            return False
        with _claude_config_lock_ctx(cfg_path):
            try:
                st = cfg_path.lstat()
            except OSError:
                return False
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                return False
            mode = stat.S_IMODE(st.st_mode)
            raw = json.loads(cfg_path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict) or "cachedExtraUsageDisabledReason" not in raw:
                return False
            raw.pop("cachedExtraUsageDisabledReason", None)
            payload = json.dumps(raw, indent=2).encode("utf-8")
            fd, tmp_name = tempfile.mkstemp(
                prefix=f".{cfg_path.name}.",
                suffix=".tmp",
                dir=str(cfg_path.parent),
            )
            tmp = Path(tmp_name)
            with os.fdopen(fd, "wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            try:
                os.chmod(tmp, mode)
            except OSError:
                pass
            os.replace(tmp, cfg_path)
            tmp = None
            return True
    except Exception:
        if tmp is not None:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
        return False


class _FableGuardSwitcher:
    """Thin proxy around ``ClaudeAccountSwitcher`` for ``AutoSwitchEngine``.

    1. When ``belkins_fable_guard`` is enabled and the pool contains healthy
       Fable-capable accounts (e.g. ``claude_max_20x`` seats reporting a
       ``Fable`` weekly bucket), excludes non-active slots proven to lack an
       included Fable allowance (e.g. ``claude_team`` seats where Fable 5.2
       fails with ``requires usage credits`` and permanently latches running
       Claude Code terminals) from automatic rotation candidates.
    2. Also filters out disabled, unswitchable, attention-flagged, or
       sentinel-flagged non-active slots so automatic rotation never selects a
       broken seat when healthy alternatives exist.
    3. Preserves sequence order by default, and surfaces same-org and
       perishable-quota (expiring ``<= 48h``) seats ahead on headroom ties.
    """

    def __init__(self, inner: Any, source: "SwapAccountSource") -> None:
        self._inner = inner
        self._source = source
        self._logged_excluded: set[str] = set()

    def switchable_account_numbers(self) -> list[str]:
        nums = list(self._inner.switchable_account_numbers())
        try:
            rows = self._source._current_rows_for_guard()
        except Exception:
            return nums
        if not rows:
            return nums
        with self._source._lock:
            smap = dict(getattr(self._source, "_sentinels", None) or {})
        by_num = {str(r.slot): r for r in rows}
        active_row = next((r for r in rows if r.is_active), None)
        settings_map = _as_mapping(getattr(self._source, "_settings_obj", None)) or {}
        fable_guard_on = bool(settings_map.get("belkins_fable_guard", True))
        fable_nums = [
            n
            for n in nums
            if n in by_num
            and row_has_fable_quota(by_num[n])
            and not by_num[n].disabled
            and by_num[n].switchable
            and not by_num[n].attention_note
            and by_num[n].slot not in smap
        ]
        exclude_non_fable = fable_guard_on and bool(fable_nums)

        kept: list[str] = []
        for n in nums:
            row = by_num.get(n)
            is_active = row is not None and active_row is not None and row.slot == active_row.slot
            # Never drop the currently active slot from the list if the user explicitly
            # selected it; only filter non-active candidate targets.
            if row is not None and not is_active:
                if (
                    row.disabled
                    or not row.switchable
                    or row.attention_note
                    or row.slot in smap
                    or bool(getattr(row, "plan_expired", False))
                ):
                    continue
                if exclude_non_fable and row_lacks_fable_quota(row):
                    if n not in self._logged_excluded:
                        self._logged_excluded.add(n)
                        self._source._log.info(
                            "accounts: Fable Guard excluded slot %s (%s, %s) from auto-switch "
                            "rotation (no included Fable allowance — requires usage credits)",
                            n,
                            row.alias,
                            row.plan_type or "non-fable",
                        )
                    continue
            kept.append(n)
        if not kept:
            return nums
        return self._order_candidates_for_tiebreak(kept, by_num, active_row)

    def _order_candidates_for_tiebreak(
        self,
        kept: list[str],
        by_num: Mapping[str, AccountRow],
        active_row: AccountRow | None,
    ) -> list[str]:
        """Rank non-active candidates by same-org + perishable-quota bonus on ties.

        When no candidate has a positive bonus, returns *kept* in its original order.
        """
        try:
            identities = self._source._identities_for_guard()
        except Exception:
            identities = {}
        prefer_org: str | None = None
        if active_row is not None:
            ident = identities.get(active_row.slot)
            if ident and ident[1]:
                prefer_org = ident[1]
        wall_fn = getattr(self._source, "_wall", time.time)
        try:
            now_epoch = float(wall_fn())
        except Exception:
            now_epoch = time.time()

        bonuses: dict[str, float] = {}
        any_bonus = False
        excluded_low = {
            str(m).strip().lower()
            for m in (getattr(self._source, "_scoped_fallback_excluded", ()) or ())
            if m
        }
        for n in kept:
            row = by_num.get(n)
            if row is None or (active_row is not None and row.slot == active_row.slot):
                bonuses[n] = 0.0
                continue
            fh = 0.0 if _row_window_expired(row, "five_hour") else float(row.five_hour_pct or 0.0)
            sd = 0.0 if _row_window_expired(row, "seven_day") else float(row.seven_day_pct or 0.0)
            wk = max(
                sd,
                max(
                    (
                        float(p)
                        for name, p in (row.scoped_windows or ())
                        if p is not None
                        and not _row_window_expired(row, name)
                        and str(name).strip().lower() not in excluded_low
                    ),
                    default=0.0,
                ),
            )
            bonus = 0.0
            hours_left = _hours_until_reset_label(_row_weekly_reset_label(row), now_epoch)
            rem_wk = max(0.0, 100.0 - wk)
            if hours_left is not None and 0.0 < hours_left <= 48.0 and rem_wk >= 15.0 and fh < 80.0:
                bonus += min(35.0, (rem_wk / max(hours_left, 4.0)) * 2.5)
            if prefer_org and fh < 88.0 and wk < 95.0:
                ident = identities.get(row.slot)
                if ident and ident[1] and ident[1] == prefer_org:
                    bonus += 20.0
            bonuses[n] = bonus
            if bonus > 0.0:
                any_bonus = True
        if not any_bonus:
            return kept

        active_num = str(active_row.slot) if active_row is not None else None
        non_active = [n for n in kept if n != active_num]
        non_active.sort(key=lambda n: -bonuses.get(n, 0.0))
        out: list[str] = []
        non_iter = iter(non_active)
        for n in kept:
            out.append(n if n == active_num else next(non_iter))
        return out

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


def _on_main_thread() -> bool:
    """Whether we are on the AppKit main thread.

    ``rumps`` runs its event loop on the interpreter's main thread, so this is
    the thread a blocking snapshot pass must never stall (SPEC 2.3).
    """
    return threading.current_thread() is threading.main_thread()


_SWITCH_WARNING_LIMIT: Final[int] = 5
"""How many of one switch result's ``warnings`` lines reach the event log.

The log is a 20-line deque shared with the engine's own events; a rotation
that skipped every disabled slot must not evict the switch itself. The log
line count is capped, never the WARNING records - see
:func:`_switch_warnings_for_log`."""


def _switch_warnings(result: Mapping[str, Any]) -> tuple[str, ...]:
    """ALL of a claude-swap switch result's ``warnings``, as clean strings.

    Upstream returns ``{"switched", "from", "to", "strategy", "reason",
    "message", "warnings"}``; the widget dropped ``warnings`` entirely, so
    "Skipped Account-3 (disabled)" never reached the operator. Anything that
    is not a non-empty string is discarded rather than str()-ed into noise.

    Nothing is truncated here: every line is logged. The *menu* view is
    capped separately by :func:`_switch_warnings_for_log`.
    """
    raw = result.get("warnings")
    if not isinstance(raw, (list, tuple)):
        return ()
    return tuple(
        line.strip() for line in raw if isinstance(line, str) and line.strip()
    )


def _switch_warnings_for_log(lines: tuple[str, ...]) -> tuple[str, ...]:
    """At most :data:`_SWITCH_WARNING_LIMIT` lines, and honest when it cut.

    Several disabled slots plus an inert-model-limit warning can exceed the
    cap. Silently keeping the first five renders a complete-LOOKING list that
    is not complete, so an over-long run keeps four lines and spends the
    fifth saying how many were dropped and where to read them (SPEC 4.3:
    never imply we showed everything we had).
    """
    if len(lines) <= _SWITCH_WARNING_LIMIT:
        return tuple(lines)
    kept = _SWITCH_WARNING_LIMIT - 1
    return (*lines[:kept], f"… and {len(lines) - kept} more (see the log)")



def _alias_from_email(email: str, slot: int) -> str:
    """Fallback display alias for an account with no ``cswap alias`` set.

    The email's local part (``jane@example.com`` -> ``jane``), else
    ``account-<slot>``. Never empty, because the title renders it.
    """
    local = email.split("@", 1)[0].strip() if isinstance(email, str) else ""
    return local or f"account-{slot}"


_MAX_MULTIPLIER_RE: Final = re.compile(r"_(\d+x)$")
_ANSI_RE: Final = re.compile(r"\x1b\[[0-9;]*m")
"""claude-swap colours its terminal output; the log line keeps only the words."""


def claude_plan_type(oauth_account: Any) -> str | None:
    """The plan a stored Claude login names, or ``None`` when it does not say.

    ``organizationType`` verbatim (``claude_max``, ``claude_team``), except
    that a Max plan gets the multiplier its ``organizationRateLimitTier``
    carries (``default_claude_max_20x`` -> ``claude_max_20x``): that suffix is
    the only field that tells a 5x from a 20x plan. When an explicit
    ``planDisplayName`` / ``plan_display_name`` names Ultra, prefer it so Ultra
    accounts are never misclassified as Max 20x.
    """
    if not isinstance(oauth_account, Mapping):
        return None
    for disp_key in ("planDisplayName", "plan_display_name"):
        disp = oauth_account.get(disp_key)
        if isinstance(disp, str) and "ultra" in disp.strip().lower():
            return disp.strip()
    org_type = oauth_account.get("organizationType")
    if not isinstance(org_type, str) or not org_type.strip():
        return None
    org_type = org_type.strip()
    tier = oauth_account.get("organizationRateLimitTier")
    if org_type == "claude_max" and isinstance(tier, str):
        if "ultra" in tier.lower():
            return "Ultra"
        match = _MAX_MULTIPLIER_RE.search(tier)
        if match:
            return f"{org_type}_{match.group(1)}"
    return org_type


def _live_subscription_plan(account: Any) -> tuple[str | None, bool]:
    """Extract ``(plan_label, is_expired)`` from ``account.subscription_plan``.

    Prefers ``claude_swap.subscription`` (``plan_label`` / ``is_expired``) when
    importable (claude-swap v0.30+ / #499/#556/#557), with a safe dict/object
    fallback for ``plan_display_name`` / ``expired`` / ``status == "lapsed"``.
    Returns ``(None, False)`` when ``subscription_plan`` is absent (v0.28.0).
    """
    sub = getattr(account, "subscription_plan", None)
    if sub is None:
        return None, False

    label: str | None = None
    expired: bool | None = None

    try:
        sub_mod = importlib.import_module("claude_swap.subscription")
    except Exception:
        sub_mod = None

    if sub_mod is not None:
        label_fn = getattr(sub_mod, "plan_label", None)
        if callable(label_fn):
            try:
                raw_label = label_fn(sub)
                if isinstance(raw_label, str) and raw_label.strip():
                    label = raw_label.strip()
            except Exception:
                pass
        expired_fn = getattr(sub_mod, "is_expired", None)
        if callable(expired_fn):
            try:
                expired = bool(expired_fn(sub))
            except Exception:
                expired = None

    def _field(key: str) -> Any:
        if isinstance(sub, Mapping):
            return sub.get(key)
        return getattr(sub, key, None)

    if label is None:
        for key in (
            "planDisplayName",
            "plan_display_name",
            "display_name",
            "plan_label",
            "plan_type",
            "plan",
            "tier",
            "name",
        ):
            val = _field(key)
            if isinstance(val, str) and val.strip():
                label = val.strip()
                break

    if not expired:
        raw_exp = _field("expired")
        if raw_exp is None:
            raw_exp = _field("is_expired")
        if raw_exp is None:
            raw_exp = _field("lapsed")
        if isinstance(raw_exp, bool):
            expired = raw_exp
        else:
            status = str(_field("status") or "").strip().lower()
            if status in {"lapsed", "expired", "canceled", "cancelled", "inactive"}:
                expired = True
            elif sub_mod is None:
                # Mirror upstream claude_swap.subscription.is_expired when offline.
                sub_status = str(_field("subscriptionStatus") or "").strip().lower()
                tier_val = str(_field("tier") or "").strip()
                expired = sub_status == "canceled" and tier_val == "default_claude_ai"
            else:
                expired = bool(expired)

    return label, bool(expired)


def _coerce_priority(value: Any) -> int:
    """Coerce a stored priority value into ``0..1000``, defaulting to ``0``."""
    if value is None or isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value if ACCOUNT_PRIORITY_MIN <= value <= ACCOUNT_PRIORITY_MAX else 0
    if isinstance(value, str):
        text = value.strip()
        if text.isdigit():
            parsed = int(text)
            return parsed if ACCOUNT_PRIORITY_MIN <= parsed <= ACCOUNT_PRIORITY_MAX else 0
    return 0


def _coerce_threshold(value: Any) -> float | None:
    """Coerce a stored per-account threshold into ``0.0..100.0``, else ``None``."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        num = float(value)
        if math.isfinite(num) and 0.0 <= num <= 100.0:
            return num
    return None


def _read_sequence_policies(seq_path: Path) -> dict[int, tuple[int, float | None]]:
    """Read ``{slot: (priority, threshold)}`` from ``sequence.json``; empty on error."""
    try:
        raw = json.loads(seq_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return {}
    if not isinstance(raw, Mapping):
        return {}
    accounts = raw.get("accounts")
    if not isinstance(accounts, Mapping):
        return {}
    out: dict[int, tuple[int, float | None]] = {}
    for slot_key, rec in accounts.items():
        slot = _safe_int(slot_key, default=-1)
        if slot < 0 or not isinstance(rec, Mapping):
            continue
        out[slot] = (
            _coerce_priority(rec.get("priority")),
            _coerce_threshold(rec.get("threshold")),
        )
    return out


def _default_backup_dir() -> Path:
    """Resolve claude-swap's backup directory (fallback ``~/.claude-swap-backup``)."""
    try:
        paths_mod = importlib.import_module("claude_swap.paths")
        getter = getattr(paths_mod, "get_backup_root", None)
        if callable(getter):
            return Path(getter())
    except Exception:
        pass
    return Path.home() / ".claude-swap-backup"


def _atomic_write_json_file(path: Path, payload: Mapping[str, Any]) -> None:
    """Atomically write *payload* as JSON to *path*, preferring upstream's helper."""
    try:
        settings_mod = importlib.import_module("claude_swap.settings")
        writer = getattr(settings_mod, "atomic_write_json", None)
        if callable(writer):
            writer(path, dict(payload))
            return
    except Exception:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        mode = stat.S_IMODE(path.stat().st_mode)
    except OSError:
        mode = 0o600
    encoded = (json.dumps(payload, indent=2) + "\n").encode("utf-8")
    tmp_path: Path | None = None
    try:
        fd, tmp_name = tempfile.mkstemp(
            dir=str(path.parent),
            prefix=f".{path.name}.",
            suffix=".tmp",
        )
        tmp_path = Path(tmp_name)
        try:
            os.fchmod(fd, 0o600)
        except OSError:
            pass
        with os.fdopen(fd, "wb") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.chmod(tmp_path, mode)
        except OSError:
            pass
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink()
            except OSError:
                pass


def _threshold_floor(setting_key: str = "autoswitch.threshold") -> float:
    """Read autoswitch threshold floor dynamically from ``SETTING_SPECS`` (fallback 50.0)."""
    try:
        settings_mod = importlib.import_module("claude_swap.settings")
        specs = getattr(settings_mod, "SETTING_SPECS", None)
        if isinstance(specs, Mapping):
            spec = specs.get(setting_key) or specs.get("autoswitch.threshold")
            lo = getattr(spec, "lo", None)
            if (
                isinstance(lo, (int, float))
                and not isinstance(lo, bool)
                and math.isfinite(float(lo))
            ):
                return float(lo)
    except Exception:
        pass
    return 50.0


def supported_autoswitch_strategies() -> tuple[str, ...]:
    """Return autoswitch strategies supported by the installed ``claude_swap``.

    Reads ``claude_swap.settings.AUTOSWITCH_STRATEGIES`` (v0.29+/v1.2+),
    falling back to ``SETTING_SPECS["autoswitch.strategy"].choices`` and
    finally ``("best", "consume-first")``.
    """
    raw: Any = None
    try:
        settings_mod = importlib.import_module("claude_swap.settings")
        raw = getattr(settings_mod, "AUTOSWITCH_STRATEGIES", None)
        if not raw:
            specs = getattr(settings_mod, "SETTING_SPECS", None)
            if isinstance(specs, Mapping):
                spec = specs.get("autoswitch.strategy")
                raw = getattr(spec, "choices", None)
    except Exception:
        raw = None

    if isinstance(raw, (list, tuple, set, frozenset)):
        items: Iterable[Any]
        if isinstance(raw, (set, frozenset)):
            rank = {name: i for i, name in enumerate(_KNOWN_V12_STRATEGIES)}
            items = sorted(
                (str(x).strip().lower() for x in raw if isinstance(x, str) and x.strip()),
                key=lambda s: (rank.get(s, len(rank)), s),
            )
        else:
            items = raw
        cleaned: list[str] = []
        for item in items:
            if isinstance(item, str):
                norm = item.strip().lower()
                if norm and norm not in cleaned:
                    cleaned.append(norm)
        if cleaned:
            return tuple(cleaned)
    return _DEFAULT_AUTOSWITCH_STRATEGIES


def _resolve_settings_paths(backup_dir: Path) -> tuple[Path, Path]:
    """Return ``(read_base_path, write_path)`` for claude-swap's settings."""
    read_path = backup_dir / "settings.json"
    write_path = read_path
    try:
        settings_mod = importlib.import_module("claude_swap.settings")
        sp = getattr(settings_mod, "settings_path", None)
        if callable(sp):
            read_path = Path(sp(backup_dir))
        swp = getattr(settings_mod, "settings_write_path", sp)
        if callable(swp):
            write_path = Path(swp(backup_dir))
    except Exception:
        pass
    return read_path, write_path


def _read_merged_autoswitch_section(base_path: Path) -> dict[str, Any]:
    """Read ``autoswitch`` section from ``settings.json`` overlaid with ``settings.local.json``."""
    merged: dict[str, Any] = {}
    for candidate in (base_path, _local_settings_path(base_path)):
        if candidate is None or not candidate.is_file():
            continue
        try:
            raw = _loads_settings_json(candidate.read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeDecodeError):
            continue
        if isinstance(raw, Mapping):
            sec = raw.get(AUTOSWITCH_SECTION)
            if isinstance(sec, Mapping):
                merged.update(sec)
    return merged


def read_autoswitch_strategy(backup_dir: Path | None = None) -> str:
    """Read configured ``autoswitch.strategy`` without coercing v1.2+ strategies."""
    bdir = Path(backup_dir) if backup_dir is not None else _default_backup_dir()
    allowed = set(supported_autoswitch_strategies()) | set(_KNOWN_V12_STRATEGIES)
    base_path, _write_path = _resolve_settings_paths(bdir)
    merged = _read_merged_autoswitch_section(base_path)
    raw_strat = merged.get("strategy")
    if isinstance(raw_strat, str) and raw_strat.strip():
        norm = raw_strat.strip().lower()
        return norm if norm in allowed else "best"
    try:
        settings_mod = importlib.import_module("claude_swap.settings")
        loader = getattr(settings_mod, "load_settings", None)
        if callable(loader):
            loaded = str(getattr(loader(bdir), "strategy", "best") or "best").strip().lower()
            return loaded if loaded in allowed else "best"
    except Exception:
        pass
    return "best"


def set_autoswitch_strategy(
    strategy: str, *, backup_dir: Path | None = None
) -> tuple[bool, str]:
    """Validate and persist ``autoswitch.strategy`` using ``settings_write_path``."""
    norm = str(strategy or "").strip().lower()
    supported = supported_autoswitch_strategies()
    if norm not in supported:
        hint = (
            " — upgrade with `uv tool upgrade claude-swap` for v1.2+ strategies"
            if norm in _KNOWN_V12_STRATEGIES
            else ""
        )
        return (
            False,
            f"unsupported autoswitch strategy {strategy!r}; "
            f"supported: {', '.join(supported)}{hint}",
        )
    bdir = Path(backup_dir) if backup_dir is not None else _default_backup_dir()
    _read_path, write_path = _resolve_settings_paths(bdir)
    schema_version = 1
    try:
        settings_mod = importlib.import_module("claude_swap.settings")
        schema_version = int(getattr(settings_mod, "SETTINGS_SCHEMA_VERSION", 1))
    except Exception:
        pass
    try:
        raw: Any = _loads_settings_json(write_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raw = {}
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        return False, f"refusing to overwrite unreadable {write_path}: {exc}"
    if not isinstance(raw, dict):
        return False, f"refusing to overwrite non-object {write_path}"
    section = raw.get(AUTOSWITCH_SECTION)
    section = dict(section) if isinstance(section, Mapping) else {}
    section["strategy"] = norm
    raw[AUTOSWITCH_SECTION] = section
    raw.setdefault("schemaVersion", schema_version)
    try:
        _atomic_write_json_file(write_path, raw)
    except Exception as exc:
        return False, f"could not write {write_path}: {exc}"
    return True, f"autoswitch strategy set to {norm}"


def read_account_priorities(backup_dir: Path | None = None) -> dict[int, int]:
    """Read per-slot priority tiers ``{slot: priority}`` from ``sequence.json``."""
    bdir = Path(backup_dir) if backup_dir is not None else _default_backup_dir()
    policies = _read_sequence_policies(bdir / "sequence.json")
    return {slot: prio for slot, (prio, _thr) in sorted(policies.items())}


def _validate_priority_arg(priority: int | None) -> tuple[bool, int | None, str]:
    """Validate *priority* is ``None`` or an integer in ``0..1000``."""
    if priority is None:
        return True, None, ""
    if isinstance(priority, bool):
        return False, None, "priority must be an integer between 0 and 1000 (not bool)"
    if isinstance(priority, int):
        val = priority
    elif isinstance(priority, str):
        text = priority.strip()
        if not re.fullmatch(r"[+-]?\d+", text):
            return False, None, f"priority must be an integer between 0 and 1000, got {priority!r}"
        val = int(text)
    else:
        return False, None, f"priority must be an integer between 0 and 1000, got {priority!r}"
    if not (ACCOUNT_PRIORITY_MIN <= val <= ACCOUNT_PRIORITY_MAX):
        return (
            False,
            None,
            f"priority must be between {ACCOUNT_PRIORITY_MIN} and {ACCOUNT_PRIORITY_MAX}, got {val}",
        )
    return True, val, ""


def set_account_priority(
    slot: int | str,
    priority: int | None,
    *,
    backup_dir: Path | None = None,
    switcher: Any | None = None,
) -> tuple[bool, str]:
    """Set or unset (``None`` / ``0``) priority tier (``0..1000``) for *slot*.

    Uses upstream ``switcher.set_account_priority`` when supplied/available,
    otherwise persists atomically to ``<backup_dir>/sequence.json`` in
    upstream's exact format (popping ``"priority"`` when unset/0).
    """
    if isinstance(slot, bool):
        return False, f"invalid account slot: {slot!r}"
    if isinstance(slot, int):
        if slot < 1:
            return False, f"account slot must be >= 1, got {slot}"
        slot_str = str(slot)
    else:
        slot_str = str(slot or "").strip()
        if not slot_str or (slot_str.lstrip("-").isdigit() and int(slot_str) < 1):
            return False, f"invalid account slot: {slot!r}"

    valid, norm_prio, err = _validate_priority_arg(priority)
    if not valid:
        return False, err

    effective = 0 if norm_prio is None else norm_prio
    action_label = "unset (0)" if effective == 0 else str(effective)

    # Prefer upstream switcher API when explicitly passed or when targeting the
    # default backup root on claude-swap v0.29+.
    live_switcher = switcher
    if live_switcher is None and backup_dir is None:
        try:
            sw_mod = importlib.import_module("claude_swap.switcher")
            cls = getattr(sw_mod, "ClaudeAccountSwitcher", None)
            if cls is not None and callable(getattr(cls, "set_account_priority", None)):
                live_switcher = cls()
        except Exception:
            live_switcher = None

    if live_switcher is not None and callable(getattr(live_switcher, "set_account_priority", None)):
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                try:
                    live_switcher.set_account_priority(slot_str, norm_prio)
                except TypeError:
                    if norm_prio is None:
                        live_switcher.set_account_priority(slot_str, 0)
                    else:
                        raise
            return True, f"slot {slot_str} priority set to {action_label}"
        except Exception as exc:
            return False, f"could not set priority for slot {slot_str}: {exc}"

    bdir = Path(backup_dir) if backup_dir is not None else _default_backup_dir()
    seq_path = bdir / "sequence.json"
    try:
        data = json.loads(seq_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return False, f"no managed accounts found ({seq_path} missing)"
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        return False, f"could not read {seq_path}: {exc}"
    if not isinstance(data, dict):
        return False, f"malformed {seq_path}: expected JSON object"
    accounts = data.get("accounts")
    if not isinstance(accounts, dict) or slot_str not in accounts:
        return False, f"account slot {slot_str} not found"
    record = accounts.get(slot_str)
    if not isinstance(record, dict):
        return False, f"account slot {slot_str} record is malformed"

    if effective == 0:
        record.pop("priority", None)
    else:
        record["priority"] = effective
    data["lastUpdated"] = dt.datetime.now(dt.timezone.utc).isoformat()
    try:
        _atomic_write_json_file(seq_path, data)
    except Exception as exc:
        return False, f"could not write {seq_path}: {exc}"
    return True, f"slot {slot_str} priority set to {action_label}"


# ---------------------------------------------------------------------------
# The claude_swap backend, imported lazily and defensively
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Backend:
    """The handful of ``claude_swap`` entry points this adapter uses.

    Resolved once, lazily, so importing this module never fails when
    ``claude_swap`` is missing (tests, CI) and so an upstream rename surfaces as
    one recorded error instead of an import-time crash.
    """

    switcher: Any
    snapshot_source: Any
    engine_cls: Any
    load_policy: Callable[[Path], Any]
    settings_path: Callable[[Path], Path]
    write_json: Callable[[Path, dict], None]
    fresh_reset_strings: Callable[[Mapping[str, Any]], Any]
    roll_weekly: Callable[[Any, float], Any]
    sentinel_notes: Mapping[str, str]
    schema_version: int
    backup_dir: Path
    state_filename: str
    """Name of claude-swap's autoswitch state file inside ``backup_dir``.

    Taken from upstream rather than hardcoded so a rename lands here as a
    missing quarantine alert, not as a silently wrong path.
    """
    settings_write_path: Callable[[Path], Path] | None = None
    """Upstream ``settings_write_path`` (claude-swap 1.3+, #494), defaulting to
    ``settings_path`` on older releases."""
    error_notes: Mapping[str, str] | None = None
    """Optional upstream ``ERROR_NOTES`` map (claude-swap v1.1+)."""
    window_reset_passed: Callable[[Any, float | None], bool] | None = None
    """Upstream ``oauth.window_reset_passed`` (claude-swap 1.3+, #625)."""
    sentinel_note: Callable[[str, str | int | None], str] | None = None
    """Upstream ``switcher.sentinel_note`` (claude-swap 1.3+, #628)."""


def _identity_roll(window: Any, _now: float) -> Any:
    """Fallback for the weekly roll-forward: leave the window untouched."""
    return window


def _import_backend(switcher: Any | None) -> _Backend:
    """Import ``claude_swap`` and build the backend handle.

    Raises whatever the import or the switcher's construction raises; the only
    caller wraps this and records the failure.
    """
    from claude_swap.autoswitch import STATE_FILENAME, AutoSwitchEngine
    from claude_swap.oauth import fresh_reset_strings
    from claude_swap.settings import (
        SETTINGS_SCHEMA_VERSION,
        atomic_write_json,
        load_settings,
        settings_path,
    )
    from claude_swap.snapshot_source import SnapshotSource
    from claude_swap.switcher import SENTINEL_NOTES, ClaudeAccountSwitcher

    # Warn — never refuse — when running against an untested claude-swap
    # major/minor, so a silent good-but-degraded state after `uv tool upgrade`
    # has a log line.
    try:
        from importlib.metadata import version as _dist_version

        _cs_version = _dist_version("claude-swap")
        if not _cs_version.startswith(_TESTED_CLAUDE_SWAP_PREFIX):
            LOGGER.warning(
                "claude-swap %s is outside the tested %sx range — the "
                "accounts adapter may silently degrade; re-verify the menu "
                "after upstream upgrades",
                _cs_version,
                _TESTED_CLAUDE_SWAP_PREFIX,
            )
    except Exception:  # pragma: no cover - metadata is best-effort
        pass

    # claude-swap 1.3+ (#625) removed private `menubar._rolled_weekly_window`
    # and replaced it with public `oauth.window_reset_passed`: windows past
    # `resets_at` keep their raw stored data and are marked expired rather than
    # fabricating a rolled 0%. On <1.3 releases where `window_reset_passed` is
    # absent, silently adopt the legacy helper when present.
    window_reset_passed_fn: Callable[[Any, float | None], bool] | None
    try:
        from claude_swap.oauth import window_reset_passed as _upstream_reset_passed

        window_reset_passed_fn = (
            _upstream_reset_passed if callable(_upstream_reset_passed) else None
        )
    except ImportError:
        window_reset_passed_fn = None

    roll_weekly: Callable[[Any, float], Any] = _identity_roll
    if window_reset_passed_fn is None:
        try:
            _menubar_mod = importlib.import_module("claude_swap.menubar")
            _legacy_roll = getattr(_menubar_mod, "_rolled_weekly_window", None)
            if callable(_legacy_roll):
                roll_weekly = _legacy_roll
        except Exception:
            pass

    write_path_fn: Callable[[Path], Path]
    try:
        from claude_swap.settings import settings_write_path as _upstream_write_path

        write_path_fn = (
            _upstream_write_path if callable(_upstream_write_path) else settings_path
        )
    except ImportError:
        write_path_fn = settings_path

    sentinel_note_fn: Callable[[str, str | int | None], str] | None
    try:
        from claude_swap.switcher import sentinel_note as _upstream_sentinel_note

        sentinel_note_fn = (
            _upstream_sentinel_note if callable(_upstream_sentinel_note) else None
        )
    except ImportError:
        sentinel_note_fn = None

    live = switcher if switcher is not None else ClaudeAccountSwitcher()
    return _Backend(
        switcher=live,
        snapshot_source=SnapshotSource(live),
        engine_cls=AutoSwitchEngine,
        load_policy=load_settings,
        settings_path=settings_path,
        write_json=atomic_write_json,
        fresh_reset_strings=fresh_reset_strings,
        roll_weekly=roll_weekly,
        sentinel_notes=dict(SENTINEL_NOTES),
        schema_version=int(SETTINGS_SCHEMA_VERSION),
        backup_dir=Path(live.backup_dir),
        state_filename=str(STATE_FILENAME),
        settings_write_path=write_path_fn,
        error_notes=_load_upstream_error_notes(),
        window_reset_passed=window_reset_passed_fn,
        sentinel_note=sentinel_note_fn,
    )


# ---------------------------------------------------------------------------
# The adapter
# ---------------------------------------------------------------------------


class SwapAccountSource:
    """:class:`~cc_usage_widget.contracts.AccountSource` over ``claude_swap``.

    Args:
        settings: our widget settings - a mapping or a ``state.SettingsStore``.
            Only ``autoswitch_enabled`` is read, as the first-run default for
            the toggle. When a store is passed, the toggle is mirrored back
            into it so our file and claude-swap's stay in agreement.
        switcher: an existing ``ClaudeAccountSwitcher`` to adopt. Tests inject a
            fake here; production leaves it ``None`` so one is constructed.
        logger: destination for degradation warnings.
    """

    def __init__(
        self,
        *,
        settings: Any = None,
        switcher: Any | None = None,
        logger: logging.Logger | None = None,
    ) -> None:
        self._log = logger or LOGGER
        self._settings_obj = settings
        self._injected_switcher = switcher

        # One lock guards every piece of adapter state below. Held only for
        # bookkeeping, never across a blocking claude-swap call.
        self._lock = threading.RLock()
        # Non-reentrant: the in-flight guard for a snapshot pass.
        self._take_lock = threading.Lock()

        defaults = normalize_settings(_as_mapping(settings))
        self._fallback_enabled: bool = bool(defaults["autoswitch_enabled"])

        self._backend: _Backend | None = None
        self._backend_retry_at: float = 0.0
        self._last_error: str | None = None

        self._snapshot: Any | None = None
        self._snapshot_at: float = 0.0
        self._wake_pending: bool = False

        # Derived per snapshot, for the extras below the protocol.
        self._sentinels: dict[int, str] = {}
        # The STRUCTURED key behind each note ("re-login needed", "api key",
        # ...). Kept beside the prose so the menu classifies on a stable
        # identifier instead of substring-matching upstream's wording.
        self._sentinel_kinds: dict[int, str] = {}
        # Keychain 5s timeout debouncing: slots previously observed healthy
        # require 2 consecutive distinct snapshots with transient keychain
        # sentinels ("no credentials" / "keychain unavailable") before surfacing,
        # preventing transient `security` CLI timeouts from firing false alerts.
        self._healthy_slots: set[int] = set()
        self._no_cred_streak: dict[int, int] = {}
        self._last_debounced_snapshot: Any | None = None
        self._policy_cache_stamp: Any = None
        # All-exhausted WARNING dedupe: holds an _episode_key(), NOT a
        # raw line (the line's timestamp jitters). See _drain_events.
        self._last_exhausted_key: str | None = None
        self._last_exhausted_warn_at: float = 0.0
        # The engine's standing verdict for the menu bar (see _drain_events).
        self._alert: tuple[str, str] | None = None
        # no-viable-target WARNING dedupe, same shape as _last_exhausted_key:
        # the engine re-emits the event every blocked tick.
        self._last_no_target_key: str | None = None
        # ((st_ino, st_mtime_ns, st_size), parsed) of claude-swap's autoswitch
        # state, so every reader of that file costs one stat in the steady state.
        self._state_cache: tuple[_FileStamp | None, Mapping[str, Any] | None] = (None, None)
        # Previous pass's active slot, and the slot a switch WE made is expected
        # to land on (consumed by the next pass). Together these are the whole
        # external-switch detector: claude-swap re-derives the active login from
        # ~/.claude.json every pass, so a switch another actor made is visible -
        # but only if something compares two passes (2026-09-01: three ghost
        # flips tonight left no line anywhere).
        self._last_active_number: str | None = None
        self._expect_active: str | None = None
        # The widget's OWN verdict, kept apart from the engine's `_alert`: an
        # ordinary no-switch tick clears `_alert` (correctly - the engine moved
        # on), and in the first cut that took this verdict with it within 60 s
        # (review 2026-09-01). Only a widget-made switch retracts it.
        self._external_alert: tuple[str, str] | None = None
        # swap-3 flip forensics, all in memory. Wall clock of the previous
        # completed pass (the window a flip happened in); the parsed switch
        # lines of claude-swap.log's tail keyed on its mtime; ghost flips
        # per target slot, aged out by GHOST_FLIP_WINDOW_SECONDS; and the
        # standing "login fight" as (slot, line), re-validated against that
        # window on every read. `_wall` is the clock for all of it (tests swap it).
        self._wall: Callable[[], float] = time.time
        self._last_pass_wall: float | None = None
        self._swap_log_cache: tuple[tuple[int, int], tuple[tuple[float, str, str], ...]] | None = None
        self._ghost_flips: dict[str, deque[float]] = {}
        self._login_fight: tuple[str, str] | None = None
        # swap-1: slot -> (HTTP status or error code, fetched_at) of the last
        # qualifying refusal seen, so the hourly 429 upstream's backoff
        # interleaves with the 403s (slot 6: four 403s, then an hour of 429)
        # does not blink the note off. Holds only while the slot is still
        # failing and has had no good fetch since; in memory only.
        self._fetch_failing_seen: dict[int, tuple[int | str, Any]] = {}
        self._switchable: frozenset[int] = frozenset()
        self._alias_by_slot: dict[int, str] = {}
        self._rows_cache: tuple[AccountRow, ...] = ()
        self._handoff_armed: bool = False
        self._guard_hold_started_at: float = 0.0
        self._manual_hold_until: float = 0.0
        self._bypass_guard_once: bool = False
        self._active_stale_held_count: int = 0
        self._active_stale_hold_logged_key: str | None = None
        # (active account, wall time its reading first went 429-blind below its
        # switch line); the hold's cap is measured from it.
        self._active_stale_blind_since: tuple[str, float] | None = None
        self._active_stale_cap_logged_key: str | None = None
        self._scoped_fallback_excluded: tuple[str, ...] = ()
        self._fable_burn: dict[int, _FableBurnSample] = {}
        # Session ownership (F6/F8). Registry records the worker last read for the
        # default profile, with the monotonic time of that read; the standing
        # account-choice verdict as (kind, line, wall); fleet rows the app fed us.
        self._registry_stash: tuple[float, tuple[Mapping[str, Any], ...]] | None = None
        # (verdict, wall time it was raised): the structured account-choice alert.
        self._ownership_choice: tuple[AccountChoice, float] | None = None
        # Whether the last successful `_attempt_switch` moved the default login
        # (False only for claude-swap's "already-active").
        self._last_switch_moved = True
        self._ownership_reread_cache: tuple[float, int] | None = None
        self._fleet_sessions: tuple[Any, ...] = ()
        self._last_switch_wall: float = 0.0
        # Compaction boundary: where .compact_marks.jsonl was read up to
        # (inode, offset), the last .compact_armed.json content published (sans ts),
        # and the override directory tests point both files at.
        self._compact_home: Path | None = None
        self._marks_pos: tuple[int | None, int] | None = None
        self._marks_last_ts: float = 0.0
        self._marks_last_ts_raw: frozenset[bytes] = frozenset()
        self._armed_published: dict[str, Any] | None = None
        self._last_sampled_snapshot: Any | None = None
        self._rows_cache_snapshot: Any | None = None
        self._identities_cache: tuple[_FileStamp | None, dict[int, tuple[str, str]]] = (None, {})
        self._sequence_policy_cache: tuple[
            _FileStamp | None, dict[int, tuple[int, float | None]]
        ] = (None, {})
        # Stored-login plan per config backup, keyed by path and re-read only
        # when the file's (st_ino, st_mtime_ns, st_size) moves: the file is
        # ~190 KB and a switch rewrites it, the plan inside almost never changes.
        self._plan_cache: dict[Path, tuple[_FileStamp, str | None]] = {}
        # (email, organisation) of a signed-in login no slot holds, from the
        # last pass; None while the live login is a slot's (or there is none).
        self._unmanaged_login: tuple[str, str] | None = None

        self._engine: Any | None = None
        self._engine_policy_mtime: Any | None = None
        self._policy_threshold: float | None = None  # W4
        self._policy_models_cache: tuple[str, ...] = ()  # UX-1a
        self._policy_strategy: str | None = None
        self._next_tick_at: float = 0.0

        self._warned_main_thread = False

        self._events: list[Any] = []
        self._event_lock = threading.Lock()
        self._event_log: deque[str] = deque(maxlen=_EVENT_LOG_LIMIT)

        # (((ino, mtime_ns, size) for settings.json & settings.local.json), enabled|None)
        self._enabled_cache: (
            tuple[tuple[_FileStamp | None, _FileStamp | None], bool | None] | None
        ) = None

        # Set once a write to claude-swap's settings.json has failed; from then
        # on `autoswitch_enabled()` trusts `_fallback_enabled` instead of the
        # file it could not update.
        self._enabled_write_failed = False

    # -- diagnostics --------------------------------------------------------

    @property
    def last_error(self) -> str | None:
        """Why the last claude-swap interaction degraded, or ``None``.

        Cleared by the next successful snapshot pass. ``app.py`` renders this
        under :data:`ACCOUNTS_UNAVAILABLE` so a failure is visible rather than
        silent (Rule 12).
        """
        with self._lock:
            return self._last_error

    @property
    def available(self) -> bool:
        """Whether we have usable account data.

        False means the menu must render :data:`ACCOUNTS_UNAVAILABLE`: either
        ``claude_swap`` could not be reached at all, or no snapshot has ever
        succeeded. A *stale* snapshot still counts as available - it is
        age-annotated per row instead (SPEC 4.3).
        """
        with self._lock:
            return self._snapshot is not None

    def _record_error(self, what: str, exc: BaseException | None = None) -> None:
        """Store and log one degradation reason. Never raises."""
        message = f"{what}: {type(exc).__name__}: {exc}" if exc is not None else what
        with self._lock:
            first = self._last_error != message
            self._last_error = message
        if first:
            self._log.warning("accounts: %s", message)
        else:
            self._log.debug("accounts: %s", message)

    # -- backend ------------------------------------------------------------

    def _backend_or_none(self) -> _Backend | None:
        """The backend handle, importing it on first use.

        A failure is recorded and retried no sooner than
        :data:`_BACKEND_RETRY_S` later, so a locked Keychain at launch heals
        itself and a genuinely broken install does not spin.
        """
        with self._lock:
            if self._backend is not None:
                return self._backend
            if time.monotonic() < self._backend_retry_at:
                return None
            self._backend_retry_at = time.monotonic() + _BACKEND_RETRY_S
        try:
            backend = _import_backend(self._injected_switcher)
        except ImportError:
            # The overwhelmingly common case on someone else's machine:
            # claude-swap simply is not installed. That is a normal
            # configuration, not a fault, so say so in plain words instead of
            # showing a raw Python exception in the menu. Cost tracking works
            # without it; only the account section needs it.
            self._record_error(
                "claude-swap not installed - account features are off "
                "(cost tracking still works)"
            )
            return None
        except Exception as exc:
            # A real failure: claude-swap IS present but unusable (locked
            # Keychain, corrupt state, upstream rename). Keep the cause.
            self._record_error("claude-swap unavailable", exc)
            return None
        with self._lock:
            self._backend = backend
        self._log.debug("accounts: claude-swap backend ready (%s)", backend.backup_dir)
        return backend

    # -- AccountSource: reads ----------------------------------------------

    def invalidate_min_interval(self) -> None:
        """Bypass the 5 s refresh floor on the next ``refresh(force=False)``.

        Called by the worker on explicit external ``SIGUSR1`` wakes (e.g.
        ``bswap 2``, ``bswap enable``) so CLI mutations reflect in ``<250 ms``
        even when a normal background tick ran seconds earlier, without
        altering :attr:`_snapshot_at` or forcing a full network poll.
        """
        with self._lock:
            self._wake_pending = True

    def refresh(self, *, force: bool = False, wake_engine: bool = True) -> None:
        """Re-read claude-swap's usage store.

        ``force=False`` respects claude-swap's own pacing (the store decides
        network eligibility; we only add a small floor between passes).
        ``force=True`` backs the ``Refresh now`` menu item and asks the store
        for a full pass - which is still capped by its serve TTL, so it is
        honest about not being able to conjure fresher data.

        Blocking. Never raises: a failed pass leaves the previous snapshot in
        place and records :attr:`last_error`.
        """
        backend = self._backend_or_none()
        if backend is None:
            return

        now = time.monotonic()
        with self._lock:
            wake_pending = self._wake_pending
            self._wake_pending = False
            if (
                not force
                and not wake_pending
                and self._snapshot is not None
                and (now - self._snapshot_at) < _MIN_TAKE_INTERVAL_S
            ):
                return
            store_only = (self._engine is not None) and not force

        if not self._take_lock.acquire(blocking=False):
            # Another worker is already taking a snapshot; its result lands in
            # the same cache. Queueing here would only serialise Keychain hits.
            return
        try:
            self._sync_cached_policy(backend)
            snapshot = backend.snapshot_source.take(full=force, store_only=store_only)
        except Exception as exc:
            self._record_error("usage snapshot failed", exc)
            return
        finally:
            self._take_lock.release()

        # No active slot: either nobody is signed in, or somebody is and no
        # slot holds that login - the case that pauses the engine and that a
        # switch would park in `cswap unclaimed` (ALERT_UNMANAGED_LOGIN).
        active_now = getattr(snapshot, "active_number", None)
        unmanaged = None if active_now else self._live_unmanaged_login(backend)

        wall_now = self._wall()
        active_at_limit = _snapshot_active_at_limit(snapshot, now=wall_now, backend=backend)
        with self._lock:
            self._unmanaged_login = unmanaged
            previous = self._last_active_number
            # Consumed once, whether or not the active actually moved: an
            # expectation that outlives the pass it was made for would swallow
            # the NEXT external switch to the same slot.
            expected, self._expect_active = self._expect_active, None
            current = getattr(snapshot, "active_number", None)
            current = str(current) if isinstance(current, str) and current else None
            self._last_active_number = current
            self._snapshot = snapshot
            self._snapshot_at = time.monotonic()
            self._last_error = None
            if (wake_engine and force) or active_at_limit:
                self._next_tick_at = 0.0
            since, self._last_pass_wall = self._last_pass_wall, wall_now
        self._record_fable_samples_from_snapshot(snapshot, now=wall_now, backend=backend)
        if not self._note_reverted_switch(expected, current, since=since):
            self._note_external_switch(previous, current, expected, since=since)

    def _live_unmanaged_login(self, backend: _Backend) -> tuple[str, str] | None:
        """``(email, organisation)`` of the signed-in login, read when no slot is active.

        ``has_live_login`` is claude-swap's own test (``~/.claude.json`` names
        an identity); the organisation is read from the same file for the menu
        line only, and a personal plan's default ``"<email>'s Organization"``
        is dropped as noise. Anything unreadable is "no unmanaged login".
        """
        switcher = getattr(backend, "switcher", None)
        has_live = getattr(switcher, "has_live_login", None)
        try:
            if not callable(has_live) or not has_live():
                return None
            config_path = getattr(switcher, "_get_claude_config_path", None)
            path = Path(config_path()) if callable(config_path) else Path.home() / ".claude.json"
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            self._log.debug("accounts: live login unreadable: %r", exc)
            return None
        oauth = data.get("oauthAccount") if isinstance(data, Mapping) else None
        if not isinstance(oauth, Mapping):
            return None
        email = str(oauth.get("emailAddress") or "").strip()
        if not email:
            return None
        org = str(oauth.get("organizationName") or "").strip()
        if org.endswith("'s Organization"):
            org = ""
        return email, org

    def unmanaged_login(self) -> str | None:
        """``pat@example.com (Acme)`` while a signed-in login is in no slot, else ``None``."""
        with self._lock:
            login = self._unmanaged_login
        if login is None:
            return None
        email, org = login
        return f"{email} ({org})" if org else email

    def _unmanaged_alert(self) -> tuple[str, str] | None:
        """:data:`ALERT_UNMANAGED_LOGIN` with the login named, or ``None``."""
        who = self.unmanaged_login()
        if who is None:
            return None
        # Fits the menu's 140-character alert line with a 30-character login.
        return (
            ALERT_UNMANAGED_LOGIN,
            f"{who} isn't in the pool: auto-switch is paused and switching away "
            "parks it. Add it (menu below) or run cswap add",
        )

    def add_live_login(self) -> bool:
        """Put the signed-in login into the pool - ``cswap add``. True on success.

        claude-swap's own add path does the checking: it refuses a credential
        that is not the account ``~/.claude.json`` names, and an identity that
        is already in the pool is refreshed in place (which is also how a
        ``re-login needed`` slot is cured) rather than duplicated. It prints for
        a terminal; that text goes to the log instead.
        """
        backend = self._backend_or_none()
        if backend is None:
            return False
        printed = io.StringIO()
        try:
            with contextlib.redirect_stdout(printed):
                backend.switcher.add_account(slot=None, assume_yes=True)
        except Exception as exc:
            self._record_error("adding the signed-in login to the pool failed", exc)
            return False
        said = _ANSI_RE.sub("", printed.getvalue()).strip() or "signed-in login added"
        LOGGER.info("accounts: add signed-in login -> %s", said)
        with self._lock:
            self._event_log.append(f"{_stamp()} {said}")
            self._unmanaged_login = None
        self.refresh(force=True)
        return True

    def _note_reverted_switch(
        self, expected: str | None, current: str | None, *, since: float | None = None
    ) -> bool:
        """Report a switch of ours that did not survive to this pass (swap-2).

        ``expected`` is the slot an engine or menu switch just landed on. If a
        completed pass reads a DIFFERENT active slot, something put the old
        login back in between - on 2026-09-24 twice within a minute, while the
        recent-events block claimed the switch had happened. The one-shot
        expectation used to be consumed here without a word. Returns whether
        it reported, so the external-switch check does not report it twice.

        The revert is itself a flip, classified like any other (swap-3): with
        no ``Switched from account {expected} to {current}`` line in
        claude-swap.log it is a config-only rewrite and counts toward the
        login fight - on 2026-09-24 the engine's 1 -> 5 at 20:24:38 was put
        back to 1 by 20:25:37, before any pass saw slot 5, and a revert that
        skipped the ghost counter could hold the fight alert back.
        """
        if expected is None or expected == _ANY_SLOT or current is None:
            return False
        if current == expected:
            return False
        LOGGER.warning(
            "accounts: switch to %s did not stick: active is %s (reverted "
            "before the next pass)",
            expected,
            current,
        )
        if self._classify_flip(expected, current, since) == "ghost":
            self._note_ghost_flip(expected, current, reverted=True)
            return True
        line = f"{_stamp()} switch →{expected} reverted to {current}"
        with self._lock:
            self._event_log.append(line)
            self._external_alert = (ALERT_EXTERNAL_SWITCH, line)
        return True

    def _note_external_switch(
        self,
        previous: str | None,
        current: str | None,
        expected: str | None,
        *,
        since: float | None = None,
    ) -> None:
        """Report an active-account change the widget did not cause.

        Called once per completed snapshot pass. Silent unless *all* of these
        hold, because a false "someone else switched" is worse than none:

        * both passes knew which slot was active (the first pass after start
          has no ``previous`` - we cannot say who moved it, so we do not);
        * the slot actually changed;
        * no switch of ours is outstanding - an engine ``switch`` event drained
          in this pass, or a manual switch recorded by :meth:`switch_to`, both
          of which set ``_expect_active`` to the slot they aimed at.

        The alert stands until the widget itself switches again (an engine
        switch or a menu click clears it); it is deliberately NOT cleared by a
        later quiet tick, because "another actor is driving this login" stays
        true until we take the wheel back.
        """
        if previous is None or current is None or current == previous:
            return
        if expected is not None and expected in (current, _ANY_SLOT):
            return
        # swap-3: WHO moved it decides the remedy. A real `cswap` switch logs
        # "Switched from account X to Y" in claude-swap.log; a running Claude
        # Code session rewriting ~/.claude.json to its own login logs nothing
        # (2026-09-24: six flips to account 1, none logged). Unknown (log
        # unreadable) keeps the generic verdict - never a guess.
        verdict = self._classify_flip(previous, current, since)
        if verdict == "ghost":
            self._note_ghost_flip(previous, current)
            return
        if verdict == "cswap" and self._consume_cli_switch_marker(current):
            target_lbl = self._alias_or_slot(current)
            LOGGER.info("accounts: active %s -> %s (bswap CLI switch)", previous, current)
            with self._lock:
                self._event_log.append(f"{_stamp()} bswap \u2192 {target_lbl}")
                self._external_alert = None
            return
        LOGGER.warning(
            "accounts: active changed outside the widget: %s -> %s (%s)",
            previous,
            current,
            "claude-swap.log records it: another cswap actor"
            if verdict == "cswap"
            else "no engine or manual switch; a running session's token "
            "refresh or another cswap actor",
        )
        line = f"{_stamp()} active {previous}\u2192{current} (external)"
        with self._lock:
            self._event_log.append(line)
            self._external_alert = (ALERT_EXTERNAL_SWITCH, line)

    def _consume_cli_switch_marker(self, current: str) -> bool:
        """Return True if ``.bswap_switch_marker`` inside ``backup_dir`` proves
        an intentional ``bswap`` CLI switch onto *current* within the last minute."""
        backend = self._backend_or_none()
        if backend is None:
            return False
        try:
            marker = Path(backend.backup_dir) / _CLI_SWITCH_MARKER_NAME
            if not marker.is_file():
                return False
            raw = json.loads(marker.read_text(encoding="utf-8"))
            try:
                marker.unlink()
            except OSError:
                pass
            if not isinstance(raw, Mapping):
                return False
            ts = float(raw.get("ts", 0.0) or 0.0)
            target = str(raw.get("target") or "*")
            if abs(self._wall() - ts) > _CLI_SWITCH_MARKER_MAX_AGE_S:
                return False
            return target in ("*", current)
        except Exception:
            return False

    def _alias_or_slot(self, slot: str) -> str:
        """Display alias of *slot* from the last built rows, else ``account-N``."""
        with self._lock:
            alias = self._alias_by_slot.get(_safe_int(slot, default=-1))
        return alias or f"account-{slot}"

    def _note_ghost_flip(
        self, previous: str, current: str, *, reverted: bool = False
    ) -> None:
        """Report a config-only flip; at the fight count, a standing alert.

        Never pauses the engine: the flip is reported, the engine's repair is
        still its own call. The per-slot deque is in memory only and ages out
        by :data:`GHOST_FLIP_WINDOW_SECONDS`. ``reverted`` marks a flip that
        undid a switch of ours before a pass saw it (``previous`` is then the
        slot we switched to); the per-flip line says so.
        """
        now = self._wall()
        target, holder = self._alias_or_slot(current), self._alias_or_slot(previous)
        with self._lock:
            flips = self._ghost_flips.setdefault(current, deque())
            while flips and now - flips[0] > GHOST_FLIP_WINDOW_SECONDS:
                flips.popleft()
            flips.append(now)
            count = len(flips)
        LOGGER.warning(
            "accounts: active changed outside the widget: %s -> %s (config-only: "
            "no cswap switch in claude-swap.log; a running Claude Code session "
            "rewrote ~/.claude.json) [%d in the last hour onto %s]",
            previous,
            current,
            count,
            current,
        )
        undone = f"switch \u2192{previous} reverted: " if reverted else ""
        line = (
            f"{_stamp()} {undone}~/.claude.json rewritten to {target} by a running "
            f"Claude Code session; keychain still holds {holder}"
        )
        fight: tuple[str, str] | None = None
        if count >= GHOST_FLIP_FIGHT_COUNT:
            line = (
                f"{_stamp()} {LOGIN_FIGHT_MARK} running Claude Code sessions restored "
                f"{target} (slot {current}) {count}\u00d7 in the last hour "
                f"(~/.claude.json rewritten; keychain still holds {holder}). Fix: "
                f"per-terminal profiles (`cswap map <N> <dir>` + `cswap run <N> "
                f"--share-history`), or restart sessions started before the last "
                f"switch"
            )
            fight = (current, line)
        with self._lock:
            self._event_log.append(line)
            self._external_alert = (ALERT_GHOST_FLIP, line)
            if fight is not None:
                self._login_fight = fight

    def _standing_login_fight(self) -> tuple[str, str] | None:
        """The login-fight alert while its window still holds the count.

        It must outlive the engine's own repair switch (which retracts the
        per-flip alert within a minute), and must end on its own once the
        flips age out - so it is re-validated on every read, not remembered.
        """
        now = self._wall()
        with self._lock:
            fight = self._login_fight
            if fight is None:
                return None
            flips = self._ghost_flips.get(fight[0], deque())
            while flips and now - flips[0] > GHOST_FLIP_WINDOW_SECONDS:
                flips.popleft()
            if len(flips) >= GHOST_FLIP_FIGHT_COUNT:
                return (ALERT_GHOST_FLIP, fight[1])
            self._login_fight = None
            return None

    def _classify_flip(
        self, previous: str, current: str, since: float | None
    ) -> str | None:
        """``"cswap"``, ``"ghost"``, or ``None`` when the log cannot say.

        Reads only the last :data:`_SWAP_LOG_TAIL_BYTES` of claude-swap.log,
        and only when its mtime changed since the last read; the parsed switch
        lines are cached against that mtime. A line ``Switched from account
        {previous} to {current}`` stamped inside the interval since the last
        completed pass (\u00b1 :data:`_SWAP_LOG_SLACK_S`) means a cswap actor.
        """
        try:
            backend = self._backend_or_none()
            if backend is None:
                return None
            path = Path(backend.backup_dir) / _SWAP_LOG_NAME
            st = path.stat()
            stamp = (st.st_ino, st.st_mtime_ns)
            with self._lock:
                cached = self._swap_log_cache
            if cached is not None and cached[0] == stamp:
                switches = cached[1]
            else:
                switches = _read_switch_lines(path)
                with self._lock:
                    self._swap_log_cache = (stamp, switches)
        except Exception as exc:
            self._log.debug("accounts: claude-swap.log unreadable: %r", exc)
            return None
        now = self._wall()
        low = (since if since is not None else now) - _SWAP_LOG_SLACK_S
        high = now + _SWAP_LOG_SLACK_S
        in_window = [
            (when, source, target)
            for when, source, target in switches
            if low <= when <= high
        ]
        for _when, source, target in in_window:
            if source == previous and target == current:
                return "cswap"
        # Connected forward chain (e.g. 1 -> 2 then 2 -> 3 between 60s passes).
        # Starting strictly from {previous} guarantees an opposite repair line
        # (e.g. 1 -> 5) can never mask a 5 -> 1 ghost flip.
        reachable: set[str] = {previous}
        for _when, source, target in sorted(in_window, key=lambda item: item[0]):
            if source in reachable:
                if target == current:
                    return "cswap"
                reachable.add(target)
        return "ghost"

    def rows(self) -> tuple[AccountRow, ...]:
        """All accounts, ordered by :attr:`AccountRow.slot` ascending.

        Refreshes first when there is no snapshot yet or the cached one is
        older than :data:`_ROWS_MAX_AGE_S`, so a caller that only ticks
        ``rows()`` still sees live data. Returns ``()`` when claude-swap is
        unavailable - the caller renders :data:`ACCOUNTS_UNAVAILABLE`.

        **It will not stall the AppKit main thread.** Called from there with a
        cached snapshot in hand, it serves that snapshot however old it is
        rather than taking a blocking pass - the rows carry
        :attr:`AccountRow.usage_age_seconds`, so ageing data is visible in the
        menu (SPEC 4.3) instead of freezing the menu bar (SPEC 2.3). A caller
        on the main thread must therefore drive :meth:`refresh` from its
        background worker; the first such call is logged as a warning.
        """
        now = time.monotonic()
        with self._lock:
            snapshot = self._snapshot
            age = now - self._snapshot_at
        if snapshot is None or age > _ROWS_MAX_AGE_S:
            # The thread test dominates, and deliberately so. Testing
            # `snapshot is not None and _on_main_thread()` inverted the guard for
            # the case it most needs to cover: with no snapshot yet - i.e. the
            # first call, at launch - a main-thread caller fell through to the
            # blocking `refresh()` and froze the menu bar for a Keychain
            # subprocess plus up to three usage-API requests. Never refresh from
            # the main thread; an empty tuple that fills in a second later is the
            # correct answer there (SPEC 2.3).
            if _on_main_thread():
                self._warn_main_thread_rows(age)
            else:
                self.refresh()
                with self._lock:
                    snapshot = self._snapshot
        if snapshot is None:
            return ()
        return self._build_rows(snapshot)

    def _warn_main_thread_rows(self, age: float) -> None:
        """Warn once that a stale snapshot was served to the main thread."""
        with self._lock:
            first = not self._warned_main_thread
            self._warned_main_thread = True
        if first:
            with self._lock:
                have = self._snapshot is not None
            self._log.warning(
                "accounts: rows() called on the AppKit main thread (%s); refusing "
                "to take a blocking snapshot pass there. Call refresh() from the "
                "background worker.",
                f"serving a {age:.0f}s-old snapshot" if have else "no snapshot yet",
            )

    def active(self) -> AccountRow | None:
        """The active account, or ``None`` if none is active."""
        for row in self.rows():
            if row.is_active:
                return row
        return None

    # -- row construction --------------------------------------------------

    def _build_rows(self, snapshot: Any) -> tuple[AccountRow, ...]:
        """Map an ``AccountsSnapshot`` onto our frozen rows.

        Rebuilt on each call rather than cached with the snapshot, because two
        derived values must be current at *render* time, not at fetch time: the
        measurement's age (SPEC 4.3) and the reset clock strings (a string
        formatted an hour ago says the wrong thing). Both come from the same
        stored ``resets_at``/``fetched_at``, so nothing is invented.
        """
        backend = self._backend
        wall_fn = getattr(self, "_wall", time.time)
        now = float(wall_fn()) if callable(wall_fn) else time.time()
        accounts = getattr(snapshot, "accounts", None) or ()
        active_number = getattr(snapshot, "active_number", None)

        _transient_keychain_kinds = ("no credentials", "keychain unavailable")
        rows: list[AccountRow] = []
        sentinels: dict[int, str] = {}
        sentinel_kinds: dict[int, str] = {}
        switchable: set[int] = set()
        aliases: dict[int, str] = {}
        derived_by_slot: list[tuple[AccountRow, tuple[str, str] | None]] = []
        for account in accounts:
            try:
                row = self._build_row(account, active_number, now, backend)
            except Exception as exc:  # one bad account must not blank the menu
                self._log.debug("accounts: skipped an account row: %r", exc)
                continue
            rows.append(row)
            aliases[row.slot] = row.alias
            derived = self._sentinel_note(account, backend)
            if derived is None:
                # swap-1: no upstream word for it, so the refusal is named here.
                derived = self._fetch_failure_note(account, backend)
            derived_by_slot.append((row, derived))
            if row.switchable:
                switchable.add(row.slot)

        rows.sort(key=lambda row: row.slot)
        built = tuple(rows)
        need_sample = False
        suppressed_logs: list[tuple[str, int]] = []
        with self._lock:
            is_new_snapshot = getattr(self, "_last_debounced_snapshot", None) is not snapshot
            for row, derived in derived_by_slot:
                if derived is None and (
                    row.five_hour_pct is not None
                    or row.seven_day_pct is not None
                    or bool(row.scoped_windows)
                ):
                    self._healthy_slots.add(row.slot)
                    self._no_cred_streak.pop(row.slot, None)
                elif (
                    derived is not None
                    and derived[0] in _transient_keychain_kinds
                    and row.slot in self._healthy_slots
                ):
                    if is_new_snapshot:
                        streak = self._no_cred_streak.get(row.slot, 0) + 1
                        self._no_cred_streak[row.slot] = streak
                    else:
                        streak = self._no_cred_streak.get(row.slot, 0)
                    if streak < 2:
                        if is_new_snapshot:
                            suppressed_logs.append((derived[0], row.slot))
                        derived = None
                elif derived is not None and is_new_snapshot:
                    self._no_cred_streak.pop(row.slot, None)
                if derived is not None:
                    kind, note = derived
                    sentinels[row.slot] = note
                    sentinel_kinds[row.slot] = kind
            self._last_debounced_snapshot = snapshot
            self._sentinels = sentinels
            self._sentinel_kinds = sentinel_kinds
            self._switchable = frozenset(switchable)
            self._alias_by_slot = aliases
            self._rows_cache = built
            self._rows_cache_snapshot = snapshot
            if getattr(self, "_last_sampled_snapshot", None) is not snapshot:
                need_sample = True
        for kind_lbl, slot_num in suppressed_logs:
            self._log.debug(
                "accounts: suppressed transient '%s' blip on healthy slot %d",
                kind_lbl,
                slot_num,
            )
        if need_sample:
            self._record_fable_samples_from_snapshot(snapshot, now=now, backend=backend)
        return built

    def _build_row(
        self,
        account: Any,
        active_number: Any,
        now: float,
        backend: _Backend | None,
    ) -> AccountRow:
        """One :class:`AccountRow` from one ``AccountSnapshot``."""
        slot = _safe_int(getattr(account, "number", ""))
        email = str(getattr(account, "email", "") or "")
        alias = str(getattr(account, "alias", "") or "").strip() or _alias_from_email(
            email, slot
        )
        is_active = bool(getattr(account, "is_active", False)) or (
            isinstance(active_number, str)
            and active_number != ""
            and str(getattr(account, "number", "")) == active_number
        )

        entry = getattr(account, "usage", None)
        last_good = getattr(entry, "last_good", None)
        if not isinstance(last_good, Mapping):
            last_good = None

        roll = (getattr(backend, "roll_weekly", None) if backend is not None else None) or _identity_roll
        five_hour = _window(last_good, "five_hour")
        # Weekly windows only: the 5-hour window has no fixed weekly cadence to
        # roll forward from, so upstream never rolls it either.
        raw_seven_day = _window(last_good, "seven_day")
        seven_day = _safe_roll(roll, raw_seven_day, now)

        # swap-1: a window whose reset already passed describes a window that
        # has ENDED. Judged on what is shown (post-roll): upstream's roll turns
        # a passed weekly reset into an honest 0% for a slot that is being
        # polled - but for a slot whose fetches keep failing that 0% is as
        # unverified as the old figure, so the RAW reset counts there too.
        failing = self._fetch_failing(slot, entry) is not None

        def ended(shown: Any, raw: Any) -> bool:
            return _window_reset_passed(shown, now, backend) or (
                failing and _window_reset_passed(raw, now, backend)
            )

        expired: list[str] = []
        if ended(five_hour, five_hour):
            expired.append("five_hour")
        if ended(seven_day, raw_seven_day):
            expired.append("seven_day")

        scoped_windows: list[tuple[str, Pct]] = []
        scoped_resets: list[tuple[str, str]] = []
        # The ROLLED scoped windows, kept for pace: compute_pace needs resets_at
        # and pct from the same post-roll view the percentages came from.
        scoped_rolled: list[tuple[str, Any]] = []
        raw_scoped = last_good.get("scoped") if last_good is not None else None
        if isinstance(raw_scoped, (list, tuple)):
            for raw in raw_scoped:
                if not isinstance(raw, Mapping):
                    continue
                window = _safe_roll(roll, raw, now)
                name = window.get("name") if isinstance(window, Mapping) else None
                pct = _pct(window)
                if not isinstance(name, str) or not name or pct is None:
                    continue
                scoped_windows.append((name, pct))
                scoped_rolled.append((name, window))
                if ended(window, raw) and name not in expired:
                    expired.append(name)
                clock = self._reset_clock(window, backend)
                if clock:
                    scoped_resets.append((name, clock))

        # F2a: extra-usage spend, read-only from the same cached lastGood.
        raw_spend = last_good.get("spend") if last_good is not None else None
        spend = _spend(raw_spend)
        spend_resets_at = (
            self._reset_clock(raw_spend, backend)
            if spend is not None and _iso_ts(raw_spend.get("resets_at")) is not None
            else None
        )

        # claude-swap v0.30..v1.2+ live fields: login expiry, subscription plan
        # & lapsed status, priority tier, and per-account switch threshold.
        raw_exp = getattr(account, "login_expires_at", None)
        login_expires_at: float | None = None
        if (
            isinstance(raw_exp, (int, float))
            and not isinstance(raw_exp, bool)
            and math.isfinite(float(raw_exp))
            and float(raw_exp) > 0.0
        ):
            login_expires_at = float(raw_exp)
        elif isinstance(raw_exp, str) and raw_exp.strip():
            parsed_exp = _iso_ts(raw_exp.strip())
            if parsed_exp is not None and parsed_exp > 0.0:
                login_expires_at = parsed_exp

        live_plan, sub_expired = _live_subscription_plan(account)
        plan_type = live_plan if live_plan else self._stored_plan(slot, email, backend)
        plan_expired = bool(sub_expired or getattr(account, "plan_expired", False))

        policy_obj = getattr(account, "policy", None)
        has_policy_priority = policy_obj is not None and hasattr(policy_obj, "priority")
        has_policy_threshold = policy_obj is not None and hasattr(policy_obj, "threshold")
        need_seq = (
            (not has_policy_priority and not hasattr(account, "priority"))
            or (not has_policy_threshold and not hasattr(account, "per_account_threshold"))
        )
        seq_pol = self._sequence_policies(backend).get(slot) if need_seq else None

        raw_priority: Any = None
        if has_policy_priority:
            raw_priority = getattr(policy_obj, "priority", None)
        elif hasattr(account, "priority"):
            raw_priority = getattr(account, "priority", None)
        if raw_priority is None and seq_pol is not None:
            raw_priority = seq_pol[0]
        priority = _coerce_priority(raw_priority)

        raw_per_thr: Any = None
        if has_policy_threshold:
            raw_per_thr = getattr(policy_obj, "threshold", None)
        elif hasattr(account, "per_account_threshold"):
            raw_per_thr = getattr(account, "per_account_threshold", None)
        if raw_per_thr is None and seq_pol is not None:
            raw_per_thr = seq_pol[1]
        per_account_threshold = _coerce_threshold(raw_per_thr)

        return AccountRow(
            slot=slot,
            alias=alias,
            email=email,
            is_active=is_active,
            # Upstream's `switchable` means "this slot has BOTH stored
            # credentials and a config backup", i.e. it can be activated
            # without re-adding the account (switcher._account_is_switchable).
            # AccountRow.switchable is the ONLY thing that makes a row
            # clickable, and it was never populated here: a slot claude-swap
            # cannot activate still rendered as a live menu item whose click
            # was guaranteed to fail. Defaults to True when the attribute is
            # absent, matching this adapter's fail-open policy (a missing
            # upstream field must not disable manual switching).
            switchable=bool(getattr(account, "switchable", True)),
            # Upstream's `cswap disable` flag, carried so the title's room count
            # can skip a slot the engine would never rotate onto.
            disabled=bool(getattr(account, "disabled", False)),
            five_hour_pct=_pct(five_hour),
            seven_day_pct=_pct(seven_day),
            scoped_windows=tuple(scoped_windows),
            five_hour_resets_at=self._reset_clock(five_hour, backend),
            seven_day_resets_at=self._reset_clock(seven_day, backend),
            scoped_resets_at=tuple(scoped_resets),
            usage_age_seconds=_usage_age(entry, now),
            pace_ahead=_pace_ahead(
                entry,
                seven_day,
                scoped_rolled,
                now=now,
                expired_windows=expired,
                backend=backend,
            ),
            expired_windows=tuple(expired),
            spend_used=spend[0] if spend is not None else None,
            spend_limit=spend[1] if spend is not None else None,
            spend_pct=spend[2] if spend is not None else None,
            spend_currency=spend[3] if spend is not None else None,
            spend_resets_at=spend_resets_at,
            plan_type=plan_type,
            org_name=str(getattr(account, "org_name", "") or "").strip(),
            login_expires_at=login_expires_at,
            plan_expired=plan_expired,
            priority=priority,
            per_account_threshold=per_account_threshold,
        )

    def _sequence_policies(
        self, backend: _Backend | None = None
    ) -> dict[int, tuple[int, float | None]]:
        """``(ino, mtime_ns, size)``-cached ``{slot: (priority, threshold)}`` from ``sequence.json``."""
        lock = getattr(self, "_lock", None)
        if backend is None:
            if lock is not None:
                with lock:
                    backend = getattr(self, "_backend", None)
            else:
                backend = getattr(self, "_backend", None)
        backup_dir = getattr(backend, "backup_dir", None) if backend is not None else None
        if backup_dir is None:
            return {}
        seq_path = Path(backup_dir) / "sequence.json"
        stamp = _file_stat_key(seq_path)
        if stamp is None:
            if lock is not None:
                with lock:
                    self._sequence_policy_cache = (None, {})
            else:
                self._sequence_policy_cache = (None, {})
            return {}
        if lock is not None:
            with lock:
                cached = getattr(self, "_sequence_policy_cache", None)
                if cached is not None and cached[0] == stamp:
                    return dict(cached[1])
        else:
            cached = getattr(self, "_sequence_policy_cache", None)
            if cached is not None and cached[0] == stamp:
                return dict(cached[1])
        parsed = _read_sequence_policies(seq_path)
        if lock is not None:
            with lock:
                self._sequence_policy_cache = (stamp, dict(parsed))
        else:
            self._sequence_policy_cache = (stamp, dict(parsed))
        return parsed

    def _stored_plan(self, slot: int, email: str, backend: _Backend | None) -> str | None:
        """:func:`claude_plan_type` of the login stored for *slot*, or ``None``.

        Read from claude-swap's per-slot config backup - the ``~/.claude.json``
        it captured at ``cswap add`` / switch time - because neither the usage
        endpoint nor the snapshot carries the plan. The file name is upstream's
        (``switcher.configs_dir``, ``.claude-config-<slot>-<email>.json``); a
        missing or unreadable file means "no plan shown", never an error.
        """
        if backend is None or not email:
            return None
        configs = getattr(getattr(backend, "switcher", None), "configs_dir", None)
        if configs is None:
            base = getattr(backend, "backup_dir", None)
            if base is None:
                return None
            configs = Path(base) / "configs"
        path = Path(configs) / f".claude-config-{slot}-{email}.json"
        key = _file_stat_key(path)
        if key is None:
            return None
        with self._lock:
            cached = self._plan_cache.get(path)
        if cached is not None and cached[0] == key:
            return cached[1]
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            plan = None
        else:
            plan = claude_plan_type(data.get("oauthAccount") if isinstance(data, Mapping) else None)
        with self._lock:
            self._plan_cache[path] = (key, plan)
        return plan

    def _reset_clock(
        self, window: Any, backend: _Backend | None
    ) -> str | None:
        """The reset string for one window, rendered by claude-swap.

        ``oauth.fresh_reset_strings`` turns the API's stored ``resets_at`` into
        ``(countdown, clock)``; we surface the clock (``"10:59"``, or
        ``"Aug 24 14:50"`` when it is not today). We never compute a reset time
        ourselves (SPEC 4.3) - if upstream's formatter is unavailable we fall
        back to the raw ``resets_at`` string exactly as the API sent it.
        """
        if not isinstance(window, Mapping):
            return None
        if backend is not None:
            try:
                cell = backend.fresh_reset_strings(window)
            except Exception as exc:  # pragma: no cover - upstream refactor
                self._log.debug("accounts: reset formatting failed: %r", exc)
                cell = None
            if cell:
                try:
                    return str(cell[1])
                except (IndexError, TypeError):  # pragma: no cover
                    pass
        raw = window.get("resets_at")
        return str(raw) if isinstance(raw, str) and raw else None

    def _sentinel_note(
        self, account: Any, backend: _Backend | None
    ) -> tuple[str, str] | None:
        """``(kind, human note)`` for a derived usage state, or ``None``.

        The *kind* is upstream's own sentinel key — a short stable identifier
        (``"re-login needed"``, ``"api key"``, ``"token expired"``); the note is
        the long prose it maps to. Both are exposed (:meth:`sentinel_for`,
        :meth:`sentinel_kinds`) because :class:`AccountRow` has nowhere to
        carry them, and because the menu must classify on the key: matching the
        prose meant a wording change upstream silently demoted a re-login
        warning to a generic bucket (2026-08-26).
        """
        sentinel = getattr(getattr(account, "usage", None), "sentinel", None)
        if not isinstance(sentinel, str) or not sentinel:
            return None
        slot_raw = getattr(account, "number", None)
        slot_arg: str | int | None = None
        if slot_raw is not None and not isinstance(slot_raw, bool):
            slot_str = str(slot_raw).strip()
            if slot_str:
                slot_arg = slot_str
        note_fn = getattr(backend, "sentinel_note", None) if backend is not None else None
        if callable(note_fn):
            try:
                resolved = note_fn(sentinel, slot_arg)
                if isinstance(resolved, str) and resolved:
                    return sentinel, resolved
            except Exception:  # pragma: no cover - defensive
                pass
        notes = backend.sentinel_notes if backend is not None else {}
        try:
            return sentinel, str(notes.get(sentinel, sentinel))
        except Exception:  # pragma: no cover - defensive
            return sentinel, sentinel

    def _fetch_failure_note(
        self, account: Any, backend: _Backend | None = None
    ) -> tuple[str, str] | None:
        """``(FETCH_FAILING_KIND, note)`` for a slot whose polls keep being
        refused, or ``None``. Same shape as :meth:`_sentinel_note`.

        Derived on every build from claude-swap's cache entry (``last_error``,
        ``consecutive_failures``, ``fetched_at``) and never stored, so it
        clears on the first build after the slot recovers. Handles HTTP 4xx
        refusals, claude-swap v1.1+ ``oauth_not_allowed_for_organization``
        (standing HTTP 403 refusal), and ``tls-cert`` (TLS CA guidance),
        consulting upstream ``ERROR_NOTES`` when available.
        """
        try:
            entry = getattr(account, "usage", None)
            code = self._fetch_failing(_safe_int(getattr(account, "number", "")), entry)
            if code is None:
                return None
            failures = int(getattr(entry, "consecutive_failures", 0))
            number = str(getattr(account, "number", "") or "").strip() or "N"
            email = str(getattr(account, "email", "") or "").strip() or "that account"
            raw_error = str(getattr(entry, "last_error", None) or "").strip()
            token = _normalize_error_token(raw_error)
            error_notes = _load_upstream_error_notes(backend)
            since = ""
            fetched = getattr(entry, "fetched_at", None)
            if isinstance(fetched, (int, float)) and not isinstance(fetched, bool):
                local = time.localtime(float(fetched))
                since = f" since {time.strftime('%b', local)} {local.tm_mday}"

            if code == _TLS_CERT_ERROR:
                upstream_note = error_notes.get(_TLS_CERT_ERROR, "")
                detail = f" ({upstream_note})" if upstream_note else ""
                note = (
                    f"TLS certificate verification failed (tls-cert){since}{detail} "
                    f"· {failures} failed polls "
                    f"— check corporate proxy or custom CA bundle "
                    f"(set SSL_CERT_FILE / SSL_CERT_DIR and re-run "
                    f"`install.sh --launch-agent --reload`, or check `cswap doctor`)"
                )
                return FETCH_FAILING_KIND, note

            is_org_oauth = token == _ORG_OAUTH_DISALLOWED_ERROR or raw_error.lower().startswith(
                _ORG_OAUTH_DISALLOWED_ERROR
            )
            if is_org_oauth:
                upstream_note = error_notes.get(_ORG_OAUTH_DISALLOWED_ERROR, "")
                reason_text = (
                    upstream_note
                    or "organization blocks OAuth usage API access (oauth_not_allowed_for_organization)"
                )
                note = (
                    f"usage forbidden (HTTP 403, {reason_text}){since} "
                    f"· {failures} failed polls "
                    f"— ask your org admin or log in as {email} and run "
                    f"`cswap add`, or `cswap remove {number}` to stop polling "
                    f"(`cswap disable` only takes it out of rotation; it is still polled)"
                )
                return FETCH_FAILING_KIND, note

            what = "forbidden" if code == 403 else "refused"
            head = f"usage {what} (HTTP {code}){since}"
            if code == 429 and since:
                # Only the backoff is visible - say what is known, no more.
                days = int((time.time() - float(fetched)) // 86400)
                head = (
                    f"usage refused for {days} days{since} (last error HTTP 429, "
                    f"upstream backoff)"
                )
            upstream_extra = error_notes.get(token, "")
            extra_clause = f" ({upstream_extra})" if upstream_extra else ""
            note = (
                f"{head}{extra_clause} · {failures} failed polls "
                f"— plan lapsed or access revoked? log in as {email} and run "
                f"`cswap add`, or `cswap remove {number}` to stop polling "
                f"(`cswap disable` only takes it out of rotation; it is still polled)"
            )
        except Exception as exc:  # pragma: no cover - defensive
            self._log.debug("accounts: fetch-failure note failed: %r", exc)
            return None
        return FETCH_FAILING_KIND, note

    def _fetch_failing(self, slot: int, entry: Any) -> int | str | None:
        """HTTP status or standing error code of *slot*'s fetch refusal, or ``None``.

        A qualifying refusal (:func:`_fetch_failing_code`) is remembered with
        the entry's ``fetched_at``. While the slot keeps failing with anything
        else - upstream's own 429 budget backoff, a network blip - and has had
        no good fetch since (``fetched_at`` unchanged), the refusal still
        stands: on 2026-09-25 slot 6's ``lastError`` read ``http-429`` for an
        hour after every four 403s. A 429 starts it only when the entry has
        not fetched for a day (:func:`_cold_backoff_code`) - the cold-start
        case, where no 403 was ever seen in this process.
        Idempotent for one entry, so the row and the note agree.
        """
        code = _fetch_failing_code(entry)
        fetched = getattr(entry, "fetched_at", None) if entry is not None else None
        with self._lock:
            if code is not None:
                self._fetch_failing_seen[slot] = (code, fetched)
                return code
            seen = self._fetch_failing_seen.get(slot)
            still_failing = bool(getattr(entry, "last_error", None)) if entry is not None else False
            if seen is not None and still_failing and seen[1] == fetched:
                return seen[0]
            # Nothing seen in this process (a cold start inside the backoff
            # hour): the persisted entry alone can still prove a standing
            # refusal - a day and more of failures with no good fetch.
            cold = _cold_backoff_code(entry, time.time())
            if cold is not None:
                self._fetch_failing_seen[slot] = (cold, fetched)
                return cold
            self._fetch_failing_seen.pop(slot, None)
            return None

    # -- extras beyond the protocol ---------------------------------------

    def sentinel_for(self, slot: int) -> str | None:
        """Derived-state note for one slot, from the last built rows."""
        with self._lock:
            return self._sentinels.get(int(slot))

    def sentinels(self) -> dict[int, str]:
        """Every slot with a derived usage state, as ``{slot: note}``."""
        with self._lock:
            return dict(self._sentinels)

    def sentinel_kinds(self) -> dict[int, str]:
        """The stable key behind each note, as ``{slot: kind}``.

        Keys are upstream's own (``"re-login needed"``, ``"token expired"``,
        ``"api key"``, ...). Classify on these, never on the prose.
        """
        with self._lock:
            return dict(self._sentinel_kinds)

    def switchable_slots(self) -> frozenset[int]:
        """Slots claude-swap reports as switchable (they have a usable backup).

        The ``Switch account`` submenu should disable the others rather than
        offering a switch that will fail.
        """
        with self._lock:
            return self._switchable

    def recent_events(self) -> tuple[str, ...]:
        """Recent autoswitch event lines (newest last), for the menu/log."""
        with self._lock:
            return tuple(self._event_log)

    def current_alert(self) -> tuple[str, str] | None:
        """The engine's standing verdict as ``(kind, line)``, or ``None``.

        Set by an ``all-exhausted`` / ``account-quarantined`` / ``error`` event
        and cleared by the next switch or no-switch tick, so the menu bar shows
        what the engine currently believes rather than a one-off log line.
        Before 2026-08-25 these events reached only the log: the fleet sat at
        "all accounts exhausted" for hours while the title read ``vlad 0%``.

        Two things here are DERIVED rather than remembered, because a verdict
        that outlives what produced it is exactly the bug this feature exists
        to end (both shipped in the first cut and were fixed 2026-08-26):

        * with autoswitch off there is no engine and therefore no ENGINE
          verdict — checked on every read, so a toggle written by another
          process (``cswap config set``) is honoured without waiting for a
          tick. An ``external-switch`` verdict is ours, not the engine's, and
          is the one thing that survives the toggle;
        * a quarantine that predates this process never fires an event, so it
          falls back to the state file (see
          :meth:`_persisted_quarantine_alert`).
        """
        with self._lock:
            alert = self._alert
            external = self._external_alert
        ownership = self.account_choice_alert()
        # A login no slot holds is the widget's own observation as well, and
        # it outranks an external switch: that switch is what put it there,
        # and until it is added any click on another account parks it.
        unmanaged = self._unmanaged_alert()
        if not self.autoswitch_enabled():
            # An external switch is the widget's OWN observation, not an engine
            # verdict, so it survives the toggle - and autoswitch is OFF by
            # default, which is precisely when a rival actor owns the login.
            # Every other verdict belongs to the engine and dies with it.
            return unmanaged or ownership or external or self._standing_login_fight()
        # Precedence is deliberate: a live verdict outranks the state file.
        # An engine that will not start is the most urgent of all — nothing is
        # switching for ANY account — so it legitimately hides a per-account
        # quarantine, which is still spelled out on that account's own row.
        # A login fight is the widget's own observation too, and stands past
        # the engine's repair switch that retracts `external` (swap-3).
        return (
            alert
            or ownership
            or unmanaged
            or external
            or self._standing_login_fight()
            or self._persisted_quarantine_alert()
        )

    def _autoswitch_state_path(self) -> Path | None:
        """claude-swap's ``autoswitch_state.json``, or ``None`` if unavailable."""
        backend = self._backend_or_none()
        if backend is None:
            return None
        try:
            return Path(backend.backup_dir) / backend.state_filename
        except Exception as exc:  # pragma: no cover - upstream refactor
            self._log.debug("accounts: autoswitch state path unknown: %r", exc)
            return None

    def _persisted_quarantine_alert(self) -> tuple[str, str] | None:
        """A quarantine already recorded in ``autoswitch_state.json``.

        ``QuarantineEvent`` fires only at the TRANSITION, and upstream filters
        an already-quarantined slot out of the candidate path before it could
        fire again — so a quarantine that predates this process (a restart, or
        the widget being started after the fact) reaches the menu only if we
        read the file. Re-reading it also means the alert disappears on its own
        once upstream releases the quarantine, instead of needing a clear.

        mtime-gated: one ``stat`` in the steady state. Unreadable or corrupt
        state is "no alert", never an exception — the menu must not go down
        because a file upstream owns is mid-write.
        """
        data = self._autoswitch_state()
        alert: tuple[str, str] | None = None
        try:
            entries = data.get("quarantine") if isinstance(data, Mapping) else None
            if isinstance(entries, Mapping) and entries:
                # Deterministic pick so the line does not flap between slots;
                # the count carries the rest rather than dropping them.
                slot = sorted(entries, key=lambda k: (len(str(k)), str(k)))[0]
                entry = entries.get(slot)
                entry = entry if isinstance(entry, Mapping) else {}
                email = str(entry.get("email") or "")
                reason = str(entry.get("reason") or "unknown reason")
                extra = len(entries) - 1
                more = f" (+{extra} more)" if extra > 0 else ""
                # Word-for-word upstream's QuarantineEvent.human(), so the two
                # paths to this line cannot disagree in the menu.
                alert = (
                    ALERT_ACCOUNT_QUARANTINED,
                    f"Account-{slot} ({email}) quarantined: {reason}. "
                    f"Log in with it and run 'cswap --add-account --slot {slot}' "
                    f"to recover.{more}",
                )
        except (AttributeError, TypeError, ValueError) as exc:  # pragma: no cover
            self._log.debug("accounts: autoswitch quarantine unreadable: %r", exc)
            return None
        return alert

    def _autoswitch_state(self) -> Mapping[str, Any] | None:
        """claude-swap's parsed ``autoswitch_state.json``, or ``None``.

        ``(ino, mtime_ns, size)``-gated: one ``stat`` in the steady state, which
        is what lets three readers (quarantine, last-switch, cooldown) share the
        file without three parses per tick. Unreadable, corrupt or non-object
        state is ``None``, never an exception - the menu must not go down
        because a file upstream owns is mid-write.
        """
        path = self._autoswitch_state_path()
        if path is None:
            return None
        stamp = _file_stat_key(path)
        if stamp is None:
            with self._lock:
                self._state_cache = (None, None)
            return None

        with self._lock:
            cached_stamp, cached = self._state_cache
            if cached_stamp == stamp:
                return cached

        data: Mapping[str, Any] | None = None
        try:
            parsed = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            self._log.debug("accounts: autoswitch state unreadable: %r", exc)
            return None
        if isinstance(parsed, Mapping):
            data = parsed

        with self._lock:
            self._state_cache = (stamp, data)
        return data

    def switch_note(self) -> str | None:
        """One line about the last recorded switch, or ``None``.

        ``last switch 21:05 (at-limit) - cooldown 3m left`` - answers "why is
        the widget sitting still?" from claude-swap's own shared state rather
        than from anything we remember, so a switch made by ``cswap`` or the TUI
        is described too.

        Every part is omitted rather than guessed (SPEC 4.3): no
        ``lastSwitchAt`` -> no line at all; no ``leftTrigger`` -> no reason in
        parentheses; no running engine -> no cooldown clause, because the
        cooldown only binds an engine and reading the policy file per tick just
        to print a number nothing is waiting on is not worth the syscall.
        """
        state = self._autoswitch_state()
        if not state:
            return None
        try:
            when = float(state.get("lastSwitchAt"))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return None
        if when <= 0:
            return None
        try:
            local = time.localtime(when)
            today = time.localtime()
            recent = (local.tm_year, local.tm_yday) == (today.tm_year, today.tm_yday)
            # A bare clock reads as "today". The state file persists for weeks
            # and autoswitch is off by default, so a switch from another day
            # carries its date rather than implying one this evening (SPEC 4.3).
            stamp = time.strftime("%H:%M" if recent else "%b %d %H:%M", local)
        except (OSError, OverflowError, ValueError):
            return None

        line = f"last switch {stamp}"
        trigger = state.get("leftTrigger")
        if isinstance(trigger, str) and trigger:
            line = f"{line} ({trigger})"

        cooldown = self._engine_cooldown_seconds()
        if cooldown is not None:
            left = cooldown - (time.time() - when)
            if left > 0:
                minutes = int(left // 60) + (1 if left % 60 else 0)
                line = f"{line} \u00b7 cooldown {minutes}m left"
        return line

    def _engine_cooldown_seconds(self) -> float | None:
        """``autoswitch.cooldownSeconds`` as the RUNNING engine sees it.

        Read off the live engine only - no engine means no cooldown is being
        enforced, and inventing one from the settings file would describe a gate
        that is not there.
        """
        with self._lock:
            engine = self._engine
        value = getattr(getattr(engine, "settings", None), "cooldown_seconds", None)
        try:
            return float(value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return None

    def autoswitch_threshold(self) -> float | None:
        """claude-swap's current ``autoswitch.threshold``, or ``None``.

        Read-only: the widget shows it, it never sets policy.
        """
        backend = self._backend_or_none()
        if backend is None:
            return None
        try:
            return float(backend.load_policy(backend.backup_dir).threshold)
        except Exception as exc:
            self._record_error("autoswitch policy unreadable", exc)
            return None

    def cached_autoswitch_threshold(self) -> float | None:  # W4
        """The threshold the live engine was built with, or ``None``.

        The cheap sibling of :meth:`autoswitch_threshold`: no file read at
        all, just the value captured in :meth:`_ensure_engine` from the same
        policy object the engine snapshotted, refreshed behind the same
        ``settings.json`` mtime gate. That is what makes it safe to publish on
        every UI tick, and what guarantees a renderer bucketing on it cannot
        disagree with what autoswitch will actually do.

        ``None`` until an engine has been built once — with autoswitch off,
        that is for the whole session. Callers must have their own answer for
        "unknown"; this never guesses one.
        """
        with self._lock:
            return self._policy_threshold

    def cached_autoswitch_models(self) -> tuple[str, ...]:  # UX-1a
        """The per-model weekly windows the live engine binds on, or ``()``.

        ``autoswitch.model`` (e.g. ``("Fable",)``), split by upstream's own
        parser and captured in :meth:`_ensure_engine` from the same policy
        object as :meth:`cached_autoswitch_threshold` - no file read here, so
        it is safe on every UI tick. ``()`` until an engine has been built
        (autoswitch off) or when the policy names no model: "compare 5h/7d
        only", never a guess at which models matter.
        """
        with self._lock:
            return self._policy_models_cache

    def cached_autoswitch_strategy(self) -> str | None:
        """The cached ``autoswitch.strategy`` captured alongside the live engine policy.

        Zero disk I/O (safe on every UI tick); returns ``None`` until an engine
        has been built or :meth:`set_autoswitch_strategy` has succeeded.
        """
        with self._lock:
            return self._policy_strategy

    def autoswitch_state_path(self) -> Path | None:
        """The shared ``autoswitch_state.json`` this adapter's engine uses.

        Not hardcoded: claude-swap resolves its backup root per platform
        (``~/.claude-swap-backup`` on macOS), and hardcoding would silently
        stop sharing state with ``cswap auto``.
        """
        backend = self._backend_or_none()
        if backend is None:
            return None
        try:
            from claude_swap.autoswitch import STATE_FILENAME

            return backend.backup_dir / STATE_FILENAME
        except Exception as exc:  # pragma: no cover - upstream refactor
            self._record_error("autoswitch state path unknown", exc)
            return None

    # -- AccountSource: switching -----------------------------------------

    def switch_to(self, slot_or_alias: str) -> bool:
        """Switch the active account. Returns True on success.

        Delegates to ``switcher.switch_to`` in JSON mode, which is the
        non-interactive path (the human path can prompt on an ambiguous email -
        fatal on a background thread with no tty). Already being on the target
        counts as success. A fabricated alias (our email-local-part fallback,
        which claude-swap has never heard of) is retried as the slot number.
        """
        backend = self._backend_or_none()
        if backend is None:
            return False
        identifier = str(slot_or_alias).strip()
        if not identifier:
            self._record_error("switch requested with an empty identifier")
            return False

        # Manual switches bypass every engine gate (usage, quarantine, token
        # freshness) BY DESIGN — the click is an operator override. Make the
        # override informed and forensically visible: the 2026-08-25 15:06
        # manual switch landed on a token-dead account and left no log line
        # at all, which cost real diagnosis time.
        target_slot = self._resolve_slot_for_logging(identifier)
        label = self._switch_label(identifier)
        sentinel = None
        if target_slot is not None:
            with self._lock:
                sentinel = self._sentinels.get(target_slot)
        if sentinel:
            LOGGER.warning(
                "manual switch -> %s requested although the target reports "
                "%r — the engine would not have chosen it; proceeding "
                "(operator override)",
                label,
                sentinel,
            )
        else:
            LOGGER.info("manual switch -> %s requested", label)

        self._last_switch_moved = True
        ok = self._attempt_switch(backend, identifier)
        if not ok:
            fallback = self._slot_identifier_for(identifier)
            if fallback is not None and fallback != identifier:
                ok = self._attempt_switch(backend, fallback)
        moved = bool(getattr(self, "_last_switch_moved", True))
        if ok:
            LOGGER.info("manual switch -> %s succeeded", label)
            if _is_real_claude_swap(backend):
                _clear_stale_credit_cache(backend.switcher)
            with self._lock:
                # Claim the change the refresh below is about to see, so our
                # own click is never reported as an external switch. The slot
                # is best-effort; `_ANY_SLOT` still suppresses exactly one pass.
                self._expect_active = (
                    str(target_slot) if target_slot is not None else _ANY_SLOT
                )
                self._event_log.append(f"{_stamp()} manual \u2192 {label}")
                # Taking the wheel back retracts "another actor is driving".
                self._external_alert = None
                # Honour the operator's explicit choice for 180s against proactive
                # auto-switches (still bypassed if the slot hits >=99% at-limit).
                self._manual_hold_until = time.monotonic() + 180.0
                self._handoff_armed = False
                self._guard_hold_started_at = 0.0
                self._bypass_guard_once = False
                self._active_stale_held_count = 0
                self._active_stale_hold_logged_key = None
            self._note_switch_wall()
            # Reflect the new active row now without immediately re-triggering autoswitch.
            self._refresh_after_switch()
            if moved:
                # A click moves the default login exactly like an autoswitch: the
                # followers it makes ask are announced, and an earlier verdict that
                # names the previous target is replaced (SHOULD 3, 5 Dec 2026).
                alias = self._alias_for_ref({"number": target_slot}) if target_slot is not None else None
                self._after_real_switch(alias or identifier, slot=target_slot)
        return ok

    def _refresh_after_switch(self) -> None:
        """Re-read the active slot immediately without waking proactive autoswitch."""
        try:
            self.refresh(force=True, wake_engine=False)
        except TypeError:
            # Test subclasses may override `refresh(*, force=False)` without `wake_engine`.
            self.refresh(force=True)

    def _resolve_slot_for_logging(self, identifier: str) -> int | None:
        """Best-effort slot number for *identifier*; never raises.

        Only used to annotate manual-switch log lines with the target's
        sentinel state — resolution failures must not affect the switch.
        """
        try:
            return int(identifier)
        except ValueError:
            pass
        try:
            fallback = self._slot_identifier_for(identifier)
            if fallback is not None:
                return int(fallback)
        except Exception:  # pragma: no cover - defensive
            pass
        return None

    def _attempt_switch(self, backend: _Backend, identifier: str) -> bool:
        """One ``switcher.switch_to`` attempt, fully wrapped."""
        try:
            result = backend.switcher.switch_to(identifier, json_output=True)
        except Exception as exc:
            self._record_error(f"switch to {identifier!r} failed", exc)
            return False
        if not isinstance(result, Mapping):
            # Only the interactive path returns None; treat anything unexpected
            # as a failure rather than reporting a switch that may not have
            # happened.
            self._record_error(f"switch to {identifier!r} returned no result")
            return False
        if result.get("switched") is True:
            self._last_switch_moved = True
            return True
        # "already-active" / "activated" are successful end states: the target
        # is the live account, which is all the caller asked for. Only
        # "already-active" left the default login where it was.
        if result.get("reason") in ("already-active", "activated"):
            self._last_switch_moved = result.get("reason") != "already-active"
            return True
        self._record_error(
            f"switch to {identifier!r} did not take: "
            f"{result.get('message') or result.get('reason') or 'unknown reason'}"
        )
        return False

    def _switch_label(self, identifier: str) -> str:
        """``6 (team)`` for a slot number whose alias is known, else *identifier*.

        The menu switches by slot number; the log and Recent switches keep the
        name a person reads."""
        if identifier.isdigit():
            with self._lock:
                alias = self._alias_by_slot.get(int(identifier))
            if alias and alias != identifier:
                return f"{identifier} ({alias})"
        return identifier

    def _slot_identifier_for(self, identifier: str) -> str | None:
        """``str(slot)`` for a cached alias, or ``None`` when it is not ours.

        ``None`` too when the name fits more than one slot - two slots of one
        login share the email-derived fallback alias - rather than the first:
        a guessed slot is a switch to the wrong account."""
        with self._lock:
            aliases = dict(self._alias_by_slot)
        wanted = identifier.strip().lower()
        matches = [slot for slot, alias in aliases.items() if alias.strip().lower() == wanted]
        return str(matches[0]) if len(matches) == 1 else None

    def switch_best(self) -> bool:
        """Switch to the switchable account with the most remaining quota.

        Delegates to ``switcher.switch(strategy="best", json_output=True)`` -
        claude-swap's OWN usage-aware pick, folding in the per-model weekly
        windows the autoswitch policy names, so one click lands where the
        engine would have gone. We do not rank the rows ourselves: the menu's
        percentages are a display read that may be minutes old, and a
        second, disagreeing ranking is exactly the kind of invented number
        SPEC 4.3 forbids.

        Unlike :meth:`switch_to` this is **not** an operator override.
        Upstream stays put unless it can prove another account has more
        headroom; that verdict (``already-best``, ``candidates-exhausted``,
        ``usage-unavailable``) is reported rather than swallowed - staying on
        the best account is a success, being unable to tell is not.

        Every ``warnings`` line upstream returns (skipped disabled slots,
        inert model limits) is appended to the event log; ``switch_to`` used
        to drop them on the floor.
        """
        backend = self._backend_or_none()
        if backend is None:
            return False
        models = self._policy_models(backend)
        LOGGER.info(
            "manual switch (best) requested%s",
            f" (model limits: {', '.join(models)})" if models else "",
        )
        settings_map = _as_mapping(self._settings_obj) or {}
        if _is_real_claude_swap(backend):
            return self._switch_best_harvest(backend, models, settings_map)

        try:
            result = backend.switcher.switch(
                strategy="best", json_output=True, models=models
            )
        except Exception as exc:
            self._record_error("switch to the best account failed", exc)
            return False
        if not isinstance(result, Mapping):
            # Only the interactive path returns None; anything else is a
            # switch we cannot confirm, and an unconfirmed switch is a failure.
            self._record_error("switch to the best account returned no result")
            return False

        warnings = _switch_warnings(result)
        # Log EVERY line, then cap only the menu view - the log is the "see
        # the log" the summary line points at, so it cannot be the capped one.
        for warning in warnings:
            LOGGER.warning("switch (best): %s", warning)
        for warning in _switch_warnings_for_log(warnings):
            self._append_event(f"switch (best): {warning}")

        target = self._alias_for_ref(result.get("to")) or "the best account"
        reason = result.get("reason")
        if result.get("switched") is True or reason in ("already-active", "activated"):
            if _is_real_claude_swap(backend):
                _clear_stale_credit_cache(backend.switcher)
            LOGGER.info("manual switch (best) -> %s succeeded", target)
            self._append_event(f"manual switch (best) -> {target}")
            with self._lock:
                # Claim the landing slot so the refresh below does not report
                # our own click as an external switch; taking the wheel back
                # also retracts a standing "another actor is driving" verdict.
                self._expect_active = self._ref_number(result.get("to")) or _ANY_SLOT
                self._external_alert = None
            # Reflect the new active row now rather than up to a tick later.
            self._refresh_after_switch()
            if reason != "already-active":
                to_number = self._ref_number(result.get("to"))
                self._after_real_switch(
                    target, slot=int(to_number) if to_number and to_number.isdigit() else None
                )
            return True
        message = result.get("message") or reason or "unknown reason"
        if reason == "already-best":
            # Nothing to do IS the right outcome; do not report it as a fault.
            LOGGER.info("manual switch (best): %s", message)
            self._append_event(f"switch (best): {message}")
            return True
        self._record_error(f"switch to the best account did not take: {message}")
        return False

    def _switch_best_harvest(
        self,
        backend: _Backend,
        models: tuple[str, ...],
        settings_map: Mapping[str, Any],
    ) -> bool:
        """Store-refreshed, Fable-safe, org-aware and perishable-quota ``switch_best``.

        Refreshes from claude-swap's usage store before ranking so stale display
        rows cannot steer the pick, respects same-org affinity (``prefer_org``)
        and perishable-quota urgency via :func:`harvest_best_slot`, and never
        picks a sentinel-flagged, disabled, or non-Fable seat when Fable-capable
        alternatives exist.
        """
        if getattr(backend, "snapshot_source", None) is not None:
            try:
                self._refresh_after_switch()
            except Exception as exc:
                self._log.debug("accounts: pre-switch_best refresh skipped: %r", exc)
        with self._lock:
            snap = getattr(self, "_snapshot", None)
        if snap is not None:
            try:
                rows = self._build_rows(snap)
            except Exception:
                rows = self._current_rows_for_guard()
        else:
            rows = self._current_rows_for_guard()
        if not rows:
            self._record_error("no accounts available for best-account switch")
            return False

        with self._lock:
            smap = dict(getattr(self, "_sentinels", None) or {})
        identities = self._identities_for_guard(backend)
        active_row = next((r for r in rows if r.is_active), None)
        prefer_org: str | None = None
        if active_row is not None:
            ident = identities.get(active_row.slot)
            if ident and ident[1]:
                prefer_org = ident[1]
        require_fable = bool(settings_map.get("belkins_fable_guard", True))
        has_fable_fleet = fleet_has_fable_accounts(rows, sentinels=smap)
        wall_fn = getattr(self, "_wall", time.time)
        try:
            now_epoch = float(wall_fn())
        except Exception:
            now_epoch = time.time()

        overall = harvest_best_slot(
            rows,
            sentinels=smap,
            identities=identities,
            prefer_org=prefer_org,
            models=models,
            now=now_epoch,
            require_fable_if_fleet_has_it=require_fable,
            allow_scoped_fallback=False,
        )
        used_scoped_fallback = False
        if overall is None:
            overall = harvest_best_slot(
                rows,
                sentinels=smap,
                identities=identities,
                prefer_org=prefer_org,
                models=models,
                now=now_epoch,
                require_fable_if_fleet_has_it=require_fable,
                allow_scoped_fallback=True,
            )
            used_scoped_fallback = overall is not None
        if overall is None:
            msg = (
                "no healthy Fable-capable account available"
                if (require_fable and has_fable_fleet)
                else "no healthy switchable account available"
            )
            self._record_error(msg)
            return False
        if active_row is not None and overall.slot == active_row.slot:
            if used_scoped_fallback:
                msg = (
                    "all Fable-capable accounts are at 100% scoped limit (already on best 5h/7d seat)"
                    if (require_fable and has_fable_fleet)
                    else "all switchable accounts are at 100% scoped limit (already on best 5h/7d seat)"
                )
                self._record_error(msg)
                return False
            msg = (
                "Already on the Fable-capable account with the most headroom"
                if (require_fable and has_fable_fleet)
                else "Already on the account with the most headroom"
            )
            LOGGER.info("manual switch (best): %s", msg)
            self._append_event(f"switch (best): {msg}")
            return True

        self._last_switch_moved = True
        ok = self._attempt_switch(backend, str(overall.slot))
        moved = bool(getattr(self, "_last_switch_moved", True))
        if ok:
            _clear_stale_credit_cache(backend.switcher)
            tags: list[str] = []
            if require_fable and has_fable_fleet:
                tags.append("Fable Guard")
            if used_scoped_fallback:
                tags.append("5h/7d fallback")
            tag = f" ({', '.join(tags)})" if tags else ""
            LOGGER.info("manual switch (best) -> %s succeeded%s", overall.alias, tag)
            self._append_event(f"manual switch (best) -> {overall.alias}{tag}")
            with self._lock:
                self._expect_active = str(overall.slot)
                self._external_alert = None
                self._handoff_armed = False
                self._guard_hold_started_at = 0.0
                self._bypass_guard_once = False
                self._active_stale_held_count = 0
                self._active_stale_hold_logged_key = None
            self._refresh_after_switch()
            if moved:
                self._after_real_switch(overall.alias, slot=overall.slot)
        return ok

    def _policy_models(self, backend: _Backend) -> tuple[str, ...]:
        """Per-model weekly windows the autoswitch policy names, or ``()``.

        Same key the engine reads (``autoswitch.model``), split by upstream's
        own parser so a one-click best switch weighs exactly what the engine
        weighs. On a live ``claude_swap`` backend where ``model`` was never
        configured (``None``), defaults to ``("all",)`` so per-model limits
        like ``Fable`` are never ignored.
        """
        try:
            from claude_swap.settings import parse_model_names

            policy = backend.load_policy(backend.backup_dir)
            raw_model = getattr(policy, "model", None)
            if raw_model is None and _is_real_claude_swap(backend):
                return ("all",)
            return tuple(parse_model_names(raw_model))
        except Exception as exc:
            LOGGER.debug(
                "autoswitch model limits unreadable (%r); comparing 5h/7d only", exc
            )
            return ()

    def _append_event(self, line: str) -> None:
        """Append one line to the event log read by :meth:`recent_events`.

        Stamped with the local ``HH:MM`` like every other journal line, so the
        "Recent switches" block reads as one timeline whichever path wrote it.
        """
        with self._lock:
            self._event_log.append(f"{_stamp()} {line}")

    # -- AccountSource: autoswitch toggle ---------------------------------

    def autoswitch_enabled(self) -> bool:
        """Whether autoswitch is enabled, as claude-swap's file reports it.

        Reads ``autoswitch.enabled`` from claude-swap's ``settings.json``,
        mtime-gated so the steady state costs one ``stat``. Falls back to our
        ``settings.json``'s ``autoswitch_enabled`` when the key is absent
        (first run) or the file cannot be read.

        Once a write to that file has failed in this session the in-memory flag
        wins outright: re-reading a file we were unable to update would report
        the user's rejected value back at them and re-enable the engine they
        just turned off.
        """
        with self._lock:
            if self._enabled_write_failed:
                return self._fallback_enabled
        path = self._policy_path()
        if path is None:
            with self._lock:
                return self._fallback_enabled
        stamp = _settings_stat_key(path)

        with self._lock:
            cached = self._enabled_cache
            if cached is not None and cached[0] == stamp:
                value = cached[1]
                return self._fallback_enabled if value is None else value

        value = self._read_enabled(path)
        with self._lock:
            self._enabled_cache = (stamp, value)
            return self._fallback_enabled if value is None else value

    def set_autoswitch_enabled(self, enabled: bool) -> None:
        """Enable/disable autoswitch, writing through to claude-swap.

        The flag lands in claude-swap's own ``settings.json`` under
        ``autoswitch.enabled`` (see :data:`AUTOSWITCH_ENABLED_KEY`), so our
        toggle and ``cswap config set autoswitch.*`` describe one state in one
        file. It is also mirrored into our settings store, when one was handed
        to us, so the first-run default matches next launch.

        Disabling stops the engine immediately - "off" must mean the engine
        does not run (SPEC 6.2).

        Raises:
            RuntimeError: when the write to claude-swap's ``settings.json``
                failed. Swallowing it meant an OFF click looked like it worked,
                the label snapped back to ON within a second (``autoswitch_enabled``
                re-read the unchanged file), and accounts kept being switched -
                with the cause only in :attr:`last_error`, which nothing rendered.
                The in-memory flag still holds for this session, so OFF is
                honoured here even though claude-swap's file disagrees.
        """
        wanted = bool(enabled)
        with self._lock:
            self._fallback_enabled = wanted
            self._enabled_cache = None
            if wanted:
                # Evaluate on the next call rather than waiting out a delay
                # computed before the toggle flipped.
                self._next_tick_at = 0.0

        self._mirror_local_setting(wanted)
        ok = self._write_enabled(wanted)
        with self._lock:
            if ok:
                # Release the latch. It was set on a previous failed write and
                # never cleared, so ONE transient failure made this process
                # ignore claude-swap's settings.json for the rest of its life —
                # a `cswap config set autoswitch.enabled` from the terminal
                # would then never be seen again, with the widget silently
                # disagreeing with the file it claims to mirror (2026-08-26).
                self._enabled_write_failed = False
            else:
                # From here on this process trusts its own flag over the file it
                # could not write, so the toggle cannot silently revert.
                self._enabled_write_failed = True
        if not wanted:
            self._stop_engine()
        if not ok:
            raise RuntimeError(
                f"could not persist autoswitch={'on' if wanted else 'off'} to "
                f"claude-swap: {self.last_error or 'unknown reason'}"
            )

    def _policy_path(self) -> Path | None:
        """claude-swap's ``settings.json`` path, or ``None`` if unavailable."""
        backend = self._backend_or_none()
        if backend is None:
            return None
        try:
            return Path(backend.settings_path(backend.backup_dir))
        except Exception as exc:  # pragma: no cover - upstream refactor
            self._record_error("claude-swap settings path unknown", exc)
            return None

    def _policy_write_path(self) -> Path | None:
        """Target path for writing claude-swap settings (supports ``settings_write_path``)."""
        base_path = self._policy_path()
        if base_path is None:
            return None
        if (
            type(self)._policy_path is not SwapAccountSource._policy_path
            or "_policy_path" in self.__dict__
        ):
            return base_path
        backend = self._backend_or_none()
        write_fn = (
            getattr(backend, "settings_write_path", None) if backend is not None else None
        )
        if callable(write_fn):
            try:
                return Path(write_fn(backend.backup_dir))
            except Exception as exc:  # pragma: no cover - upstream refactor
                self._log.debug("accounts: settings_write_path failed: %r", exc)
        return base_path

    def _read_enabled_one(self, path: Path) -> bool | None:
        """Read ``autoswitch.enabled`` from a single settings JSON file."""
        try:
            raw = _loads_settings_json(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError, UnicodeDecodeError) as exc:
            self._record_error(f"could not read {path}", exc)
            return None
        if not isinstance(raw, Mapping):
            return None
        section = raw.get(AUTOSWITCH_SECTION)
        if not isinstance(section, Mapping) or AUTOSWITCH_ENABLED_KEY not in section:
            return None
        value = section[AUTOSWITCH_ENABLED_KEY]
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return bool(value)
        return None

    def _read_enabled(self, path: Path) -> bool | None:
        """``autoswitch.enabled`` from *path* (with ``settings.local.json`` overlay), or ``None``.

        ``None`` (missing key, missing file, junk value) means "claude-swap
        reports nothing", which is exactly when the contract says to fall back
        to our own default. A corrupt file is reported once, not fatal.
        """
        local_path = _local_settings_path(path)
        if local_path is not None and local_path.is_file():
            local_val = self._read_enabled_one(local_path)
            if local_val is not None:
                return local_val
        return self._read_enabled_one(path)

    def _write_enabled(self, enabled: bool) -> bool:
        """Persist ``autoswitch.enabled`` into claude-swap's settings.json.

        Read-modify-write through claude-swap's own ``atomic_write_json`` so we
        inherit its temp-file+replace, its 0600/0700 modes, and its
        write-through-a-symlink handling. Every other key and section survives.

        A file that exists but is not a JSON object is left **untouched**: a
        hand-editing user's broken file is theirs to fix, and replacing it would
        also wipe their autoswitch policy.
        """
        return self._update_autoswitch_section({AUTOSWITCH_ENABLED_KEY: enabled})

    def _update_autoswitch_section(self, updates: Mapping[str, Any]) -> bool:
        """Atomically merge *updates* into ``autoswitch`` in claude-swap's settings."""
        backend = self._backend_or_none()
        path = self._policy_write_path()
        if backend is None or path is None:
            self._record_error("cannot persist autoswitch policy: claude-swap unavailable")
            return False

        raw: Any
        try:
            raw = _loads_settings_json(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raw = {}
        except (OSError, ValueError, UnicodeDecodeError) as exc:
            self._record_error(f"refusing to overwrite unreadable {path}", exc)
            return False
        if not isinstance(raw, dict):
            self._record_error(f"refusing to overwrite non-object {path}")
            return False

        section = raw.get(AUTOSWITCH_SECTION)
        section = dict(section) if isinstance(section, Mapping) else {}
        section.update(updates)
        raw[AUTOSWITCH_SECTION] = section
        raw.setdefault("schemaVersion", backend.schema_version)
        try:
            backend.write_json(path, raw)
        except Exception as exc:
            self._record_error(f"could not write {path}", exc)
            return False
        with self._lock:
            self._enabled_cache = None
        return True

    def set_autoswitch_threshold(self, pct: float) -> bool:
        """Persist ``autoswitch.threshold`` (dynamic floor..99%) into claude-swap's settings,
        ensuring ``model`` defaults to ``'all'`` (so Fable / per-model windows switch too)
        and clamping overly high ``weeklyThreshold`` (>92%) to ``max(clamped, 88.0)``."""
        floor = _threshold_floor("autoswitch.threshold")
        clamped = round(min(99.0, max(floor, float(pct))), 1)
        updates: dict[str, Any] = {"threshold": clamped}
        path = self._policy_path()
        if path is not None:
            sec = _read_merged_autoswitch_section(path)
            if sec:
                if "model" not in sec or sec.get("model") is None:
                    updates["model"] = "all"
                wt = sec.get("weeklyThreshold")
                if isinstance(wt, (int, float)) and not isinstance(wt, bool) and float(wt) > max(clamped, 92.0):
                    updates["weeklyThreshold"] = max(clamped, 88.0)
        ok = self._update_autoswitch_section(updates)
        if ok:
            with self._lock:
                self._policy_threshold = clamped
                self._engine_policy_mtime = None
                self._next_tick_at = 0.0
            self._log.info("accounts: autoswitch threshold set to %.1f%%", clamped)
            self._append_event(f"autoswitch threshold \u2192 {clamped:.0f}%")
        return ok

    def autoswitch_weekly_threshold(self) -> float | None:
        """Return ``autoswitch.weeklyThreshold`` from claude-swap's policy, or ``None``."""
        backend = self._backend_or_none()
        if backend is None:
            return None
        try:
            wt = getattr(backend.load_policy(backend.backup_dir), "weekly_threshold", None)
            return float(wt) if wt is not None else None
        except Exception:
            return None

    def set_autoswitch_weekly_threshold(self, pct: float) -> bool:
        """Persist ``autoswitch.weeklyThreshold`` (dynamic floor..99%) into claude-swap's settings."""
        floor = _threshold_floor("autoswitch.weeklyThreshold")
        clamped = round(min(99.0, max(floor, float(pct))), 1)
        ok = self._update_autoswitch_section({"weeklyThreshold": clamped})
        if ok:
            with self._lock:
                self._engine_policy_mtime = None
                self._next_tick_at = 0.0
            self._log.info("accounts: autoswitch weeklyThreshold set to %.1f%%", clamped)
            self._append_event(f"autoswitch weeklyThreshold \u2192 {clamped:.0f}%")
        return ok

    def autoswitch_model(self) -> str:
        """Return effective ``autoswitch.model`` string (``'all'`` by default on live claude-swap)."""
        backend = self._backend_or_none()
        if backend is None:
            return "all"
        try:
            raw_m = getattr(backend.load_policy(backend.backup_dir), "model", None)
            if raw_m is None:
                return "all" if _is_real_claude_swap(backend) else ""
            return str(raw_m).strip()
        except Exception:
            return "all"

    def set_autoswitch_model(self, model: str) -> bool:
        """Persist ``autoswitch.model`` (e.g. ``'all'``, ``'Fable'``, or ``''`` for 5h/7d only)."""
        norm = str(model or "").strip()
        if norm.lower() in {"off", "none", "5h7d"}:
            norm = ""
        elif norm.lower() == "all":
            norm = "all"
        ok = self._update_autoswitch_section({"model": norm})
        if ok:
            with self._lock:
                self._engine_policy_mtime = None
                self._next_tick_at = 0.0
            label = norm or "5h/7d only"
            self._log.info("accounts: autoswitch model limits set to %s", label)
            self._append_event(f"autoswitch models \u2192 {label}")
        return ok

    def autoswitch_strategy(self) -> str:
        """Return ``autoswitch.strategy`` from claude-swap's policy without coercing v1.2+ values."""
        backend = self._backend_or_none()
        if backend is None:
            return "best"
        allowed = set(supported_autoswitch_strategies()) | set(_KNOWN_V12_STRATEGIES)
        loaded = "best"
        try:
            raw_loaded = str(
                getattr(backend.load_policy(backend.backup_dir), "strategy", "best") or "best"
            ).strip().lower()
            if raw_loaded in allowed:
                loaded = raw_loaded
        except Exception:
            loaded = "best"
        if loaded != "best":
            return loaded
        # v0.28's load_settings clamps newer strategies to "best"; check the raw
        # settings.json / settings.local.json so we never misreport them on read.
        path = self._policy_path()
        if path is not None:
            raw_strat = _read_merged_autoswitch_section(path).get("strategy")
            if isinstance(raw_strat, str):
                norm = raw_strat.strip().lower()
                if norm in allowed:
                    return norm
        return loaded

    def set_autoswitch_strategy(self, strategy: str) -> bool:
        """Persist ``autoswitch.strategy`` into claude-swap's settings when supported."""
        norm = str(strategy or "").strip().lower()
        supported = supported_autoswitch_strategies()
        if norm not in supported:
            hint = (
                " — upgrade with `uv tool upgrade claude-swap` for v1.2+ strategies"
                if norm in _KNOWN_V12_STRATEGIES
                else ""
            )
            self._record_error(
                f"unsupported autoswitch strategy: {strategy!r}; "
                f"supported: {', '.join(supported)}{hint}"
            )
            return False
        ok = self._update_autoswitch_section({"strategy": norm})
        if ok:
            with self._lock:
                self._policy_strategy = norm
                self._engine_policy_mtime = None
                self._next_tick_at = 0.0
            self._log.info("accounts: autoswitch strategy set to %s", norm)
            self._append_event(f"autoswitch strategy \u2192 {norm}")
        return ok

    def account_priorities(self) -> dict[int, int]:
        """Return ``{slot: priority}`` from claude-swap's ``sequence.json``."""
        backend = self._backend_or_none()
        if backend is None:
            return {}
        return read_account_priorities(backend.backup_dir)

    def set_account_priority(
        self, slot: int | str, priority: int | None
    ) -> tuple[bool, str]:
        """Set or unset (``None`` / ``0``) priority tier (``0..1000``) for *slot*."""
        backend = self._backend_or_none()
        if backend is None:
            msg = "cannot set account priority: claude-swap unavailable"
            self._record_error(msg)
            return False, msg
        sw = backend.switcher if callable(getattr(backend.switcher, "set_account_priority", None)) else None
        ok, msg = set_account_priority(
            slot,
            priority,
            backup_dir=backend.backup_dir,
            switcher=sw,
        )
        if ok:
            with self._lock:
                self._sequence_policy_cache = (None, {})
                self._identities_cache = (None, {})
                self._engine_policy_mtime = None
                self._next_tick_at = 0.0
            self._log.info("accounts: %s", msg)
            self._append_event(msg)
        else:
            self._record_error(msg)
        return ok, msg

    def has_armed_handoff(self) -> bool:
        """Whether Preserved-Thinking Guard is currently holding an over-threshold
        switch waiting for a busy default-profile Claude turn to go idle."""
        with self._lock:
            return self._handoff_armed

    def poll_armed_handoff(self) -> str | None:
        """Check whether an armed Preserved-Thinking Guard hold has cleared (all
        default-profile sessions are no longer freshly ``busy``), and if so run an
        immediate autoswitch tick at the clean turn boundary.

        The Thinking Guard decides first. Only while it still holds (or holds
        nothing) are new ``.compact_marks.jsonl`` lines consumed (one ``stat`` when
        none arrived): a follower compacting while a cross-org switch is pending
        switches at that boundary, under its own check that no other session is
        mid-turn (:meth:`_maybe_switch_at_compaction`)."""
        if self.has_armed_handoff():
            busy_count: int | None
            try:
                from . import fleet

                records, unreadable = fleet.read_registry(fleet.sessions_dir())
                self._stash_registry(records)
                # A record that could not be read may be a session mid-turn: it counts as busy
                # (wave 4b join, 5 Dec 2026; the compaction hold already reads it this way).
                busy_count = _fresh_busy_session_count(records) + max(0, int(unreadable or 0))
            except Exception:
                busy_count = None
            if busy_count == 0:
                with self._lock:
                    self._handoff_armed = False
                    self._next_tick_at = 0.0
                self._log.info("accounts: busy Claude turn finished; executing armed turn-boundary autoswitch")
                return self.evaluate_autoswitch()
        return self._maybe_switch_at_compaction()

    # -- session ownership: followers \u0026 the account-choice alert (F6) --------

    def _ownership_io_allowed(self) -> bool:
        """Whether registry reads for ownership may run: a live claude-swap backend,
        or a test that pointed the registry at a sandbox (same gate as the
        Preserved-Thinking Guard, so a fake backend never reads ~/.claude)."""
        with self._lock:
            backend = getattr(self, "_backend", None)
        if backend is not None and _is_real_claude_swap(backend):
            return True
        return bool(os.environ.get("CC_USAGE_WIDGET_SESSIONS_DIR"))

    def _stash_registry(self, records: Iterable[Mapping[str, Any]]) -> None:
        """Keep the default-profile registry records a worker pass just read, so the
        zero-I/O follower helpers and the post-switch alert reuse them."""
        stash = tuple(r for r in records if isinstance(r, Mapping))
        with self._lock:
            self._registry_stash = (time.monotonic(), stash)

    def _fresh_registry_records(self) -> tuple[Mapping[str, Any], ...]:
        """Worker only: the stashed registry when under 30 s old, else one read."""
        with self._lock:
            stash = getattr(self, "_registry_stash", None)
        if stash is not None and (time.monotonic() - stash[0]) <= _REGISTRY_STASH_MAX_AGE_S:
            return stash[1]
        if not self._ownership_io_allowed():
            return stash[1] if stash is not None else ()
        try:
            from . import fleet

            records, _unreadable = fleet.read_registry(fleet.sessions_dir())
        except Exception:
            return stash[1] if stash is not None else ()
        self._stash_registry(records)
        return tuple(records)

    def note_fleet_sessions(self, sessions: Iterable[Any]) -> None:
        """Hand the adapter the fleet rows a pass collected (``fleet.SessionRow``), so
        :meth:`live_followers_by_owner` can answer without I/O. Optional."""
        rows = tuple(sessions or ())
        with self._lock:
            self._fleet_sessions = rows

    def live_follower_count(self) -> int:
        """Live interactive default-profile followers, from memory only (zero I/O):
        the fleet rows last handed in, else the registry records last read."""
        from . import fleet

        with self._lock:
            sessions = tuple(getattr(self, "_fleet_sessions", ()) or ())
            stash = getattr(self, "_registry_stash", None)
        if sessions:
            return sum(1 for row in sessions if fleet.is_interactive_follower(row))
        if stash is not None:
            return count_live_followers(stash[1])
        return 0

    def active_stale_held_followers(self) -> int:
        """Live unprotected default-profile followers currently protected by an
        ``active-stale`` (usage-API 429) hold, or ``0`` when not holding. Zero I/O."""
        with self._lock:
            return max(0, int(getattr(self, "_active_stale_held_count", 0) or 0))

    def _follower_contexts(self) -> tuple[Any, ...]:
        """``context_tokens`` of the live interactive followers in the fleet rows last
        handed to :meth:`note_fleet_sessions`, zero I/O. ``()`` when none were handed
        in: the Thinking Guard's hold then stays as it was (:func:`warm_hold_s`)."""
        from . import fleet

        with self._lock:
            sessions = tuple(getattr(self, "_fleet_sessions", ()) or ())
        return tuple(
            getattr(row, "context_tokens", None) for row in sessions if fleet.is_interactive_follower(row)
        )

    def live_followers_by_owner(self, sessions: Iterable[Any] | None = None) -> dict[int | None, int]:
        """``{owner slot (None = unknown): live follower count}``, zero I/O.

        Over *sessions* when given, else the rows last handed to
        :meth:`note_fleet_sessions`. A restore of the default login is safe only
        when this has a single key."""
        from . import fleet

        if sessions is None:
            with self._lock:
                sessions = tuple(getattr(self, "_fleet_sessions", ()) or ())
        return fleet.followers_by_owner(sessions)

    def account_choice_state(self) -> AccountChoice | None:
        """The standing structured :data:`ALERT_ACCOUNT_CHOICE` verdict, or ``None``
        (zero I/O). It stands for :data:`ACCOUNT_CHOICE_ALERT_TTL_S` after the
        switch that raised it; the next real switch replaces or retracts it."""
        with self._lock:
            standing = getattr(self, "_ownership_choice", None)
        if standing is None:
            return None
        wall_fn = getattr(self, "_wall", time.time)
        if float(wall_fn()) - standing[1] > ACCOUNT_CHOICE_ALERT_TTL_S:
            return None
        return standing[0]

    def account_choice_alert(self) -> tuple[str, str] | None:
        """``(ALERT_ACCOUNT_CHOICE, sentence)`` for the standing verdict, or ``None``.
        The sentence is :func:`account_choice_sentence` of the structured verdict."""
        state = self.account_choice_state()
        if state is None:
            return None
        return ALERT_ACCOUNT_CHOICE, account_choice_sentence(state.count, state.slot)

    def account_choice_slot(self) -> int | None:
        """Target slot ``#N`` of the standing :data:`ALERT_ACCOUNT_CHOICE`, or ``None`` (zero I/O)."""
        state = self.account_choice_state()
        if state is None:
            return None
        slot = state.slot
        return slot if isinstance(slot, int) and not isinstance(slot, bool) and slot > 0 else None

    def ownership_reread_count(self) -> int | None:
        """Worker only: recent session-crossing re-reads (E3 + E4), cached 300 s.

        Calls :func:`fleet.count_session_crossings` at most once per
        :data:`_OWNERSHIP_REREAD_TTL_S` and returns
        ``account_choice_events + thinking_dropped_events``; fail-soft ``None``."""
        clock_fn = getattr(self, "_monotonic", time.monotonic)
        try:
            now = float(clock_fn())
        except Exception:
            now = time.monotonic()
        with self._lock:
            cached = getattr(self, "_ownership_reread_cache", None)
            projects_dir = getattr(self, "_projects_dir", None)
        if cached is not None and (now - cached[0]) < _OWNERSHIP_REREAD_TTL_S:
            return cached[1]
        if projects_dir is None and not self._ownership_io_allowed():
            return cached[1] if cached is not None else None
        try:
            from . import fleet

            counts = fleet.count_session_crossings(projects_dir)
            if not isinstance(counts, Mapping):
                return cached[1] if cached is not None else None
            # A scan that read no transcript returns zeros without raising: not counted, never
            # "no re-reads" (the CLI's bswap roi says unknown for the same case since wave 4b).
            scanned = counts.get("files_scanned", 0)
            if isinstance(scanned, bool) or int(scanned or 0) <= 0:
                return cached[1] if cached is not None else None
            choice = counts.get("account_choice_events", 0)
            dropped = counts.get("thinking_dropped_events", 0)
            if isinstance(choice, bool) or isinstance(dropped, bool):
                return cached[1] if cached is not None else None
            total = max(0, int(choice or 0) + int(dropped or 0))
        except Exception:
            return cached[1] if cached is not None else None
        with self._lock:
            self._ownership_reread_cache = (now, total)
        return total

    def _note_switch_wall(self) -> None:
        wall_fn = getattr(self, "_wall", time.time)
        with self._lock:
            self._last_switch_wall = float(wall_fn())

    def _follower_owner_by_pid(self) -> dict[int, int | None]:
        """``{pid: account-level owner slot}`` from the fleet rows last handed to
        :meth:`note_fleet_sessions` (zero I/O). Only ``owner_account_slot``: the
        account dialog is an account-level prompt, and an org-level owner can be
        any slot of that organization."""
        with self._lock:
            sessions = tuple(getattr(self, "_fleet_sessions", ()) or ())
        out: dict[int, int | None] = {}
        for row in sessions:
            pid = getattr(row, "pid", None)
            if isinstance(pid, int) and not isinstance(pid, bool):
                out[pid] = getattr(row, "owner_account_slot", None)
        return out

    def _follower_env_reader(self) -> Callable[[int, str], str | None] | None:
        """``env_value(pid, key)`` over one process table read now, for
        :func:`follower_dialog_off`; ``None`` when no table can be read (every follower
        then asks). A test sets ``_env_value_reader``."""
        reader = getattr(self, "_env_value_reader", None)
        if reader is not None:
            return reader
        try:
            from . import procs

            table = procs.default_table()
        except Exception:
            return None
        return None if table is None else table.env_value

    def _after_real_switch(self, alias: str, slot: int | None = None) -> None:
        """After ANY real move of the default login (engine, compaction boundary or
        a manual click): replace the account-choice verdict with this switch's.

        When live followers will ask which account to use, raise ONE structured
        :data:`ALERT_ACCOUNT_CHOICE` (:class:`AccountChoice`: target slot, count,
        episode); otherwise retract any earlier one, which would name the previous
        target. A follower whose own account IS the target does not ask; dialog-off
        suppresses only followers whose Claude Code honours it.

        *slot* is the target's slot when the caller knows it; else it is resolved
        from the claimed active slot or *alias*, and left unnamed when neither works."""
        wall_fn = getattr(self, "_wall", time.time)
        wall = float(wall_fn())
        if not self._ownership_io_allowed():
            with self._lock:
                self._ownership_choice = None
            return
        try:
            records = self._fresh_registry_records()
        except Exception:
            records = ()
        slot_num: int | None = slot if isinstance(slot, int) and not isinstance(slot, bool) and slot > 0 else None
        if slot_num is None:
            with self._lock:
                expected = getattr(self, "_expect_active", None)
            if isinstance(expected, str) and expected.isdigit() and int(expected) > 0:
                slot_num = int(expected)
        if slot_num is None:
            resolved = self._resolve_slot_for_logging(str(alias or ""))
            slot_num = resolved if isinstance(resolved, int) and resolved > 0 else None
        settings = _as_mapping(getattr(self, "_settings_obj", None)) or {}
        dialog_off = settings.get("account_dialog_off", False) is True
        asking = count_asking_followers(
            records,
            account_dialog_off=dialog_off,
            owner_by_pid=self._follower_owner_by_pid(),
            target_slot=slot_num,
            env_value=self._follower_env_reader() if dialog_off else None,
        )
        if asking <= 0:
            with self._lock:
                self._ownership_choice = None
            return
        choice = AccountChoice(slot=slot_num, count=asking, episode=int(wall * 1000.0))
        line = account_choice_alert_line(alias, asking)
        with self._lock:
            self._ownership_choice = (choice, wall)
            self._event_log.append(f"{_stamp()} {line}")
        self._log.warning("accounts: %s", line)

    # -- compaction boundary (F8) ----------------------------------------------

    def _compact_dir(self) -> Path | None:
        """Where the marks / armed files live: the test override, else
        ``WIDGET_HOME`` with a live claude-swap backend, else nowhere."""
        home = getattr(self, "_compact_home", None)
        if home is not None:
            return Path(home)
        with self._lock:
            backend = getattr(self, "_backend", None)
        if backend is not None and _is_real_claude_swap(backend):
            return WIDGET_HOME
        return None

    def _compaction_plan(self) -> dict[str, Any]:
        """What the hooks should know, from memory plus the cached identities.

        ``pinned_warn_slots``: slots at/over the proactive line (5h threshold or the
        weekly/Fable line) - a pinned session there should finish or hand off.
        ``armed``: a switch is pending (Thinking Guard holding one, or the active
        weekly/Fable reading within ``compaction_early_window_pct`` of its line)
        AND the best target sits in a DIFFERENT organization; a same-org target
        keeps thinking and needs no compaction boundary, so it never arms."""
        rows = self._current_rows_for_guard()
        with self._lock:
            sentinels = dict(getattr(self, "_sentinels", None) or {})
            thresholds = getattr(self, "_compaction_thresholds", None)
            handoff = bool(getattr(self, "_handoff_armed", False))
            excluded = tuple(getattr(self, "_scoped_fallback_excluded", ()) or ())
            models = tuple(getattr(self, "_policy_models_cache", ()) or ())
            policy_thresh = getattr(self, "_policy_threshold", None)
        if thresholds is None:
            thresholds = (_float_or(policy_thresh, 90.0), DEFAULT_WEEKLY_LINE_PCT)
        thresh, weekly = thresholds
        settings = normalize_settings(_as_mapping(getattr(self, "_settings_obj", None)))
        window = float(settings["compaction_early_window_pct"])
        active = next((r for r in rows if r.is_active), None)
        warn = sorted(
            {
                r.slot
                for r in rows
                if r.slot >= 0
                and not r.disabled
                and (_row_five_hour(r) >= thresh or _row_weekly_peak(r, excluded) >= weekly)
            }
        )
        plan: dict[str, Any] = {
            "armed": False,
            "from_slot": active.slot if active is not None else None,
            "to_slot": None,
            "cross_org": False,
            "pinned_warn_slots": warn,
        }
        if active is None:
            return plan
        pending = handoff or _row_weekly_peak(active, excluded) >= (weekly - window)
        if not pending:
            return plan
        identities = self._identities_for_guard()
        active_org = (identities.get(active.slot) or ("", ""))[1]
        wall_fn = getattr(self, "_wall", time.time)
        best = harvest_best_slot(
            tuple(r for r in rows if r.slot != active.slot),
            sentinels=sentinels,
            identities=identities,
            prefer_org=active_org or None,
            models=models or ("all",),
            now=float(wall_fn()),
            require_fable_if_fleet_has_it=bool(settings.get("belkins_fable_guard", True)),
            allow_scoped_fallback=bool(excluded),
        )
        if best is None:
            return plan
        best_org = (identities.get(best.slot) or ("", ""))[1]
        cross = bool(active_org and best_org and best_org != active_org)
        plan["to_slot"] = best.slot
        plan["cross_org"] = cross
        plan["armed"] = cross
        return plan

    def _publish_compact_armed(self, plan: Mapping[str, Any] | None = None) -> bool:
        """Write ``.compact_armed.json`` (atomic, ``0o600``) when its content changed.

        No I/O at all while the plan is unchanged; the very first call costs one
        ``stat`` when the plan is quiet (to retract a stale armed file)."""
        home = self._compact_dir()
        if home is None:
            return False
        try:
            current = dict(plan) if plan is not None else self._compaction_plan()
        except Exception as exc:
            self._log.debug("accounts: compaction plan skipped: %r", exc)
            return False
        with self._lock:
            last = getattr(self, "_armed_published", None)
        if last == current:
            return False
        path = Path(home) / COMPACT_ARMED_FILENAME
        quiet = not current["armed"] and not current["pinned_warn_slots"]
        if last is None and quiet and not path.exists():
            with self._lock:
                self._armed_published = current
            return False
        wall_fn = getattr(self, "_wall", time.time)
        payload = {
            "armed": bool(current["armed"]),
            "ts": float(wall_fn()),
            "from_slot": current["from_slot"],
            "to_slot": current["to_slot"],
            "cross_org": bool(current["cross_org"]),
            "pinned_warn_slots": [int(s) for s in current["pinned_warn_slots"]],
        }
        if not _write_private_json_atomic(path, payload):
            return False
        with self._lock:
            self._armed_published = current
        return True

    def has_compact_armed(self) -> bool:
        """Whether ``.compact_armed.json`` last published ``armed=True`` (zero I/O)."""
        with self._lock:
            published = getattr(self, "_armed_published", None)
        return bool(isinstance(published, Mapping) and published.get("armed") is True)

    @staticmethod
    def _seed_existing_marks_cutoff(
        path: Path, size: int, floor_cutoff: float
    ) -> tuple[float, frozenset[bytes]]:
        """Highest ``ts`` (and raw lines at that ``ts``) in a pre-existing marks file."""
        newest = floor_cutoff
        newest_raw: set[bytes] = set()
        if size <= 0:
            return newest, frozenset()
        start = max(0, size - _COMPACT_MARKS_MAX_READ)
        try:
            with path.open("rb") as fh:
                fh.seek(start)
                data = fh.read(size - start)
        except OSError:
            return newest, frozenset()
        if start > 0:
            nl = data.find(b"\n")
            data = b"" if nl == -1 else data[nl + 1 :]
        last_nl = data.rfind(b"\n")
        whole = data[: last_nl + 1] if last_nl != -1 else b""
        for raw in whole.splitlines():
            try:
                obj = json.loads(raw.decode("utf-8", errors="replace"))
            except Exception:
                continue
            if not isinstance(obj, dict):
                continue
            ts = obj.get("ts")
            if isinstance(ts, bool) or not isinstance(ts, (int, float)) or not math.isfinite(float(ts)):
                continue
            ts_f = float(ts)
            if ts_f > newest:
                newest = ts_f
                newest_raw = {bytes(raw)}
            elif ts_f == newest:
                newest_raw.add(bytes(raw))
        return newest, frozenset(newest_raw)

    def _read_new_compact_marks(self) -> list[dict[str, Any]]:
        """Whole new lines of ``.compact_marks.jsonl`` since the last read, parsed.

        One ``stat`` when nothing was appended. When the file already exists at
        first sighting, only its end is recorded (history is never replayed);
        when it does not exist yet, ``(None, 0)`` is recorded so the very first
        hook mark that creates the file is read from byte 0 instead of swallowed.
        Integer-second hook timestamps (``date +%s``) get a 1.5 s floor tolerance
        against the float wall clock. At most 256 KiB per read."""
        home = self._compact_dir()
        if home is None:
            return []
        path = Path(home) / COMPACT_MARKS_FILENAME
        wall_fn = getattr(self, "_wall", time.time)
        try:
            st = path.stat()
        except OSError:
            cutoff = max(0.0, float(wall_fn()) - _COMPACT_MARK_TS_FLOOR_SLACK_S)
            with self._lock:
                prev_last = float(getattr(self, "_marks_last_ts", 0.0) or 0.0)
                self._marks_pos = (None, 0)
                self._marks_last_ts = max(prev_last, cutoff)
                if cutoff > prev_last:
                    self._marks_last_ts_raw = frozenset()
            return []
        ino, size = int(st.st_ino), int(st.st_size)
        with self._lock:
            pos = getattr(self, "_marks_pos", None)
            last_ts = float(getattr(self, "_marks_last_ts", 0.0) or 0.0)
            last_raw = frozenset(getattr(self, "_marks_last_ts_raw", ()) or ())
        if pos is None:
            cutoff = max(0.0, float(wall_fn()) - _COMPACT_MARK_TS_FLOOR_SLACK_S)
            seed_ts, seed_raw = self._seed_existing_marks_cutoff(path, size, cutoff)
            with self._lock:
                self._marks_pos = (ino, size)
                self._marks_last_ts = seed_ts
                self._marks_last_ts_raw = seed_raw
            return []
        if pos == (ino, size):
            return []
        same_inode_append = pos[0] is not None and pos[0] == ino and size >= pos[1]
        start = pos[1] if same_inode_append else 0
        cut = False
        if size - start > _COMPACT_MARKS_MAX_READ:
            start = size - _COMPACT_MARKS_MAX_READ
            cut = True
        try:
            with path.open("rb") as fh:
                fh.seek(start)
                data = fh.read(size - start)
        except OSError:
            return []
        data_offset = start
        if cut:
            nl = data.find(b"\n")
            skipped = len(data) if nl == -1 else nl + 1
            data = data[skipped:]
            data_offset = start + skipped
        last_nl = data.rfind(b"\n")
        whole = data[: last_nl + 1] if last_nl != -1 else b""
        consumed_to = data_offset + len(whole)
        out: list[dict[str, Any]] = []
        newest = last_ts
        newest_raw: set[bytes] = set(last_raw)
        for raw in whole.splitlines():
            try:
                obj = json.loads(raw.decode("utf-8", errors="replace"))
            except Exception:
                continue
            if not isinstance(obj, dict):
                continue
            ts = obj.get("ts")
            if isinstance(ts, bool) or not isinstance(ts, (int, float)) or not math.isfinite(float(ts)):
                continue
            ts_f = float(ts)
            floor_last = math.floor(last_ts) if isinstance(ts, int) else last_ts
            if ts_f < floor_last:
                continue
            if ts_f <= last_ts and not same_inode_append and raw in last_raw:
                continue
            if ts_f > newest:
                newest = ts_f
                newest_raw = {bytes(raw)}
            elif ts_f == newest:
                newest_raw.add(bytes(raw))
            out.append(_scrub_compact_mark(obj))
        with self._lock:
            self._marks_pos = (ino, consumed_to)
            self._marks_last_ts = newest
            self._marks_last_ts_raw = frozenset(newest_raw)
        return out

    def _compaction_followers_hold(
        self, marks: Iterable[Mapping[str, Any]], *, wall_now: float
    ) -> str | None:
        """Why a compaction-boundary switch must wait, or ``None`` when it may go.

        A cross-org move of the default login drops the thinking of EVERY
        default-profile session mid-turn (E4), not only the one that compacted.
        So it waits while any OTHER registry record is freshly ``busy`` or
        ``waiting`` (the 5-minute freshness rule of the Thinking Guard), and while
        the registry cannot be read: an unreadable record, a failed read, or no
        registry access at all counts as a live follower, never as none. The
        compacting sessions are the qualifying marks' ``session_id``s; a mark
        without one excludes nobody, so a busy record then holds too.
        """
        if not self._ownership_io_allowed():
            return "the session registry cannot be read here"
        try:
            from . import fleet

            records, unreadable = fleet.read_registry(fleet.sessions_dir())
        except Exception as exc:
            self._log.debug("accounts: registry unreadable at a compaction boundary: %r", exc)
            return "the session registry could not be read"
        self._stash_registry(records)
        if unreadable:
            return f"{int(unreadable)} session record(s) could not be read"
        compacting = {
            str(m.get("session_id") or "").strip()
            for m in marks
            if isinstance(m, Mapping) and _compaction_mark_qualifies(m, now=wall_now, platform=sys.platform)
        }
        compacting.discard("")
        others = [
            r
            for r in records
            if isinstance(r, Mapping) and str(r.get("sessionId") or "").strip() not in compacting
        ]
        # A follower at a permission prompt is mid-turn however long it has waited (as
        # control.py reads "waiting"); only "busy" takes the Thinking Guard's 5-minute
        # freshness rule. The re-read of 5 Dec 2026 switched to #2 under a follower that
        # had sat at a prompt for 10 minutes.
        waiting = sum(1 for r in others if str(r.get("status") or "").strip().lower() == "waiting")
        mid_turn = waiting + _fresh_busy_session_count(others)
        if mid_turn > 0:
            return f"{mid_turn} other session(s) are mid-turn"
        return None

    def _maybe_switch_at_compaction(self) -> str | None:
        """Switch the default login at a follower's compaction boundary, or ``None``.

        Fires only when a new qualifying mark arrived (a default-profile follower,
        ``PreCompact`` on macOS / ``SessionStart`` ``compact`` elsewhere), autoswitch
        is on, no manual switch is inside its 180 s grace, no switch happened in
        the last 120 s, :meth:`_compaction_plan` is armed - which requires the
        target to be in a different organization - and no OTHER session is
        mid-turn or unreadable (:meth:`_compaction_followers_hold`). Never a
        same-org switch. Callers run it after the Thinking Guard and the tick
        gate, never in front of them."""
        try:
            marks = self._read_new_compact_marks()
        except Exception as exc:
            self._log.debug("accounts: compaction marks unreadable: %r", exc)
            return None
        if not marks:
            return None
        wall_fn = getattr(self, "_wall", time.time)
        wall_now = float(wall_fn())
        if not any(_compaction_mark_qualifies(m, now=wall_now, platform=sys.platform) for m in marks):
            return None
        try:
            if not self.autoswitch_enabled():
                return None
        except Exception:
            return None
        with self._lock:
            manual_until = float(getattr(self, "_manual_hold_until", 0.0) or 0.0)
            last_switch = float(getattr(self, "_last_switch_wall", 0.0) or 0.0)
        if time.monotonic() < manual_until:
            self._log.info("accounts: follower compacted inside the manual-switch grace; not switching")
            return None
        if last_switch and (wall_now - last_switch) < COMPACTION_SWITCH_COOLDOWN_S:
            self._log.info("accounts: follower compacted inside the switch cooldown; not switching")
            return None
        try:
            plan = self._compaction_plan()
        except Exception as exc:
            self._log.debug("accounts: compaction plan failed: %r", exc)
            return None
        target = plan.get("to_slot")
        if not (plan.get("armed") and plan.get("cross_org") and target is not None):
            return None
        backend = self._backend_or_none()
        if backend is None:
            return None
        hold = self._compaction_followers_hold(marks, wall_now=wall_now)
        if hold is not None:
            # Held, not consumed into a switch: the Thinking Guard's own hold
            # (`_handoff_armed`, its start time) is left exactly as it was.
            self._log.info("accounts: follower compacted but %s; not switching at this boundary", hold)
            return None
        label = self._switch_label(str(target))
        if not self._attempt_switch(backend, str(target)):
            return None
        alias = self._alias_for_ref({"number": target}) or str(target)
        if _is_real_claude_swap(backend):
            _clear_stale_credit_cache(backend.switcher)
        with self._lock:
            self._expect_active = str(target)
            self._external_alert = None
            self._handoff_armed = False
            self._guard_hold_started_at = 0.0
            self._bypass_guard_once = False
            self._event_log.append(f"{_stamp()} compaction boundary \u2192 {label} (cross-org)")
        self._log.info("accounts: follower compacted; cross-org switch -> %s at the boundary", label)
        self._note_switch_wall()
        self._refresh_after_switch()
        self._after_real_switch(alias, slot=target if isinstance(target, int) else None)
        self._publish_compact_armed()
        return alias

    def _mirror_local_setting(self, enabled: bool) -> None:
        """Best-effort write-back of the toggle into our own settings store."""
        setter = getattr(self._settings_obj, "set", None)
        if not callable(setter):
            return
        try:
            setter("autoswitch_enabled", enabled)
        except Exception as exc:
            self._log.debug("accounts: local settings mirror failed: %r", exc)

    # -- AccountSource: autoswitch evaluation -----------------------------

    def next_tick_in(self) -> float | None:
        """Seconds until the next autoswitch evaluation is due, or ``None``.

        Read-only: it starts no engine, calls no claude-swap code, and moves no
        schedule - it only reports the deadline :meth:`evaluate_autoswitch`
        already set. The worker uses it to size its sleep, so the engine keeps
        claude-swap's cadence (SPEC 3.5) instead of being rounded up to the
        60 s UI tick: with ``autoswitch.intervalSeconds`` at 15 s the engine
        used to be evaluated once a minute, four times later than configured.

        ``None`` means "no schedule of ours to honour" - autoswitch is off (the
        file is the source of truth, so a ``cswap config set`` is seen without
        a restart) or the toggle could not be read. ``0.0`` means due now.
        """
        try:
            if not self.autoswitch_enabled():
                return None
        except Exception as exc:  # pragma: no cover - the toggle read is guarded
            self._log.debug("accounts: autoswitch toggle unreadable: %r", exc)
            return None
        with self._lock:
            due = self._next_tick_at
        return max(0.0, due - time.monotonic())

    def evaluate_autoswitch(self) -> str | None:
        """Run one autoswitch evaluation at claude-swap's cadence.

        One ``AutoSwitchEngine.tick()`` per due call - the same tick
        ``cswap auto`` runs, sharing ``autoswitch_state.json`` and the
        ``autoswitch.*`` policy. We drive the ticks ourselves instead of
        hosting ``run_loop()`` so the widget owns exactly one scheduler and can
        stop instantly when the toggle flips.

        The next-due time comes from the engine's own delay computation, so
        cooldowns, reset-parking and the store's poll plan are honoured rather
        than re-derived here.

        Returns:
            The alias of the account switched to, or ``None`` when nothing
            happened - including when the toggle is off, when the tick is not
            yet due, and when claude-swap is unavailable.
        """
        if not self.autoswitch_enabled():
            self._stop_engine()
            return None

        # The compaction-boundary switch is NOT tried here: it runs after the
        # tick gate and after the tick's Thinking Guard (end of this method), so
        # a follower's mark can never jump either of them (MUST 1, 5 Dec 2026).
        now = time.monotonic()
        with self._lock:
            if now < self._next_tick_at:
                return None
            manual_until = getattr(self, "_manual_hold_until", 0.0)
            snap_now = self._snapshot
            backend_now = getattr(self, "_backend", None)
            wall_fn = getattr(self, "_wall", time.time)
            pre_excluded = tuple(getattr(self, "_scoped_fallback_excluded", ()) or ())
        wall_now = float(wall_fn()) if callable(wall_fn) else time.time()
        if now < manual_until:
            rows_now = self._current_rows_for_guard()
            if not pre_excluded and rows_now:
                with self._lock:
                    sent_for_fb = dict(getattr(self, "_sentinels", None) or {})
                    cached_models = tuple(getattr(self, "_policy_models_cache", ()) or ())
                settings_map_now = _as_mapping(getattr(self, "_settings_obj", None)) or {}
                pre_excluded = fleet_exhausted_scoped_models(
                    rows_now,
                    models=cached_models or ("all",),
                    sentinels=sent_for_fb,
                    require_fable_if_fleet_has_it=bool(
                        settings_map_now.get("belkins_fable_guard", True)
                    ),
                )
            if not _snapshot_active_at_limit(
                snap_now,
                now=wall_now,
                backend=backend_now,
                exclude_scoped=pre_excluded,
            ):
                # Honour an explicit manual switch for its grace window unless the
                # active account is hard at-limit (>=99%) or failed.
                active_now = next((r for r in rows_now if r.is_active), None)
                with self._lock:
                    sent_now = dict(self._sentinels)
                if (
                    active_now is None
                    or (not active_now.attention_note and active_now.slot not in sent_now)
                ):
                    return None

        engine = self._ensure_engine()
        if engine is None:
            # Autoswitch is ON but the engine will not start (a malformed
            # `autoswitch` section, an incompatible upstream). Every OTHER
            # autoswitch failure reaches the menu bar as an alert; this one
            # reached only `last_error`, whose sole reader is a no-op once any
            # account row exists — so the toggle read ON while nothing was
            # switching, indefinitely and silently (2026-08-26).
            with self._lock:
                self._next_tick_at = time.monotonic() + _BACKEND_RETRY_S
                self._alert = (
                    ALERT_ERROR,
                    f"{ENGINE_UNAVAILABLE_PREFIX}"
                    f"{self._last_error or 'unknown reason'}",
                )
            return None

        # Construction succeeded: retract our own engine-unavailable alert
        # rather than waiting for a tick that happens to emit a qualifying
        # event. Without this the widget could sit on "⚠ autoswitch" long
        # after autoswitch recovered — the same stale-verdict bug this
        # feature exists to end, reintroduced by its own error path
        # (2026-08-26, second pre-ship gate pass). Matched on OUR prefix so an
        # `error` verdict the engine itself emitted is never swallowed.
        with self._lock:
            standing = self._alert
            if (
                standing is not None
                and standing[0] == ALERT_ERROR
                and standing[1].startswith(ENGINE_UNAVAILABLE_PREFIX)
            ):
                self._alert = None

        import dataclasses

        with self._lock:
            bypass_once = bool(getattr(self, "_bypass_guard_once", False))
            self._bypass_guard_once = False

        orig_policy = getattr(engine, "settings", None)
        orig_models = self._engine_models(engine, orig_policy)
        fallback_models, exhausted_names = self._resolve_scoped_fallback(
            engine,
            orig_policy,
            wall_now=wall_now,
            backend=backend_now,
        )
        self._record_scoped_fallback_state(exhausted_names, orig_models)

        def _build_tick_policy(
            models_override: tuple[str, ...] | None,
            excluded_names: tuple[str, ...],
        ) -> tuple[Any | None, bool, bool]:
            guarded = self._thinking_guard_policy(
                engine,
                orig_policy,
                exclude_scoped=excluded_names,
                bypass_guard_once=bypass_once,
            )
            base = guarded if guarded is not None else orig_policy
            if models_override is not None and base is not None and dataclasses.is_dataclass(base):
                model_str = ",".join(models_override) if models_override else None
                try:
                    base = dataclasses.replace(base, model=model_str)
                except Exception:
                    pass
            effective_models = (
                models_override if models_override is not None else orig_models
            )
            hold_stale, bypass_stale_429 = self._evaluate_active_stale_follower_guard(
                engine,
                policy=base if base is not None else orig_policy,
                effective_models=effective_models,
                excluded_scoped=excluded_names,
                wall_now=wall_now,
                backend=backend_now,
                bypass_once=bypass_once,
            )
            policy_out = base if (guarded is not None or models_override is not None) else None
            if base is not None and dataclasses.is_dataclass(base) and hasattr(base, "unhealthy_ticks"):
                if hold_stale:
                    cur_ut = _safe_int(getattr(base, "unhealthy_ticks", 3), default=3)
                    try:
                        policy_out = dataclasses.replace(
                            base,
                            unhealthy_ticks=max(cur_ut + 1000, 9999),
                        )
                    except Exception:
                        pass
                elif bypass_stale_429:
                    try:
                        replace_kw: dict[str, Any] = {"unhealthy_ticks": 1}
                        if hasattr(base, "cooldown_seconds"):
                            replace_kw["cooldown_seconds"] = 0.0
                        policy_out = dataclasses.replace(base, **replace_kw)
                    except Exception:
                        pass
            return policy_out, hold_stale, bypass_stale_429

        def _run_tick_with_override(
            policy_override: Any | None,
            models_override: tuple[str, ...] | None,
            *,
            hold_active_stale: bool = False,
        ) -> Any:
            has_models_attr = hasattr(engine, "_models")
            saved_models = getattr(engine, "_models", None) if has_models_attr else None
            has_check_attr = hasattr(engine, "_model_check_done")
            saved_check = (
                getattr(engine, "_model_check_done", None) if has_check_attr else None
            )
            has_unhealthy_attr = hasattr(engine, "_unhealthy_ticks")
            try:
                if policy_override is not None:
                    engine.settings = policy_override
                if models_override is not None and has_models_attr:
                    engine._models = tuple(models_override)
                    if has_check_attr:
                        engine._model_check_done = True
                if hold_active_stale and has_unhealthy_attr:
                    engine._unhealthy_ticks = 0
                # tick() documents that it never raises; wrapped anyway, because a
                # raising tick must not kill the widget's worker thread.
                return engine.tick()
            except Exception as exc:
                self._record_error("autoswitch tick failed", exc)
                return None
            finally:
                if hold_active_stale and has_unhealthy_attr:
                    try:
                        engine._unhealthy_ticks = 0
                    except Exception:
                        pass
                if policy_override is not None and orig_policy is not None:
                    try:
                        engine.settings = orig_policy
                    except Exception:
                        pass
                if models_override is not None and has_models_attr:
                    try:
                        engine._models = saved_models
                    except Exception:
                        pass
                if models_override is not None and has_check_attr:
                    try:
                        engine._model_check_done = saved_check
                    except Exception:
                        pass

        ev_lock = getattr(self, "_event_lock", None)
        if ev_lock is not None:
            with ev_lock:
                pre_event_count = len(getattr(self, "_events", ()) or ())
        else:
            pre_event_count = len(getattr(self, "_events", ()) or ())

        tick_policy, hold_active_stale, _bypass_stale = _build_tick_policy(
            fallback_models, exhausted_names
        )
        outcome = _run_tick_with_override(
            tick_policy, fallback_models, hold_active_stale=hold_active_stale
        )

        # Boundary tick: if the pre-tick store did not yet show universal scoped
        # exhaustion, but this tick's escalation refresh just discovered that
        # every switchable seat hit 100% on a scoped model (e.g. Fable) while
        # 5h/7d capacity remains, re-evaluate once immediately on the now-fresh
        # cache so the active account never sits stranded on a 100% 7d seat.
        if fallback_models is None and (
            getattr(outcome, "name", None) == "BLOCKED" or outcome == 3
        ):
            if ev_lock is not None:
                with ev_lock:
                    emitted_all_exhausted = any(
                        str(getattr(ev, "kind", "") or "") == ALERT_ALL_EXHAUSTED
                        for ev in (getattr(self, "_events", ()) or ())[pre_event_count:]
                    )
            else:
                emitted_all_exhausted = any(
                    str(getattr(ev, "kind", "") or "") == ALERT_ALL_EXHAUSTED
                    for ev in (getattr(self, "_events", ()) or ())[pre_event_count:]
                )
            if emitted_all_exhausted:
                post_models, post_exhausted = self._resolve_scoped_fallback(
                    engine,
                    orig_policy,
                    wall_now=wall_now,
                    backend=backend_now,
                )
                if post_models is not None and post_exhausted:
                    events_list = getattr(self, "_events", None)
                    if isinstance(events_list, list):
                        if ev_lock is not None:
                            with ev_lock:
                                del events_list[pre_event_count:]
                        else:
                            del events_list[pre_event_count:]
                    self._record_scoped_fallback_state(post_exhausted, orig_models)
                    retry_policy, retry_hold, _retry_bypass = _build_tick_policy(
                        post_models, post_exhausted
                    )
                    hold_active_stale = retry_hold
                    outcome = _run_tick_with_override(
                        retry_policy, post_models, hold_active_stale=retry_hold
                    )

        if hold_active_stale:
            # If the tick itself refreshed the active entry cleanly (429 cleared),
            # drop the standing hold counter right away rather than waiting a tick.
            _post_num, post_entry = self._active_entry_for_guard(engine)
            if post_entry is not None and not _entry_is_429_blind(post_entry, wall_now):
                with self._lock:
                    self._active_stale_held_count = 0
                    self._active_stale_hold_logged_key = None

        delay = self._tick_delay(engine, outcome)
        with self._lock:
            self._next_tick_at = time.monotonic() + delay
            self._compaction_thresholds = (
                _float_or(getattr(orig_policy, "threshold", None), 90.0),
                _float_or(getattr(orig_policy, "weekly_threshold", None), DEFAULT_WEEKLY_LINE_PCT),
            )
        switched = self._drain_events()
        if switched:
            self._after_real_switch(switched)
        else:
            # The tick did not move (the Thinking Guard may be holding it): a
            # follower's compaction boundary can still be the moment, under the
            # other-followers check of `_compaction_followers_hold`.
            switched = self._maybe_switch_at_compaction()
            if switched:
                return switched
        self._publish_compact_armed()
        return switched

    @staticmethod
    def _engine_models(engine: Any, orig_policy: Any) -> tuple[str, ...]:
        """Return the configured scoped model tuple watched by *engine*."""
        raw = getattr(engine, "_models", None)
        if isinstance(raw, (tuple, list)):
            return tuple(str(m).strip() for m in raw if str(m).strip())
        return _parse_policy_models(orig_policy)

    def _resolve_scoped_fallback(
        self,
        engine: Any,
        orig_policy: Any,
        *,
        wall_now: float,
        backend: Any | None = None,
    ) -> tuple[tuple[str, ...] | None, tuple[str, ...]]:
        """Detect fleet-wide scoped-window exhaustion and return fallback models.

        When ``autoswitch.model`` watches scoped model limits (e.g. ``"all"`` or
        ``"Fable"``) and EVERY measured switchable candidate (plus the active
        account if it reports that window) is ``>= 100%`` (non-expired) on a
        scoped window while at least one candidate still has ``5h``/``7d``
        general-pool headroom, returns ``(effective_models, exhausted_names)``
        so the engine seamlessly continues proactive/at-limit rotation on
        ``5h``/``7d`` (Opus/Sonnet/Haiku) instead of freezing on
        ``AllExhaustedEvent``. The instant any seat's scoped window resets or
        drops below ``100%``, returns ``(None, ())`` so full model-aware
        switching resumes automatically.
        """
        orig_models = self._engine_models(engine, orig_policy)
        if not orig_models:
            return None, ()
        wanted_low = {m.lower() for m in orig_models if m}
        if not wanted_low:
            return None, ()
        match_all = "all" in wanted_low

        settings_map = _as_mapping(getattr(self, "_settings_obj", None)) or {}
        fable_guard_on = bool(settings_map.get("belkins_fable_guard", True))
        with self._lock:
            smap = dict(getattr(self, "_sentinels", None) or {})
        rows_cache = self._current_rows_for_guard()
        rows_by_num = {str(r.slot): r for r in rows_cache}
        exclude_non_fable = fable_guard_on and fleet_has_fable_accounts(
            rows_cache, sentinels=smap
        )

        switcher = getattr(engine, "switcher", None)
        entries_fn = getattr(switcher, "usage_entries_by_account", None)
        switchable_fn = getattr(switcher, "switchable_account_numbers", None)

        if callable(entries_fn) and callable(switchable_fn):
            try:
                entries = entries_fn(fetch=set())
                switchable = [str(n) for n in switchable_fn()]
            except Exception:
                entries = None
                switchable = []
            if isinstance(entries, Mapping) and switchable:
                cur_fn = getattr(switcher, "current_account_number", None)
                try:
                    current_raw = cur_fn() if callable(cur_fn) else None
                except Exception:
                    current_raw = None
                current = str(current_raw) if current_raw is not None else None

                quarantined: set[str] = set()
                read_state = getattr(engine, "_read_state", None)
                if callable(read_state):
                    try:
                        st = read_state()
                        q = st.get("quarantine") if isinstance(st, Mapping) else None
                        if isinstance(q, Mapping):
                            quarantined = {str(k) for k in q.keys()}
                    except Exception:
                        quarantined = set()

                kind_fn = getattr(switcher, "account_kind_for", None)
                candidates: list[str] = []
                for num in switchable:
                    if num == current or num in quarantined:
                        continue
                    if callable(kind_fn):
                        try:
                            if kind_fn(num) == "api_key":
                                continue
                        except Exception:
                            pass
                    row = rows_by_num.get(num)
                    if row is not None:
                        if (
                            row.disabled
                            or not row.switchable
                            or row.attention_note
                            or row.slot in smap
                            or bool(getattr(row, "plan_expired", False))
                        ):
                            continue
                        if exclude_non_fable and row_lacks_fable_quota(row):
                            continue
                    candidates.append(num)

                if not candidates:
                    return None, ()

                live_candidate_usage: list[Mapping[str, Any]] = []
                for num in candidates:
                    entry = entries.get(num)
                    if entry is None:
                        return None, ()
                    if getattr(entry, "sentinel", None) is not None:
                        continue
                    dec_fn = getattr(entry, "decision_value", None)
                    val = dec_fn() if callable(dec_fn) else None
                    if not isinstance(val, Mapping):
                        val = getattr(entry, "last_good", None)
                    if not isinstance(val, Mapping):
                        return None, ()
                    live_candidate_usage.append(val)

                if not live_candidate_usage:
                    return None, ()
                if not any(
                    _usage_has_general_headroom(u, wall_now, backend)
                    for u in live_candidate_usage
                ):
                    return None, ()

                active_usage: Mapping[str, Any] | None = None
                if current is not None:
                    a_entry = entries.get(current)
                    if a_entry is not None and getattr(a_entry, "sentinel", None) is None:
                        dec_fn = getattr(a_entry, "decision_value", None)
                        a_val = dec_fn() if callable(dec_fn) else None
                        if not isinstance(a_val, Mapping):
                            a_val = getattr(a_entry, "last_good", None)
                        if isinstance(a_val, Mapping):
                            active_usage = a_val

                observed: dict[str, str] = {}
                scan_usages = (
                    [*live_candidate_usage, active_usage]
                    if active_usage is not None
                    else list(live_candidate_usage)
                )
                for u in scan_usages:
                    raw_scoped = u.get("scoped")
                    if not isinstance(raw_scoped, (list, tuple)):
                        continue
                    for item in raw_scoped:
                        if not isinstance(item, Mapping):
                            continue
                        name = item.get("name")
                        pct = item.get("pct")
                        if (
                            not isinstance(name, str)
                            or isinstance(pct, bool)
                            or not isinstance(pct, (int, float))
                        ):
                            continue
                        low = name.strip().lower()
                        if low and (match_all or low in wanted_low):
                            observed.setdefault(low, name.strip())

                if not observed:
                    return None, ()

                exhausted_low: set[str] = set()
                exhausted_names: list[str] = []
                for low, display in observed.items():
                    if not all(
                        _usage_scoped_exhausted(u, low, wall_now, backend) is True
                        for u in live_candidate_usage
                    ):
                        continue
                    if (
                        active_usage is not None
                        and _usage_scoped_exhausted(active_usage, low, wall_now, backend)
                        is False
                    ):
                        continue
                    exhausted_low.add(low)
                    exhausted_names.append(display)

                if not exhausted_low:
                    return None, ()

                if match_all:
                    effective = tuple(
                        disp for low, disp in observed.items() if low not in exhausted_low
                    )
                else:
                    effective = tuple(
                        m for m in orig_models if m.lower() not in exhausted_low
                    )
                return effective, tuple(exhausted_names)

        # Fallback for minimal test-double switchers without usage_entries_by_account.
        if not rows_cache:
            return None, ()
        exhausted_names = fleet_exhausted_scoped_models(
            rows_cache,
            models=orig_models,
            sentinels=smap,
            require_fable_if_fleet_has_it=fable_guard_on,
        )
        if not exhausted_names:
            return None, ()
        exhausted_low = {m.lower() for m in exhausted_names}
        if match_all:
            observed_rows: dict[str, str] = {}
            for r in rows_cache:
                if r.disabled or not r.switchable or r.attention_note or r.slot in smap:
                    continue
                if exclude_non_fable and row_lacks_fable_quota(r):
                    continue
                for name, pct in r.scoped_windows or ():
                    if pct is None:
                        continue
                    low = str(name).strip().lower()
                    if low:
                        observed_rows.setdefault(low, str(name).strip())
            effective = tuple(
                disp for low, disp in observed_rows.items() if low not in exhausted_low
            )
        else:
            effective = tuple(m for m in orig_models if m.lower() not in exhausted_low)
        return effective, exhausted_names

    def _record_scoped_fallback_state(
        self,
        exhausted_names: tuple[str, ...],
        orig_models: tuple[str, ...],
    ) -> None:
        """Update cached fallback state and log once per transition."""
        with self._lock:
            prev = tuple(getattr(self, "_scoped_fallback_excluded", ()) or ())
            if prev == exhausted_names:
                return
            self._scoped_fallback_excluded = exhausted_names
            event_log = getattr(self, "_event_log", None)
        log = getattr(self, "_log", LOGGER)
        if exhausted_names:
            names_txt = ", ".join(exhausted_names)
            log.info(
                "accounts: all switchable seats are 100%% on %s; falling back to "
                "5h/7d auto-rotation until %s resets",
                names_txt,
                names_txt,
            )
            if event_log is not None:
                with self._lock:
                    event_log.append(
                        f"{_stamp()} {names_txt} 100% fleet-wide → rotating on 5h/7d until reset"
                    )
        elif prev:
            prev_txt = ", ".join(prev)
            restored_txt = ", ".join(orig_models) if orig_models else "all"
            log.info(
                "accounts: %s capacity returned; restoring full model-aware autoswitch (%s)",
                prev_txt,
                restored_txt,
            )
            if event_log is not None:
                with self._lock:
                    event_log.append(
                        f"{_stamp()} {prev_txt} recovered → restored model-aware autoswitch"
                    )

    def scoped_fallback_models(self) -> tuple[str, ...]:
        """Scoped model name(s) currently bypassed due to fleet-wide 100% exhaustion."""
        with self._lock:
            return tuple(getattr(self, "_scoped_fallback_excluded", ()) or ())

    def _current_rows_for_guard(self) -> tuple[AccountRow, ...]:
        """Return cached AccountRows (building from the latest snapshot if needed)."""
        with self._lock:
            rows_cache = getattr(self, "_rows_cache", ()) or ()
            snapshot = getattr(self, "_snapshot", None)
        if not rows_cache and snapshot is not None:
            try:
                rows_cache = self._build_rows(snapshot)
            except Exception:
                return ()
        return rows_cache

    def _identities_for_guard(self, backend: Any | None = None) -> dict[int, tuple[str, str]]:
        """``(ino, mtime_ns, size)``-cached ``{slot: (email, organizationUuid)}`` from ``sequence.json``."""
        if backend is None:
            with self._lock:
                backend = getattr(self, "_backend", None)
        backup_dir = getattr(backend, "backup_dir", None) if backend is not None else None
        if backup_dir is None:
            return {}
        seq_path = Path(backup_dir) / "sequence.json"
        stamp = _file_stat_key(seq_path)
        if stamp is None:
            return {}
        with self._lock:
            cached = getattr(self, "_identities_cache", None)
            if cached is not None and cached[0] == stamp:
                return dict(cached[1])
        try:
            from . import fleet

            identities = fleet.account_identities(Path(backup_dir))
        except Exception:
            identities = {}
        with self._lock:
            self._identities_cache = (stamp, dict(identities))
        return identities

    def _fable_burn_map(self) -> dict[int, _FableBurnSample]:
        """Return (or lazily create for ``__new__`` stubs) the per-slot burn table."""
        burn = getattr(self, "_fable_burn", None)
        if burn is None:
            burn = {}
            self._fable_burn = burn
        return burn

    def _record_fable_sample(self, slot: int, fable_pct: float, sample_ts: float) -> None:
        """Record one ``(fable_pct, timestamp)`` sample and update EWMA velocity.

        Bounded against stale repeats (``dt < 5s``), long idle gaps (``dt > 30m``),
        and weekly resets (negative deltas). Purely in-memory.
        """
        if not (math.isfinite(fable_pct) and math.isfinite(sample_ts)):
            return
        pct = min(100.0, max(0.0, float(fable_pct)))
        ts = float(sample_ts)
        now_mono = time.monotonic()
        with self._lock:
            burn_map = self._fable_burn_map()
            prev = burn_map.get(slot)
            if prev is None:
                burn_map[slot] = _FableBurnSample(
                    last_pct=pct, last_ts=ts, recorded_mono=now_mono
                )
                return
            dt_s = ts - prev.last_ts
            if dt_s < _FABLE_BURN_MIN_DT_S:
                # Stale repeat (unchanged fetched_at) or clock jitter: keep prior state.
                return
            if dt_s > _FABLE_BURN_MAX_GAP_S:
                # Gap too long to treat as a single burst: start a fresh baseline.
                burn_map[slot] = _FableBurnSample(
                    last_pct=pct, last_ts=ts, recorded_mono=now_mono
                )
                return
            delta = pct - prev.last_pct
            if delta < 0.0:
                if delta <= -5.0:
                    # Weekly window rolled over / reset: zero velocity immediately.
                    burn_map[slot] = _FableBurnSample(
                        last_pct=pct,
                        last_ts=ts,
                        recorded_mono=now_mono,
                        ewma_rate=0.0,
                        last_jump=0.0,
                        last_jump_mono=now_mono,
                    )
                else:
                    # Small downward API jitter: clamp instantaneous burn to 0 and decay EWMA.
                    ewma = (
                        0.0
                        if prev.ewma_rate is None
                        else (1.0 - _FABLE_BURN_ALPHA) * prev.ewma_rate
                    )
                    burn_map[slot] = _FableBurnSample(
                        last_pct=pct,
                        last_ts=ts,
                        recorded_mono=now_mono,
                        ewma_rate=ewma,
                        last_jump=0.0,
                        last_jump_mono=now_mono,
                    )
                return
            inst = min(_FABLE_BURN_MAX_RATE, max(0.0, delta / (dt_s / 60.0)))
            ewma = (
                inst
                if prev.ewma_rate is None
                else (_FABLE_BURN_ALPHA * inst + (1.0 - _FABLE_BURN_ALPHA) * prev.ewma_rate)
            )
            burn_map[slot] = _FableBurnSample(
                last_pct=pct,
                last_ts=ts,
                recorded_mono=now_mono,
                ewma_rate=ewma,
                last_jump=delta,
                last_jump_mono=now_mono,
            )

    def _record_fable_samples_from_snapshot(
        self,
        snapshot: Any,
        *,
        now: float | None = None,
        backend: _Backend | None = None,
    ) -> None:
        """Extract rolled Fable percentages from *snapshot* and feed the EWMA tracker."""
        if snapshot is None:
            return
        wall_now = (
            float(now)
            if now is not None
            else float(getattr(self, "_wall", time.time)())
        )
        roll = (getattr(backend, "roll_weekly", None) if backend is not None else None) or _identity_roll
        for account in getattr(snapshot, "accounts", None) or ():
            slot = _safe_int(getattr(account, "number", ""), default=-1)
            if slot < 0:
                continue
            entry = getattr(account, "usage", None)
            last_good = getattr(entry, "last_good", None) if entry is not None else None
            if not isinstance(last_good, Mapping):
                continue
            raw_scoped = last_good.get("scoped")
            if not isinstance(raw_scoped, (list, tuple)):
                continue
            fable_pct: float | None = None
            for raw in raw_scoped:
                if not isinstance(raw, Mapping):
                    continue
                window = _safe_roll(roll, raw, wall_now)
                if _window_reset_passed(window, wall_now, backend):
                    continue
                name = window.get("name") if isinstance(window, Mapping) else None
                if isinstance(name, str) and name.strip().lower().startswith("fable"):
                    fable_pct = _pct(window)
                    if fable_pct is not None:
                        break
            if fable_pct is None:
                continue
            fetched = getattr(entry, "fetched_at", None)
            if (
                isinstance(fetched, (int, float))
                and not isinstance(fetched, bool)
                and math.isfinite(float(fetched))
            ):
                sample_ts = float(fetched)
            else:
                sample_ts = wall_now
            self._record_fable_sample(slot, fable_pct, sample_ts)
        with self._lock:
            self._last_sampled_snapshot = snapshot

    def _resolve_active_slot_cached(self) -> int | None:
        """Active slot from cached in-memory state only (zero I/O)."""
        with self._lock:
            for r in getattr(self, "_rows_cache", ()) or ():
                if r.is_active:
                    return r.slot
            last_num = getattr(self, "_last_active_number", None)
            if last_num:
                parsed = _safe_int(last_num, default=-1)
                if parsed >= 0:
                    return parsed
            snap = getattr(self, "_snapshot", None)
            if snap is not None:
                snap_num = getattr(snap, "active_number", None)
                if snap_num:
                    parsed = _safe_int(snap_num, default=-1)
                    if parsed >= 0:
                        return parsed
        return None

    def _fable_last_jump(self, slot: int | None = None) -> float:
        """Most recent positive single-interval Fable delta (%) for *slot* (zero I/O)."""
        target = self._resolve_active_slot_cached() if slot is None else int(slot)
        if target is None:
            return 0.0
        with self._lock:
            sample = self._fable_burn_map().get(target)
            if sample is None:
                return 0.0
            if (time.monotonic() - sample.recorded_mono) > _FABLE_BURN_MAX_GAP_S:
                return 0.0
            return float(sample.last_jump)

    def fable_burn_rate_pct_per_min(self, slot: int | None = None) -> float | None:
        """EWMA Fable burn velocity in ``%/min`` for *slot* (default: active), or ``None``.

        Purely in-memory (zero I/O); safe to read from any thread.
        """
        target = self._resolve_active_slot_cached() if slot is None else int(slot)
        if target is None:
            return None
        with self._lock:
            sample = self._fable_burn_map().get(target)
            if sample is None or sample.ewma_rate is None:
                return None
            if (time.monotonic() - sample.recorded_mono) > _FABLE_BURN_MAX_GAP_S:
                return None
            rate = float(sample.ewma_rate)
        if not math.isfinite(rate) or rate < 0.0:
            return None
        return round(rate, 4)

    def fable_burn_eta_minutes(self, slot: int | None = None) -> float | None:
        """Estimated minutes until *slot* (default: active) hits 100% Fable, or ``None``.

        Returns ``0.0`` when already at 100% while burning, and ``None`` when
        burn velocity is unknown or near-zero (``<= 0.01 %/min``). Purely in-memory.
        """
        target = self._resolve_active_slot_cached() if slot is None else int(slot)
        if target is None:
            return None
        rate = self.fable_burn_rate_pct_per_min(target)
        if rate is None or rate <= 0.01:
            return None
        fable_pct: float | None = None
        with self._lock:
            snap = getattr(self, "_snapshot", None)
            rows_snap = getattr(self, "_rows_cache_snapshot", None)
            sample = self._fable_burn_map().get(target)
            if snap is not None and rows_snap is not snap and sample is not None:
                fable_pct = sample.last_pct
            if fable_pct is None:
                for r in getattr(self, "_rows_cache", ()) or ():
                    if r.slot == target:
                        fable_pct = _row_live_fable_pct(r)
                        break
            if fable_pct is None and sample is not None:
                fable_pct = sample.last_pct
        if fable_pct is None:
            return None
        remaining = max(0.0, 100.0 - float(fable_pct))
        if remaining <= 0.0:
            return 0.0
        eta = remaining / rate
        return round(eta, 1) if math.isfinite(eta) else None

    def fable_guard_status(self) -> dict[str, Any]:
        """In-memory Fable Guard summary for UI/CLI (zero I/O).

        Returns ``{"enabled", "fable_slots", "excluded_slots",
        "active_eta_min", "active_burn_pct_per_min"}``.
        """
        settings_map = _as_mapping(getattr(self, "_settings_obj", None)) or {}
        enabled = bool(settings_map.get("belkins_fable_guard", True))
        with self._lock:
            rows_cache = tuple(getattr(self, "_rows_cache", ()) or ())
            smap = dict(getattr(self, "_sentinels", None) or {})
        fable_slots = sorted(
            r.slot for r in rows_cache if r.slot >= 0 and row_has_fable_quota(r)
        )
        has_healthy_fable = fleet_has_fable_accounts(rows_cache, sentinels=smap)
        excluded_slots = (
            sorted(
                r.slot for r in rows_cache if r.slot >= 0 and row_lacks_fable_quota(r)
            )
            if (enabled and has_healthy_fable)
            else []
        )
        return {
            "enabled": enabled,
            "fable_slots": fable_slots,
            "excluded_slots": excluded_slots,
            "active_eta_min": self.fable_burn_eta_minutes(),
            "active_burn_pct_per_min": self.fable_burn_rate_pct_per_min(),
        }

    def notify_local_limit_hit(self, kind: str = "rate_limit") -> None:
        """Wake autoswitch immediately after a local session hit a rate or credits limit.

        Clears the tick delay, manual grace window, and Thinking Guard hold timer
        so the next :meth:`evaluate_autoswitch` fails over without waiting out a
        poll interval or busy hold.
        """
        norm = re.sub(r"[^a-zA-Z0-9_-]", "", str(kind or "rate_limit"))[:32] or "rate_limit"
        with self._lock:
            self._next_tick_at = 0.0
            self._manual_hold_until = 0.0
            self._guard_hold_started_at = 0.0
            self._handoff_armed = False
            self._bypass_guard_once = True
            event_log = getattr(self, "_event_log", None)
            if event_log is not None:
                event_log.append(f"{_stamp()} local {norm} hit → waking autoswitch")
        log = getattr(self, "_log", LOGGER)
        log.warning(
            "accounts: local %s detected in live Claude session; bypassing grace/hold "
            "and waking autoswitch immediately",
            norm,
        )

    _GUARD_MAX_HOLD_S: Final[float] = 90.0
    """Maximum wall-clock hold for an over-threshold busy turn before releasing
    for proactive switch while ample Fable runway still remains."""

    def _active_entry_for_guard(self, engine: Any) -> tuple[str | None, Any | None]:
        """Return ``(active_slot_str, UsageEntry)`` from the engine's store (zero network),
        falling back to the cached snapshot when the switcher lacks store access."""
        switcher = getattr(engine, "switcher", None)
        cur_fn = getattr(switcher, "current_account_number", None)
        entries_fn = getattr(switcher, "usage_entries_by_account", None)
        if callable(cur_fn) and callable(entries_fn):
            try:
                current_raw = cur_fn()
                current = str(current_raw) if current_raw is not None else None
                if current is None:
                    return None, None
                entries = entries_fn(fetch=set())
                if isinstance(entries, Mapping):
                    return current, entries.get(current)
            except Exception:
                pass
        with self._lock:
            snap = getattr(self, "_snapshot", None)
        if snap is None:
            return None, None
        active_num = getattr(snap, "active_number", None)
        if active_num is None:
            return None, None
        active_str = str(active_num)
        for acc in getattr(snap, "accounts", ()) or ():
            if str(getattr(acc, "number", "")) == active_str:
                return active_str, getattr(acc, "usage", None)
        return active_str, None

    def _unprotected_live_followers(self, settings_map: Mapping[str, Any]) -> int:
        """Count live interactive default-profile followers NOT protected by
        ``follower_dialog_off`` (moving the default login would prompt them)."""
        dialog_off = settings_map.get("account_dialog_off", False) is True
        records = self._fresh_registry_records()
        if count_live_followers(records) > 0:
            env_reader = self._follower_env_reader() if dialog_off else None
            return count_asking_followers(
                records,
                account_dialog_off=dialog_off,
                env_value=env_reader,
            )
        from . import fleet

        with self._lock:
            sessions = tuple(getattr(self, "_fleet_sessions", ()) or ())
        if not sessions:
            return 0
        interactive = [row for row in sessions if fleet.is_interactive_follower(row)]
        if not interactive:
            return 0
        if not dialog_off:
            return len(interactive)
        env_reader = self._follower_env_reader()
        unprotected = 0
        for row in interactive:
            rec = {
                "pid": getattr(row, "pid", None),
                "version": getattr(row, "version", None),
            }
            if not follower_dialog_off(rec, env_reader):
                unprotected += 1
        return unprotected

    def _evaluate_active_stale_follower_guard(
        self,
        engine: Any,
        *,
        policy: Any,
        effective_models: Collection[str],
        excluded_scoped: Collection[str],
        wall_now: float,
        backend: Any | None,
        bypass_once: bool,
    ) -> tuple[bool, bool]:
        """Decide whether to hold an ``active-stale`` (usage-API 429) failover to
        protect live unprotected default-profile followers.

        Returns ``(hold_active_stale, bypass_active_stale_429)``.
        """
        settings_map = _as_mapping(getattr(self, "_settings_obj", None)) or {}
        active_num, active_entry = self._active_entry_for_guard(engine)

        five_line = _float_or(getattr(policy, "threshold", None), 90.0)
        switcher = getattr(engine, "switcher", None)
        policies_fn = getattr(switcher, "account_policies", None)
        if active_num is not None and callable(policies_fn):
            try:
                pol_map = policies_fn()
                acct_pol = pol_map.get(active_num) if isinstance(pol_map, Mapping) else None
                acct_thr = getattr(acct_pol, "threshold", None)
                if isinstance(acct_thr, (int, float)) and not isinstance(acct_thr, bool):
                    five_line = float(acct_thr)
            except Exception:
                pass
        raw_weekly = getattr(policy, "weekly_threshold", None)
        weekly_line = (
            float(raw_weekly)
            if isinstance(raw_weekly, (int, float)) and not isinstance(raw_weekly, bool)
            else five_line
        )

        is_blind_429 = _entry_is_429_blind(active_entry, wall_now) and not _entry_over_switch_line(
            active_entry,
            five_line=five_line,
            weekly_line=weekly_line,
            models=effective_models,
            exclude_scoped=excluded_scoped,
            now=wall_now,
            backend=backend,
        )

        # When this account's reading first went 429-blind below its line: kept
        # while the same account stays so (a limit-hit bypass tick included),
        # forgotten when it recovers, crosses its line, or another account is active.
        episode_key = active_num or "*"
        with self._lock:
            since_rec = getattr(self, "_active_stale_blind_since", None)
            if not is_blind_429:
                since_rec = None
                self._active_stale_cap_logged_key = None
            elif since_rec is None or since_rec[0] != episode_key:
                since_rec = (episode_key, float(wall_now))
                self._active_stale_cap_logged_key = None
            self._active_stale_blind_since = since_rec

        if not is_blind_429:
            with self._lock:
                self._active_stale_held_count = 0
                self._active_stale_hold_logged_key = None
            return False, False

        if bypass_once:
            with self._lock:
                self._active_stale_held_count = 0
                self._active_stale_hold_logged_key = None
            return False, True

        if not bool(settings_map.get("active_stale_hold_under_followers", True)):
            with self._lock:
                self._active_stale_held_count = 0
                self._active_stale_hold_logged_key = None
            return False, False

        unprotected = self._unprotected_live_followers(settings_map)
        if unprotected <= 0:
            with self._lock:
                self._active_stale_held_count = 0
                self._active_stale_hold_logged_key = None
            return False, False

        slot_int = _safe_int(active_num, default=-1)
        with self._lock:
            alias = self._alias_by_slot.get(slot_int) if slot_int >= 0 else None
        if alias and "@" in alias:
            alias = None  # an address never reaches the log: the slot stands in
        label = alias or (f"#{active_num}" if active_num else "active")

        held_s = float(wall_now) - since_rec[1] if since_rec is not None else 0.0
        if held_s >= _ACTIVE_STALE_HOLD_MAX_S:
            with self._lock:
                self._active_stale_held_count = 0
                self._active_stale_hold_logged_key = None
                cap_logged = getattr(self, "_active_stale_cap_logged_key", None) == episode_key
                self._active_stale_cap_logged_key = episode_key
            if not cap_logged:
                getattr(self, "_log", LOGGER).info(
                    "accounts: active-stale hold on %s ended after %d min (cap); normal failover resumes",
                    label,
                    int(held_s // 60),
                )
            return False, False

        with self._lock:
            prev_key = getattr(self, "_active_stale_hold_logged_key", None)
            self._active_stale_held_count = unprotected
            self._active_stale_hold_logged_key = active_num or "*"
        if prev_key != (active_num or "*"):
            getattr(self, "_log", LOGGER).info(
                "accounts: holding active-stale switch on %s (usage-API 429) to protect %d live follower(s); local limit-hit wakeup remains armed",
                label,
                unprotected,
            )
        return True, False

    def _thinking_guard_policy(
        self,
        engine: Any,
        orig_policy: Any,
        *,
        exclude_scoped: Collection[str] = (),
        bypass_guard_once: bool | None = None,
    ) -> Any | None:
        """Return a temporary ``AutoSwitchSettings`` override when Preserved-Thinking Guard is active.

        1. Separates weekly ceiling (``weekly_threshold = 88.0`` when unset) so 7-day / ``Fable``
           windows switch proactively with a 12% buffer — preventing multi-agent Fable 5.2 bursts
           from ever hitting 100% or tripping Claude Code's permanent in-process usage-credits latch.
        2. Dynamically lowers the proactive Fable/weekly trigger line when active EWMA burn rate
           is ``>= 0.8%/min`` (shifting down by ``min(10.0, burn_rate * 4.0)`` floored at ``75.0%``)
           and proportionally shrinks both the busy percentage cap and wall-clock hold duration so
           multi-tab bursts rotate ~5–8 minutes before hitting 100%.
        3. Immediately releases (no busy hold) when Fable jumped ``>= 3.0%`` in a single sample
           interval while ``>= 82%``, or after a :meth:`notify_local_limit_hit` wakeup.
        4. Otherwise holds proactive mid-turn switches briefly up to a concurrency-scaled cap
           (``max(88%, 95% - 2% * busy_count)`` 5h / ``max(88%, 93% - 1.5% * busy_count)`` 7d/Fable)
           and at most :data:`_GUARD_MAX_HOLD_S` (90 s) while any unpinned default-profile Claude
           session is freshly ``busy`` (updated within 5 min), arming a 2 s turn-boundary handoff.
           Outside a fast burn, the warmest live follower's context makes that hold longer by
           :func:`warm_hold_s` (never shorter, at most double, an unread context changes nothing).
        """
        import dataclasses
        import os

        if orig_policy is None or not dataclasses.is_dataclass(orig_policy):
            return None
        mod = type(engine).__module__
        if not mod.startswith("claude_swap") and not os.environ.get("CC_USAGE_WIDGET_SESSIONS_DIR"):
            return None
        settings_map = _as_mapping(self._settings_obj) or {}
        if not settings_map.get("belkins_thinking_guard", True):
            with self._lock:
                self._handoff_armed = False
                self._guard_hold_started_at = 0.0
                if bypass_guard_once is None:
                    self._bypass_guard_once = False
            return None

        try:
            cur_thresh = float(getattr(orig_policy, "threshold", 90.0) or 90.0)
            cur_weekly = getattr(orig_policy, "weekly_threshold", None)
            effective_weekly = float(cur_weekly) if cur_weekly is not None else DEFAULT_WEEKLY_LINE_PCT
            new_weekly = effective_weekly
            new_thresh = cur_thresh

            rows_cache = self._current_rows_for_guard()
            with self._lock:
                sentinels = dict(getattr(self, "_sentinels", None) or {})
                hold_started = float(getattr(self, "_guard_hold_started_at", 0.0) or 0.0)
                if bypass_guard_once is None:
                    bypass_once = bool(getattr(self, "_bypass_guard_once", False))
                    self._bypass_guard_once = False
                else:
                    bypass_once = bool(bypass_guard_once)

            active = next((r for r in rows_cache if r.is_active), None)
            armed = False
            next_hold_started = 0.0
            now_mono = time.monotonic()
            if (
                active is not None
                and not active.disabled
                and active.switchable
                and not active.attention_note
                and active.slot not in sentinels
            ):
                fh = 0.0 if _row_window_expired(active, "five_hour") else float(active.five_hour_pct or 0.0)
                sd = 0.0 if _row_window_expired(active, "seven_day") else float(active.seven_day_pct or 0.0)
                excluded_low = {str(m).strip().lower() for m in exclude_scoped if m}
                scoped_max = max(
                    (
                        float(pct)
                        for n, pct in (active.scoped_windows or ())
                        if pct is not None
                        and not _row_window_expired(active, n)
                        and str(n).strip().lower() not in excluded_low
                    ),
                    default=0.0,
                )
                wk_max = max(sd, scoped_max)
                fable_pct = (
                    None
                    if "fable" in excluded_low
                    else _row_live_fable_pct(active)
                )

                burn_rate = (
                    None
                    if "fable" in excluded_low
                    else self.fable_burn_rate_pct_per_min(active.slot)
                )
                last_jump = 0.0 if "fable" in excluded_low else self._fable_last_jump(active.slot)

                burn_shift = 0.0
                if burn_rate is not None and burn_rate >= _FABLE_FAST_BURN_THRESHOLD:
                    burn_shift = min(10.0, burn_rate * 4.0)
                    shifted_weekly = max(_FABLE_PREDICTIVE_FLOOR, effective_weekly - burn_shift)
                    effective_weekly = min(effective_weekly, shifted_weekly)
                    new_weekly = effective_weekly

                jump_spike = (
                    fable_pct is not None
                    and fable_pct >= _FABLE_JUMP_RELEASE_MIN_PCT
                    and last_jump >= _FABLE_JUMP_RELEASE_DELTA
                )

                from . import fleet

                records, unreadable = fleet.read_registry(fleet.sessions_dir())
                self._stash_registry(records)
                # An unreadable record may be a session mid-turn: the guard holds for it too.
                busy_count = _fresh_busy_session_count(records) + max(0, int(unreadable or 0))
                if bypass_once:
                    if busy_count > 0:
                        self._log.info(
                            "accounts: thinking guard bypassed on %s due to local limit-hit wakeup",
                            active.alias,
                        )
                elif jump_spike:
                    if busy_count > 0:
                        self._log.info(
                            "accounts: Fable spiked +%.1f%% to %.0f%% on %s; releasing busy hold "
                            "immediately (weekly line %.0f%%)",
                            last_jump,
                            fable_pct,
                            active.alias,
                            effective_weekly,
                        )
                elif busy_count > 0 and fh < 94.0 and wk_max < 93.0:
                    busy_5h_cap = max(88.0, 95.0 - 2.0 * busy_count)
                    if burn_shift > 0.0:
                        busy_7d_cap = max(
                            _FABLE_PREDICTIVE_FLOOR,
                            (93.0 - 1.5 * busy_count) - burn_shift,
                        )
                        max_hold_s = max(
                            15.0,
                            self._GUARD_MAX_HOLD_S / max(1.0, (burn_rate or 0.0) * 1.5),
                        )
                    else:
                        busy_7d_cap = max(88.0, 93.0 - 1.5 * busy_count)
                        # A warm follower holds longer (never shorter, at most double).
                        # Not under a fast burn: that hold is shortened on purpose, to
                        # rotate before the window reaches 100%.
                        max_hold_s = warm_hold_s(self._GUARD_MAX_HOLD_S, self._follower_contexts())
                    over_normal = fh >= cur_thresh or wk_max >= effective_weekly
                    if fh < busy_5h_cap and wk_max < busy_7d_cap:
                        if over_normal:
                            started = hold_started if hold_started > 0.0 else now_mono
                            elapsed = now_mono - started
                            if elapsed >= max_hold_s:
                                self._log.info(
                                    "accounts: thinking guard hold reached %.0fs/%.0fs ceiling on %s "
                                    "(5h %.0f%%, 7d/scoped %.0f%%); releasing for proactive switch",
                                    elapsed,
                                    max_hold_s,
                                    active.alias,
                                    fh,
                                    wk_max,
                                )
                            else:
                                if cur_thresh < busy_5h_cap:
                                    new_thresh = busy_5h_cap
                                if effective_weekly < busy_7d_cap:
                                    new_weekly = busy_7d_cap
                                armed = True
                                next_hold_started = started
                                self._log.info(
                                    "accounts: thinking guard holding %s (5h %.0f%% < %.0f%%, 7d/scoped %.0f%% < %.0f%%) "
                                    "for %d busy Claude session(s) [%.0fs/%.0fs]; armed turn-boundary handoff",
                                    active.alias,
                                    fh,
                                    busy_5h_cap,
                                    wk_max,
                                    busy_7d_cap,
                                    busy_count,
                                    elapsed,
                                    max_hold_s,
                                )
                        else:
                            if cur_thresh < busy_5h_cap:
                                new_thresh = busy_5h_cap
                            if effective_weekly < busy_7d_cap:
                                new_weekly = busy_7d_cap

            with self._lock:
                self._handoff_armed = armed
                self._guard_hold_started_at = next_hold_started

            if new_thresh != cur_thresh or cur_weekly is None or (cur_weekly is not None and new_weekly != float(cur_weekly)):
                return dataclasses.replace(
                    orig_policy,
                    threshold=new_thresh,
                    weekly_threshold=new_weekly,
                )
        except Exception as exc:
            self._log.debug("accounts: thinking guard check skipped: %r", exc)
        return None

    def _sync_cached_policy(self, backend: Any) -> None:
        """Refresh cached autoswitch policy fields when settings files changed on disk.

        Runs behind the same cheap ``_settings_stat_key`` gate as
        :meth:`_ensure_engine`, so policy edits (``bswap strategy`` /
        ``threshold`` / ``model`` / ``config set``) reflect in the UI even
        while autoswitch is OFF.
        """
        if not callable(getattr(backend, "settings_path", None)):
            return
        path = self._policy_path()
        if path is None:
            return
        stamp = _settings_stat_key(path)
        if stamp is None:
            return
        with self._lock:
            if stamp == self._policy_cache_stamp:
                return
        load_policy = getattr(backend, "load_policy", None)
        if not callable(load_policy):
            return
        try:
            policy = load_policy(backend.backup_dir)
        except Exception:
            return
        allowed_strats = set(supported_autoswitch_strategies()) | set(_KNOWN_V12_STRATEGIES)
        pol_strat = str(getattr(policy, "strategy", "") or "").strip().lower()
        if pol_strat not in allowed_strats:
            pol_strat = "best"
        if pol_strat == "best":
            raw_strat = _read_merged_autoswitch_section(path).get("strategy")
            if isinstance(raw_strat, str):
                raw_norm = raw_strat.strip().lower()
                if raw_norm in allowed_strats:
                    pol_strat = raw_norm
        try:
            thresh_val: float | None = float(policy.threshold)
        except (AttributeError, TypeError, ValueError):
            thresh_val = None
        models_val = _parse_policy_models(policy)
        with self._lock:
            self._policy_threshold = thresh_val
            self._policy_models_cache = models_val
            self._policy_strategy = pol_strat
            self._policy_cache_stamp = stamp

    def _ensure_engine(self) -> Any | None:
        """The live engine, (re)built when policy changed. ``None`` on failure.

        Rebuilding on a changed ``settings.json`` mtime is what makes
        ``cswap config set autoswitch.threshold 95`` take effect without
        restarting the widget - the engine snapshots its settings at
        construction. On a live ``claude_swap`` backend where ``autoswitch.model``
        was never configured, seeds ``"all"`` so per-model weekly windows
        (``Fable``, ``Opus``, ``Sonnet``) always participate in autoswitch, and
        wraps the switcher in :class:`_FableGuardSwitcher` so Team/Pro accounts
        lacking a Fable allowance are never chosen for Fable auto-rotation.
        """
        import dataclasses

        backend = self._backend_or_none()
        if backend is None:
            return None

        path = self._policy_path()
        write_path = self._policy_write_path() or path
        real_cs = _is_real_claude_swap(backend)
        if write_path is not None and real_cs:
            merged_sec = _read_merged_autoswitch_section(path) if path is not None else {}
            if "model" not in merged_sec or merged_sec.get("model") is None:
                _seed_default_model_policy(
                    write_path,
                    backend.write_json,
                    schema_version=getattr(backend, "schema_version", 1),
                )
        policy_stamp = _settings_stat_key(path) if path is not None else None

        with self._lock:
            engine = self._engine
            if engine is not None and policy_stamp == self._engine_policy_mtime:
                return engine
        if engine is not None:
            self._stop_engine()

        try:
            policy = backend.load_policy(backend.backup_dir)
            if (
                dataclasses.is_dataclass(policy)
                and getattr(policy, "model", None) is None
                and real_cs
            ):
                policy = dataclasses.replace(policy, model="all")
            switcher_for_engine = (
                _FableGuardSwitcher(backend.switcher, self) if real_cs else backend.switcher
            )
            engine = backend.engine_cls(
                switcher_for_engine,
                policy,
                self._on_engine_event,
                dry_run=False,
            )
        except Exception as exc:
            self._record_error("autoswitch engine failed to start", exc)
            return None

        allowed_strats = set(supported_autoswitch_strategies()) | set(_KNOWN_V12_STRATEGIES)
        pol_strat = str(getattr(policy, "strategy", "") or "").strip().lower()
        if pol_strat not in allowed_strats:
            pol_strat = "best"
        if pol_strat == "best" and path is not None:
            raw_strat = _read_merged_autoswitch_section(path).get("strategy")
            if isinstance(raw_strat, str):
                raw_norm = raw_strat.strip().lower()
                if raw_norm in allowed_strats:
                    pol_strat = raw_norm

        with self._lock:
            self._engine = engine
            self._engine_policy_mtime = policy_stamp
            # W4: cache the number the engine was just built with, so a
            # renderer can bucket accounts on the SAME threshold without
            # re-reading the policy file on every tick (SPEC 2.1).
            try:
                self._policy_threshold = float(policy.threshold)
            except (AttributeError, TypeError, ValueError):
                self._policy_threshold = None
            self._policy_models_cache = _parse_policy_models(policy)
            self._policy_strategy = pol_strat
            self._policy_cache_stamp = policy_stamp
        self._log.info(
            "accounts: autoswitch engine started (threshold %s, weekly %s, models %s, interval %ss)",
            getattr(policy, "threshold", "?"),
            getattr(policy, "weekly_threshold", None),
            getattr(policy, "model", None) or "5h/7d",
            getattr(policy, "interval_seconds", "?"),
        )
        return engine

    def _stop_engine(self) -> None:
        """Stop the engine if one is running. Idempotent, never raises."""
        disarm_compact = False
        with self._lock:
            engine = self._engine
            self._engine = None
            self._engine_policy_mtime = None
            self._handoff_armed = False
            self._guard_hold_started_at = 0.0
            self._bypass_guard_once = False
            self._active_stale_held_count = 0
            self._active_stale_hold_logged_key = None
            self._active_stale_blind_since = None
            self._active_stale_cap_logged_key = None
            self._scoped_fallback_excluded = ()
            prev_pub = getattr(self, "_armed_published", None)
            if isinstance(prev_pub, Mapping) and (
                prev_pub.get("armed") or prev_pub.get("pinned_warn_slots")
            ):
                disarm_compact = True
            # The alert is the RUNNING engine's verdict. Keeping it past the
            # engine that produced it is the same "stale state rendered as
            # live" bug this alert was added to end (2026-08-26). Anything
            # still true is re-derived: all-exhausted re-emits every blocked
            # tick, a quarantine is re-read from the state file. The external
            # switch verdict lives in its own slot and is untouched here: it is
            # a fact about the world, not a verdict of the engine being stopped.
            self._alert = None
        if disarm_compact:
            if not self._publish_compact_armed(
                {
                    "armed": False,
                    "from_slot": None,
                    "to_slot": None,
                    "cross_org": False,
                    "pinned_warn_slots": [],
                }
            ):
                with self._lock:
                    self._armed_published = None
        if engine is None:
            return
        try:
            engine.stop()
        except Exception as exc:  # pragma: no cover - defensive
            self._log.debug("accounts: engine stop failed: %r", exc)
        backend = self._backend
        if backend is not None:
            try:
                # Drop the engine's pinned poll-planning inputs so cadence goes
                # back to the settings file, as upstream expects when an engine
                # screen closes.
                backend.switcher.clear_poll_policy_inputs()
            except Exception as exc:  # pragma: no cover - upstream refactor
                self._log.debug("accounts: clearing poll inputs failed: %r", exc)
        self._log.info("accounts: autoswitch engine stopped")

    def _tick_delay(self, engine: Any, outcome: Any) -> float:
        """Seconds until the next evaluation, per claude-swap's own policy.

        Prefers the engine's ``_next_delay`` (cooldown/reset-aware, jittered,
        and it shortens to the usage store's next-poll time) and falls back to
        the plain configured interval. Clamped so a surprising value can
        neither hot-loop nor park us for a day.
        """
        delay: float | None = None
        if outcome is not None:
            next_delay = getattr(engine, "_next_delay", None)
            if callable(next_delay):
                try:
                    delay = float(next_delay(outcome))
                except Exception as exc:  # pragma: no cover - upstream refactor
                    self._log.debug("accounts: _next_delay unavailable: %r", exc)
                    delay = None
        if delay is None:
            try:
                delay = float(engine.settings.interval_seconds)
            except Exception:  # pragma: no cover - defensive
                delay = 60.0
        return min(max(delay, _TICK_DELAY_FLOOR_S), _TICK_DELAY_CEILING_S)

    # -- engine events ------------------------------------------------------

    def _on_engine_event(self, event: Any) -> None:
        """Engine-thread callback. Must never raise (upstream does not catch).

        Queues the event for the caller's thread; ``tick()`` runs on our worker
        so the queue is drained in the same call, but keeping the handoff
        explicit means a future hosted loop needs no change here.
        """
        try:
            with self._event_lock:
                self._events.append(event)
        except Exception:  # pragma: no cover - defensive
            pass

    def _drain_events(self) -> str | None:
        """Drain queued events; return the alias of the last real switch.

        Non-switch events (quarantine, all-exhausted, config warnings, errors)
        are logged rather than dropped: a silently inert autoswitch config is
        exactly the failure the user would never notice.
        """
        with self._event_lock:
            events, self._events = self._events, []
        if not events:
            return None

        alias: str | None = None
        lines: list[str] = []
        expect: str | None = None
        took_wheel = False
        # ``False`` = no verdict-bearing event in this batch (leave _alert as
        # is); ``None`` = the engine moved on (clear); a tuple = a new alert.
        alert: tuple[str, str] | None | bool = False
        for event in events:
            kind = str(getattr(event, "kind", "") or "event")
            try:
                line = str(event.human())
            except Exception:  # pragma: no cover - upstream refactor
                line = kind
            # Journal only what an operator would call an event: a plain
            # "no switch: below-threshold" arrives every idle tick and would
            # evict the one external line the block exists for within ~20 min
            # (review 2026-09-01). Still DEBUG-logged below.
            quiet = kind in _QUIET_EVENT_KINDS or (
                kind == "no-switch"
                and str(getattr(event, "reason", "") or "") not in _NO_TARGET_REASONS
            )
            if not quiet:
                lines.append(f"{_stamp()} {line}")
            if kind == "switch" and not bool(getattr(event, "dry_run", False)):
                alias = self._alias_for_ref(getattr(event, "to_ref", None)) or alias
                # Claim the landing slot so the refresh below does not read our
                # own engine's switch as somebody else's.
                expect = self._ref_number(getattr(event, "to_ref", None)) or _ANY_SLOT
                alert = None
                took_wheel = True
                self._last_no_target_key = None
                self._log.info("accounts: %s", line)
            elif kind == ALERT_ALL_EXHAUSTED:
                alert = (kind, line)
                # The engine re-emits this every blocked tick (~10 min, capped
                # 600s) for as long as the fleet is dry — potentially days.
                # WARN once per episode (keyed on the message, which carries
                # earliest-reset) and once per hour thereafter; every
                # occurrence still reaches the menu via _event_log below.
                now = time.monotonic()
                # Key on the reset DATE, never the raw line: the line embeds a
                # sub-second-jittering timestamp that also flips the whole
                # second (…T20:59:59.700962Z vs …T21:00:00.132963Z for one
                # episode), so a raw-line comparison never matches and this
                # WARNed every tick anyway — the exact noise it was added to
                # remove (observed live 2026-08-26 12:31/12:41/12:45/12:55).
                key = _episode_key(line)
                if key != self._last_exhausted_key or (
                    now - self._last_exhausted_warn_at > 3600.0
                ):
                    self._last_exhausted_key = key
                    self._last_exhausted_warn_at = now
                    self._log.warning("accounts: autoswitch %s: %s", kind, line)
                else:
                    self._log.debug("accounts: autoswitch %s: %s", kind, line)
            elif kind in (ALERT_ACCOUNT_QUARANTINED, ALERT_ERROR):
                alert = (kind, line)
                self._log.warning("accounts: autoswitch %s: %s", kind, line)
            elif kind == "config-warning":
                self._log.warning("accounts: autoswitch %s: %s", kind, line)
            elif kind == "no-switch" and (
                str(getattr(event, "reason", "") or "") in _NO_TARGET_REASONS
            ):
                # "I wanted to move and there was nowhere to go" is a standing
                # state, not a shrug: before 2026-09-01 it took the same branch
                # as every other no-switch and therefore CLEARED the alert the
                # operator needed, at DEBUG level (invisible in the default log).
                alert = (ALERT_NO_TARGET, line)
                key = _episode_key(line)
                if key != self._last_no_target_key:
                    self._last_no_target_key = key
                    self._log.warning("accounts: autoswitch %s: %s", kind, line)
                else:
                    self._log.debug("accounts: autoswitch %s: %s", kind, line)
            elif kind in ("no-switch", "account-unquarantined"):
                # The engine evaluated the fleet and found nothing to escalate:
                # whatever verdict was standing (all-exhausted, quarantine) is
                # over. A poll/sleep event carries no verdict and changes nothing.
                alert = None
                self._last_no_target_key = None
                self._log.debug("accounts: autoswitch %s: %s", kind, line)
            else:
                self._log.debug("accounts: autoswitch %s: %s", kind, line)

        with self._lock:
            self._event_log.extend(lines)
            if expect is not None:
                self._expect_active = expect
            if took_wheel:
                # Our own engine switched: "another actor is driving" is over.
                self._external_alert = None
            if alert is not False:
                self._alert = alert
        if alias is not None:
            # The active slot just changed under us. Clear any stale credit-limit
            # cache key in ~/.claude.json and refresh without waking another tick.
            backend = self._backend_or_none()
            if backend is not None and _is_real_claude_swap(backend):
                _clear_stale_credit_cache(backend.switcher)
            with self._lock:
                self._guard_hold_started_at = 0.0
                self._handoff_armed = False
                self._bypass_guard_once = False
                self._active_stale_held_count = 0
                self._active_stale_hold_logged_key = None
            self._note_switch_wall()
            self._refresh_after_switch()
        return alias

    @staticmethod
    def _ref_number(ref: Any) -> str | None:
        """Slot number of a ``{"number": .., "email": ..}`` event ref, as str."""
        if not isinstance(ref, Mapping):
            return None
        number = ref.get("number")
        if number is None or isinstance(number, bool):
            return None
        text = str(number).strip()
        return text or None

    def _alias_for_ref(self, ref: Any) -> str | None:
        """Alias for a ``{"number": .., "email": ..}`` event ref."""
        if not isinstance(ref, Mapping):
            return None
        slot = _safe_int(ref.get("number"), default=-1)
        with self._lock:
            alias = self._alias_by_slot.get(slot)
        if alias:
            return alias
        email = ref.get("email")
        if isinstance(email, str) and email:
            return _alias_from_email(email, slot)
        return str(slot) if slot >= 0 else None

    # -- lifecycle ----------------------------------------------------------

    def shutdown(self) -> None:
        """Stop the autoswitch engine. Call from the app's quit handler."""
        self._stop_engine()


def _safe_roll(
    roll: Callable[[Any, float], Any], window: Any, now: float
) -> Any:
    """Apply the weekly roll-forward, falling back to the raw window."""
    if window is None:
        return None
    try:
        rolled = roll(window, now)
    except Exception:  # pragma: no cover - upstream refactor
        return window
    return rolled if isinstance(rolled, Mapping) else window


def _usage_age(entry: Any, now: float) -> float | None:
    """Age in seconds of the measurement behind a row, or ``None``.

    Computed from the store's ``fetched_at`` at render time so it keeps
    counting up between snapshot passes; ``age_s`` (frozen at the snapshot's
    take) is the fallback when no fetch stamp is recorded.
    """
    if entry is None:
        return None
    fetched = getattr(entry, "fetched_at", None)
    if isinstance(fetched, (int, float)) and not isinstance(fetched, bool):
        return max(0.0, now - float(fetched))
    age = getattr(entry, "age_s", None)
    if isinstance(age, (int, float)) and not isinstance(age, bool):
        return max(0.0, float(age))
    return None


def create_account_source(
    *,
    settings: Any = None,
    switcher: Any | None = None,
    logger: logging.Logger | None = None,
) -> SwapAccountSource:
    """Build the app's :class:`~cc_usage_widget.contracts.AccountSource`.

    A named factory so ``__main__``/``app`` do not have to know the concrete
    class. Construction does no I/O: ``claude_swap`` is imported on first use,
    from the background thread.
    """
    return SwapAccountSource(settings=settings, switcher=switcher, logger=logger)


AccountMonitor = SwapAccountSource


def _pace_ahead(
    entry: Any,
    seven_day: Any,
    scoped_rolled: "list[tuple[str, Any]]",
    *,
    now: float | None = None,
    expired_windows: Iterable[str] = (),
    backend: Any | None = None,
) -> tuple[tuple[str, bool], ...]:
    """Pace verdicts for the weekly windows, via ``claude_swap.pace``.

    We do NOT compute burn rates ourselves — upstream already decides what
    "ahead of pace" means (it suppresses the verdict for the first 24h after a
    reset, and applies a 15-point threshold), and two implementations would
    drift apart and disagree with ``cswap watch``.

    Windows whose reset has already passed (``expired_windows`` or
    :func:`_window_reset_passed`) are skipped, matching claude-swap 1.3+ (#625).

    Returns only the windows with a real verdict; anything not computable is
    omitted rather than defaulted, so the UI renders no note instead of a
    misleading "on pace". Never raises: pace is decoration, and an upstream
    change here must not cost us the account rows.
    """
    fetched_at = getattr(entry, "fetched_at", None)
    if not isinstance(fetched_at, (int, float)):
        return ()
    try:
        from claude_swap import pace as _pace  # noqa: PLC0415 - lazy, worker thread
    except Exception:
        return ()

    expired_set = {str(w) for w in expired_windows}
    expired_lower = {w.strip().lower() for w in expired_set}
    moment = time.time() if now is None else float(now)

    out: list[tuple[str, bool]] = []
    for key, window in (("seven_day", seven_day), *scoped_rolled):
        if not isinstance(window, Mapping):
            continue
        if (
            key in expired_set
            or key.strip().lower() in expired_lower
            or _window_reset_passed(window, moment, backend)
        ):
            continue
        try:
            result = _pace.compute_pace(window, fetched_at=float(fetched_at))
        except Exception:
            result = None
        if result is not None:
            out.append((key, bool(getattr(result, "ahead", False))))
    return tuple(out)
