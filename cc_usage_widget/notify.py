"""Transition notifications — macOS Notification Center and optional Telegram.

Roadmap item 7. The widget already knows, twice a minute, everything that has
just changed about every account; until now it kept that to itself and the
operator learned about a wall by looking. This module turns a *change between
two snapshots* into at most one notification, ever.

Three separate jobs, deliberately not entangled
-----------------------------------------------

1. **Detection is pure.** :func:`detect` (and :meth:`Notifier.observe`, which
   is a thin alias of it) takes two :class:`UiSnapshot`-shaped objects and
   returns :class:`Event` objects. It reads no file, holds no state, sends
   nothing, and consults no clock. Every transition rule in this module can
   therefore be asserted with two hand-built snapshots and no fixtures at all.
2. **Once-per-transition is a ledger.** :class:`Notifier.notify` is the impure
   half: it filters the detected events through a small JSON ledger under
   ``WIDGET_HOME`` so a condition that stays true for six hours produces one
   notification rather than 360, and so a restart does not replay everything
   the operator already saw. A key is released from the ledger when its
   condition stops being true — which is what lets a second wall, days later,
   notify again — and a per-key throttle covers a condition that flaps.
3. **Sending is somebody else's thread.** Both senders are injected, and the
   default dispatcher hands the batch to a short-lived daemon thread. A
   Telegram request that hangs for its full timeout must never delay the
   worker's tick (SPEC 2.3 is about the AppKit thread; this is the same
   argument one thread down).

What is deliberately NOT here
-----------------------------

* No polling, no timer, no thread of its own beyond the per-batch dispatcher.
  The worker already has a cadence; this module is called from it.
* No numbers of its own. Every percentage, reset string and note in a message
  is passed through verbatim from the snapshot (SPEC 4.3). A window whose
  reported reset instant has already passed (``expired_windows``) is skipped
  outright rather than notified about, because its percentage describes a
  window that has ENDED.
* No secret anywhere but one file. The Telegram bot token lives only in
  ``WIDGET_HOME/notify.json`` (0600, refused if group- or world-readable), is
  read into one URL, and is never logged, never rendered, and never accepted
  from ``argv`` — ``setup`` takes the NAME of an environment variable, so the
  token cannot land in a shell history or a process listing.

CLI::

    python -m cc_usage_widget.notify setup --telegram-token-from-env TELEGRAM_BOT_TOKEN --chat-id 12345
    python -m cc_usage_widget.notify test
    python -m cc_usage_widget.notify status
"""

from __future__ import annotations

import datetime as dt
import hashlib
import importlib
import json
import math
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Final, Mapping, Sequence

from .contracts import (
    ALERT_ACCOUNT_CHOICE,
    ALERT_ALL_EXHAUSTED,
    ALERT_UNMANAGED_LOGIN,
    APP_BRAND,
    ATTENTION_PCT,
    ATTENTION_REARM_SECONDS,
    NOTIFY_EXPIRING_SECONDS,
    SETTINGS_DEFAULTS,
    VENDOR_CLAUDE,
    VENDOR_CODEX,
    WIDGET_HOME,
    format_pct,
    format_tokens,
    format_usd,
    vendor_label,
)

__all__ = [
    "Event",
    "Notifier",
    "TelegramCredentials",
    "TelegramSender",
    "MacSender",
    "NOTIFY_STATE_PATH",
    "NOTIFY_CREDENTIALS_PATH",
    "detect",
    "load_telegram_credentials",
    "build_notifier",
    "main",
]


# ---------------------------------------------------------------------------
# Paths and constants
# ---------------------------------------------------------------------------

NOTIFY_STATE_PATH: Final[Path] = WIDGET_HOME / "notify_state.json"
"""The once-per-transition ledger. Not a source of truth: deleting it costs at
most one duplicate notification per still-standing condition."""

NOTIFY_CREDENTIALS_PATH: Final[Path] = WIDGET_HOME / "notify.json"
"""Telegram bot token + chat id, 0600. Written only by ``notify setup``."""

RECOVERY_PCT: Final[float] = 50.0
"""A window is "back" once it drops below this after having been at or over the
alert threshold. Half the window is a wide enough gap that a percentage
jittering around the threshold cannot produce a wall/back/wall sequence."""

THROTTLE_SECONDS: Final[float] = 60.0
"""Minimum gap between two notifications carrying the same key, even when the
condition genuinely went false and true again in between."""

TELEGRAM_TIMEOUT_SECONDS: Final[float] = 10.0
TELEGRAM_API_ROOT: Final[str] = "https://api.telegram.org"

SEVERITY_INFO: Final[str] = "info"
SEVERITY_WARN: Final[str] = "warn"
SEVERITY_CRIT: Final[str] = "crit"

_LEDGER_VERSION: Final[int] = 1
_CREDENTIALS_VERSION: Final[int] = 1
_FILE_MODE: Final[int] = 0o600

_REDACTED: Final[str] = "<redacted>"

# Window keys as `AccountRow.expired_windows` spells them, paired with the word
# a human reads. Scoped windows carry their own reported name and use it for
# both, so a second scoped window appearing tomorrow needs no change here.
_FIVE_HOUR_KEY: Final[str] = "five_hour"
_SEVEN_DAY_KEY: Final[str] = "seven_day"
_WINDOW_LABELS: Final[Mapping[str, str]] = {
    _FIVE_HOUR_KEY: "5h",
    _SEVEN_DAY_KEY: "weekly",
}

SCOPE_SENTINEL: Final[str] = "sentinel"
SCOPE_AUDIT: Final[str] = "audit"
SCOPE_COST: Final[str] = "cost"
SCOPE_FLEET: Final[str] = "fleet"
SCOPE_UPDATE: Final[str] = "update"
SCOPE_CAPACITY: Final[str] = "capacity"
"""Scopes for the conditions that are facts about the SNAPSHOT rather than
about one account row. Every other scope is a row key. ``cost`` is observed
only by a snapshot carrying a COMPLETE cost breakdown: a tick still indexing
(or with cost tracking off) cannot say a model stopped being unpriced.
``capacity`` is observed only by a capacity pass that succeeded (``ok``): a
pass that could not read the process table says nothing about whether memory
is still critical, and releasing on it would announce everything again on the
next good pass."""

_CAPACITY_SOFT_STATES: Final[tuple[str, ...]] = ("few_left", "swapping", "wall", "heat", "cpu")
"""The states that notify only with ``capacity_notify_soft_states`` on
(SPEC-CAPACITY 4.11). The evidence Mac sat in "warning" pressure with two to
three times its core count in load for a whole day (trap 2.10): a default
notification for any of these would be raised all day. ``wall`` (15.7) is the
compressor's store from 80% of its limit; at 90% the state is critical and
notifies through ``capacity:critical`` with the wall's own sentence."""

FABLE_BURN_WARN_MINUTES: Final[float] = 12.0
"""Warn once when estimated minutes until active Fable reaches 100% drops below
this threshold while Auto-switch is OFF."""

FABLE_BURN_RECOVER_MINUTES: Final[float] = 15.0
"""Hysteresis ceiling so ETA jitter around 12 min does not re-trigger the alert."""

IMMINENT_UNLOCK_PCT: Final[float] = 95.0
"""Utilization floor (>= 95%) for an imminent-unlock notification."""

IMMINENT_UNLOCK_SECONDS: Final[float] = 15.0 * 60.0
"""Lead time (<= 15 min) before reset when an imminent-unlock alert fires once."""

RESET_CREDIT_ALERT_PCT: Final[float] = 90.0
"""Weekly Codex utilization floor (>= 90%) for the reset-credit-ready alert."""

_RESET_BUCKET_SECONDS: Final[int] = 1800
"""Nearest 30-minute bucket for reset-window dedup keys, absorbing minor API
``reset_after_seconds`` drift across boundaries while staying distinct across
5h/7d cycles."""

SPEND_CAP_PCT: Final[float] = 100.0
"""An extra-usage spend limit at or past this is ``crit``: the next request is
billed past the limit the operator set, or refused."""

LEDGER_MAX_AGE_SECONDS: Final[float] = 7 * 24 * 3600.0
"""Backstop on a held key whose scope has not been observed since — a Codex
account removed from the registry, a claude-swap slot deleted. Without it the
ledger would keep one entry per account that ever existed."""

APP_TITLE: Final[str] = APP_BRAND


def _log_noop(_message: str) -> None:
    """Default logger: silence. The worker injects the real one."""


# ---------------------------------------------------------------------------
# Events
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Event:
    """One thing that just became true, ready to be sent.

    ``key`` is the identity the ledger deduplicates on and is stable across
    restarts: it is built from vendor + slot + alias + window + kind, never
    from a wording, so rephrasing a message can never resurrect a notification
    the operator has already seen (the mirror of the ``attention_kind``
    lesson in ``contracts.AccountRow``).

    "Never from a wording" is load-bearing rather than decorative, and the two
    standing conditions are where it is easiest to lose: an ``attention_note``
    reads ``relogin in 1d 4h`` and a claude-swap sentinel note counts down the
    same way, so a key built from either text is a **new key every tick** and
    the ledger — which is doing its job perfectly — suppresses nothing. Their
    keys are therefore ``attention:<row>:<attention_kind>`` and
    ``sentinel:<slot>:<sentinel kind>``; the words ride in :attr:`subtitle`,
    which is the field that is actually rendered.
    """

    key: str
    kind: str
    """``threshold`` | ``capped`` | ``back`` | ``attention`` | ``audit`` |
    ``sentinel`` | ``expiring`` | ``spend`` | ``unpriced`` | ``reset-usable`` |
    ``capacity``. Machine-stable; the wording is not."""
    severity: str
    title: str
    subtitle: str = ""
    message: str = ""
    scope: str = ""
    """What this key is a fact ABOUT: a row key, ``sentinel`` or ``audit``.

    The ledger releases a key when its condition goes false — but "the source
    errored and published no rows this tick" is not the same fact as "the
    account is fine now". Scope is how the two are told apart: a key whose
    scope was not observed at all is held, not released, so one failed Codex
    poll cannot re-announce a wall the operator has already seen."""

    @property
    def text(self) -> str:
        """One line, for a transport with no subtitle field (Telegram)."""
        return " · ".join(part for part in (self.title, self.subtitle, self.message) if part)


# ---------------------------------------------------------------------------
# Pure transition detection
# ---------------------------------------------------------------------------


def _row_key(row: Any) -> str:
    """Identity of an account row across snapshots: vendor + slot + alias.

    Slot alone is not enough — Codex's live rows use negative slots assigned by
    registry order, and a Claude slot is only unique within claude-swap. Alias
    alone is not enough either: it can be empty.
    """
    return f"{getattr(row, 'vendor', '?')}:{getattr(row, 'slot', '?')}:{getattr(row, 'alias', '')}"


def _display_name(row: Any) -> str:
    """What a human calls this row: alias, else the email's local part, else the slot."""
    alias = getattr(row, "alias", "") or ""
    if alias:
        return alias
    email = getattr(row, "email", "") or ""
    local = email.split("@", 1)[0]
    return local or f"slot {getattr(row, 'slot', '?')}"


def _windows(row: Any) -> tuple[tuple[str, str, float | None, str | None], ...]:
    """``(window_key, label, pct, resets_at)`` for every window this row reports.

    Windows listed in ``expired_windows`` are dropped: their percentage
    describes a window that has already ended, and notifying "87% weekly" about
    a week that is over would be exactly the invented-currency failure SPEC 4.3
    forbids.
    """
    expired = set(getattr(row, "expired_windows", ()) or ())
    out: list[tuple[str, str, float | None, str | None]] = []
    if _FIVE_HOUR_KEY not in expired:
        out.append(
            (
                _FIVE_HOUR_KEY,
                _WINDOW_LABELS[_FIVE_HOUR_KEY],
                getattr(row, "five_hour_pct", None),
                getattr(row, "five_hour_resets_at", None),
            )
        )
    if _SEVEN_DAY_KEY not in expired:
        out.append(
            (
                _SEVEN_DAY_KEY,
                _WINDOW_LABELS[_SEVEN_DAY_KEY],
                getattr(row, "seven_day_pct", None),
                getattr(row, "seven_day_resets_at", None),
            )
        )
    scoped_resets = dict(getattr(row, "scoped_resets_at", ()) or ())
    for name, pct in getattr(row, "scoped_windows", ()) or ():
        if name in expired:
            continue
        out.append((name, name, pct, scoped_resets.get(name)))
    return tuple(out)


def _rows(snapshot: Any) -> dict[str, Any]:
    """Every account row a snapshot carries, keyed by :func:`_row_key`.

    ``accounts`` and ``quota_rows`` are separate fields on purpose (a
    pseudo-account must never reach a switch path), but for notification
    purposes they are the same thing: a window with a percentage and a reset.
    """
    out: dict[str, Any] = {}
    if snapshot is None:
        return out
    for row in tuple(getattr(snapshot, "accounts", ()) or ()) + tuple(
        getattr(snapshot, "quota_rows", ()) or ()
    ):
        out[_row_key(row)] = row
    return out


def _pct_of(row: Any, window_key: str) -> float | None:
    for key, _label, pct, _resets in _windows(row):
        if key == window_key:
            return pct
    return None


def _reset_suffix(resets_at: str | None) -> str:
    """``"resets 09:00"`` from a verbatim reset string, or ``""``.

    The string is passed through exactly as the source gave it (SPEC 4.3); this
    function only decides whether to mention it at all.
    """
    text = (resets_at or "").strip()
    return f"resets {text}" if text else ""


def _threshold_of(settings: Mapping[str, Any] | None) -> float:
    raw = (settings or {}).get(
        "notification_threshold_pct", SETTINGS_DEFAULTS["notification_threshold_pct"]
    )
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return float(SETTINGS_DEFAULTS["notification_threshold_pct"])
    return min(max(value, RECOVERY_PCT), ATTENTION_PCT)


def _unpriced_floor_of(settings: Mapping[str, Any] | None) -> int:
    """``unpriced_alert_min_tokens`` as a non-negative int; 0 means off."""
    default = int(SETTINGS_DEFAULTS["unpriced_alert_min_tokens"])
    raw = (settings or {}).get("unpriced_alert_min_tokens", default)
    if isinstance(raw, bool):
        return default
    try:
        return max(int(raw), 0)
    except (TypeError, ValueError):
        return default


def _pct_events(
    previous: Any, current: Any, *, threshold: float
) -> list[Event]:
    """Threshold crossings, walls, and recoveries — the percentage rules.

    Every one of them is an EDGE: it needs both a previous and a current
    reading. A row seen for the first time (a fresh start, a newly enabled
    account) therefore produces nothing, which is deliberate — replaying the
    current state of four already-capped accounts at every launch is how a
    notification feature gets muted forever.
    """
    events: list[Event] = []
    old_rows = _rows(previous)
    for key, row in _rows(current).items():
        old = old_rows.get(key)
        name = _display_name(row)
        vendor = vendor_label(getattr(row, "vendor", "claude"))
        for window_key, label, pct, resets_at in _windows(row):
            if pct is None:
                continue
            # ONE guard, deliberately: "there is no previous reading for this
            # window" is a single fact, whether the row is new, the window is
            # new, or this is the first snapshot ever. Every percentage rule
            # below is an edge and cannot be evaluated without it.
            was = _pct_of(old, window_key) if old is not None else None
            if was is None:
                continue
            title = f"{vendor} {name}"
            if was < ATTENTION_PCT <= pct:
                events.append(
                    Event(
                        key=f"capped:{key}:{window_key}",
                        kind="capped",
                        severity=SEVERITY_CRIT,
                        scope=key,
                        title=title,
                        subtitle=f"{label} {format_pct(pct)}",
                        message=_reset_suffix(resets_at) or "window exhausted",
                    )
                )
            elif was < threshold <= pct:
                events.append(
                    Event(
                        key=f"threshold:{key}:{window_key}",
                        kind="threshold",
                        severity=SEVERITY_WARN,
                        scope=key,
                        title=title,
                        subtitle=f"{label} {format_pct(pct)}",
                        message=f"crossed {threshold:g}%",
                    )
                )
            elif was >= threshold and pct < RECOVERY_PCT:
                events.append(
                    Event(
                        key=f"back:{key}:{window_key}",
                        kind="back",
                        severity=SEVERITY_INFO,
                        scope=key,
                        title=title,
                        subtitle=f"{label} {format_pct(pct)}",
                        message=f"back: {name} {format_pct(pct)} {label}",
                    )
                )
    return events


def _account_choice_episode(choice: Any) -> int | None:
    """``episode`` of a structured account-choice verdict (an int), else ``None``."""
    episode = getattr(choice, "episode", None)
    if isinstance(episode, int) and not isinstance(episode, bool) and episode > 0:
        return episode
    return None


def _standing_conditions(
    snapshot: Any,
    *,
    now: float | None = None,
    threshold: float | None = None,
    unpriced_min_tokens: int | None = None,
    reset_imminent_alert_enabled: bool | None = None,
) -> dict[str, Event]:
    """Conditions that are simply TRUE of one snapshot, keyed by ledger key.

    Unlike the percentage rules these need no history: a warn-level
    ``attention_note`` is a fact about the row in front of us. The ledger, not
    the previous snapshot, is what makes them fire once — which is also what
    makes them survive a restart without re-announcing a standing fault.

    The keyword arguments switch on the rules that need an input the snapshot
    does not carry: *now* the pre-expiry rule, *threshold* the spend rule,
    *unpriced_min_tokens* (> 0) the unpriced-model rule. Left ``None`` each rule
    is simply absent, so this stays pure and clock-free for a caller that does
    not ask.
    """
    out: dict[str, Event] = {}
    if snapshot is None:
        return out
    imminent_on = _reset_imminent_enabled(snapshot, reset_imminent_alert_enabled)
    if now is not None:
        out.update(_expiring_conditions(snapshot, now=now))
        out.update(_claude_login_expiring_conditions(snapshot, now=now))
        out.update(_expiring_quota_conditions(snapshot, now=now))
        if imminent_on:
            out.update(_imminent_unlock_conditions(snapshot, now=now))
    if threshold is not None:
        out.update(_spend_conditions(snapshot, threshold=threshold))
        out.update(_pinned_threshold_conditions(snapshot, threshold=threshold))
    if unpriced_min_tokens:
        out.update(_unpriced_conditions(snapshot, min_tokens=unpriced_min_tokens))
    out.update(_claude_plan_expired_conditions(snapshot))
    out.update(_reset_usable_conditions(snapshot))
    if imminent_on:
        out.update(_codex_reset_credit_conditions(snapshot, now=now))
    out.update(_latched_session_conditions(snapshot))
    out.update(_session_notice_conditions(snapshot))
    out.update(_fable_burn_conditions(snapshot))
    out.update(_update_available_conditions(snapshot))
    out.update(_capacity_conditions(snapshot))

    alert = getattr(snapshot, "alert", None)
    if isinstance(alert, (tuple, list)) and len(alert) >= 2:
        alert_kind = str(alert[0] or "").strip()
        alert_text = str(alert[1] or "").strip()
        if alert_kind == ALERT_ALL_EXHAUSTED:
            out["alert:all_exhausted"] = Event(
                key="alert:all_exhausted",
                kind="alert",
                severity=SEVERITY_CRIT,
                scope=SCOPE_SENTINEL,
                title=f"{APP_TITLE} · all accounts exhausted",
                subtitle=alert_text,
                message="Every enabled Claude account is at its quota wall",
            )
        elif alert_kind == ALERT_ACCOUNT_CHOICE and alert_text:
            # One notification per switch episode, keyed on the structured verdict
            # (`snapshot.account_choice.episode`, the switch's wall ms): a change of
            # wording can neither re-fire nor merge episodes. A snapshot without
            # the structured verdict (an older adapter) falls back to a digest of
            # the sanitised sentence.
            episode = _account_choice_episode(getattr(snapshot, "account_choice", None))
            if episode is not None:
                key = f"alert:account_choice:e{episode}"
            else:
                digest = hashlib.sha256(alert_text.encode("utf-8")).hexdigest()[:12]
                key = f"alert:account_choice:{digest}"
            out[key] = Event(
                key=key,
                kind="alert",
                severity=SEVERITY_WARN,
                scope=SCOPE_SENTINEL,
                title=f"{APP_TITLE} · sessions will ask for an account",
                subtitle=alert_text,
                message="Each follower asks once on its next message",
            )
        elif alert_kind == ALERT_UNMANAGED_LOGIN:
            out["alert:unmanaged_login"] = Event(
                key="alert:unmanaged_login",
                kind="alert",
                severity=SEVERITY_WARN,
                scope=SCOPE_SENTINEL,
                title=f"{APP_TITLE} · login not in pool",
                subtitle=alert_text,
                message="Auto-switch is paused; add this login to the pool",
            )

    for key, row in _rows(snapshot).items():
        note = (getattr(row, "attention_note", "") or "").strip()
        kind = (getattr(row, "attention_kind", "") or "").strip()
        if not note or kind not in (SEVERITY_WARN, SEVERITY_CRIT):
            continue
        vendor = vendor_label(getattr(row, "vendor", "claude"))
        # Keyed on the row and the VERDICT's kind, never on the note's words.
        # `attention_note` carries a live countdown ("relogin in 1d 4h"), so a
        # key built from it is a different key on every tick and the operator
        # is re-notified about one standing fault every 60 seconds. The wording
        # still travels - in `subtitle`, which is what gets rendered.
        ledger_key = f"attention:{key}:{kind}"
        out[ledger_key] = Event(
            key=ledger_key,
            kind="attention",
            severity=kind,
            scope=key,
            title=f"{vendor} {_display_name(row)}",
            subtitle=note,
            message="needs attention",
        )

    notes = getattr(snapshot, "account_notes", None) or {}
    kinds = getattr(snapshot, "account_note_kinds", None) or {}
    if isinstance(notes, Mapping):
        for slot, note in notes.items():
            text = str(note or "").strip()
            if not text:
                continue
            sentinel = str(kinds.get(slot, "") or "").strip() if isinstance(kinds, Mapping) else ""
            # Same rule as the attention keys above: the slot plus the sentinel
            # KIND. A claude-swap sentinel note is rephrased as its countdown
            # ticks down, and falling back to the text (as this once did) turns
            # one standing fault into a new notification per tick. A slot whose
            # source reported no kind collapses to one key for that slot, which
            # is the conservative half of the trade: one announcement, not one
            # per wording.
            key = f"sentinel:{slot}:{sentinel}"
            out[key] = Event(
                key=key,
                kind="sentinel",
                severity=SEVERITY_WARN,
                scope=SCOPE_SENTINEL,
                title=f"{APP_TITLE} · slot {slot}",
                subtitle=text,
                message="",
            )

    # B1 adds ``UiSnapshot.audit_note``; read it defensively so this module
    # works on a build that does not have it yet.
    audit = (getattr(snapshot, "audit_note", None) or "").strip()
    if audit:
        key = f"audit:{audit}"
        out[key] = Event(
            key=key,
            kind="audit",
            severity=SEVERITY_WARN,
            scope=SCOPE_AUDIT,
            title=f"{APP_TITLE} · self-audit",
            subtitle=audit,
            message="",
        )
    return out


def _format_expiry(epoch: float) -> str:
    """``"Sep 20 11:13"`` (local time), or ``""`` for an absurd epoch."""
    try:
        when = dt.datetime.fromtimestamp(float(epoch))
    except (OSError, OverflowError, TypeError, ValueError):
        return ""
    return f"{when:%b} {when.day} {when:%H:%M}"


def _parse_iso_epoch(value: str | None) -> float | None:
    """Parse an unambiguous ISO-8601 timestamp (containing ``T``) to epoch seconds."""
    raw = (value or "").strip()
    if not raw or "T" not in raw:
        return None
    if raw.endswith(("Z", "z")):
        raw = raw[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.timestamp()


def _expiring_quota_conditions(snapshot: Any, *, now: float) -> dict[str, Event]:
    """``expiring-quota:<row>`` — weekly quota resetting within 12h with >=35% unused."""
    out: dict[str, Event] = {}
    snap_settings = getattr(snapshot, "settings", None)
    if not isinstance(snap_settings, Mapping):
        return out
    if not bool(snap_settings.get("expiring_quota_alert_enabled", True)):
        return out
    for key, row in _rows(snapshot).items():
        if bool(getattr(row, "disabled", False)):
            continue
        if (getattr(row, "attention_note", "") or "").strip():
            continue
        expired = set(getattr(row, "expired_windows", ()) or ())
        if _SEVEN_DAY_KEY in expired:
            continue
        pct = getattr(row, "seven_day_pct", None)
        resets_raw = getattr(row, "seven_day_resets_at", None)
        if pct is None or not resets_raw:
            continue
        try:
            pct_val = float(pct)
        except (TypeError, ValueError):
            continue
        if pct_val > 65.0:
            continue
        reset_epoch = _parse_iso_epoch(str(resets_raw))
        if reset_epoch is None:
            continue
        left = reset_epoch - float(now)
        if not 0.0 < left <= 12.0 * 3600.0:
            continue
        unused_pct = max(0.0, 100.0 - pct_val)
        hrs_left = max(1, int(round(left / 3600.0)))
        vendor = vendor_label(getattr(row, "vendor", "claude"))
        ledger_key = f"expiring-quota:{key}"
        out[ledger_key] = Event(
            key=ledger_key,
            kind="expiring-quota",
            severity=SEVERITY_INFO,
            scope=key,
            title=f"{vendor} {_display_name(row)}",
            subtitle=f"weekly {format_pct(pct_val)} · resets in ~{hrs_left}h",
            message=f"Use-it-or-lose-it: {unused_pct:.0f}% weekly quota unused",
        )
    return out


def _expiring_conditions(snapshot: Any, *, now: float) -> dict[str, Event]:
    """``expiring:<row>`` — a Codex login inside :data:`NOTIFY_EXPIRING_SECONDS`.

    Lifecycle of the ledger key (CX-6):

    * **set by** the first tick on which ``0 < credential_expires_at - now <
      NOTIFY_EXPIRING_SECONDS`` while the row carries an ``info`` attention (the
      dim ``relogin in …`` countdown) and no ``warn``/``crit`` one;
    * **cleared by** the condition going false: ``credential_expires_at`` moves
      later (a refresh or a relogin wrote a new token), the token actually
      expires (the row then carries the ``warn`` ``relogin`` verdict, whose own
      ``attention:`` key takes over), or any ``warn``/``crit`` note appears;
    * **persisted** in ``notify_state.json`` like every other key, so a restart
      inside the window does not announce it twice; **aged** by the ledger's
      unobserved-scope backstop only;
    * **producer off** (no ``credential_expires_at`` on the row — the field is
      read with ``getattr`` because it lands from lane codex-credentials):
      nothing fires.

    Why the ``info`` gate rather than "no note at all": the live source
    rotates a token itself inside ``REFRESH_PROACTIVE_SECONDS`` (24 h, the same
    width as this window) and suppresses its countdown whenever it expects to
    manage that (a healthy refresh, or the desktop app's own login). A row
    with no countdown is therefore one the source is about to renew, and
    announcing it would notify once per account per token lifetime about a
    login nobody has to touch. Kind-based, never wording-based.
    """
    out: dict[str, Event] = {}
    for key, row in _rows(snapshot).items():
        if getattr(row, "vendor", "") != VENDOR_CODEX:
            continue
        expires = getattr(row, "credential_expires_at", None)
        if expires is None:
            continue
        try:
            left = float(expires) - float(now)
        except (TypeError, ValueError):
            continue
        if not 0.0 < left < NOTIFY_EXPIRING_SECONDS:
            continue
        kind = (getattr(row, "attention_kind", "") or "").strip()
        if kind != SEVERITY_INFO:
            continue
        ledger_key = f"expiring:{key}"
        when = _format_expiry(float(expires))
        out[ledger_key] = Event(
            key=ledger_key,
            kind="expiring",
            severity=SEVERITY_WARN,
            scope=key,
            title=f"{vendor_label(VENDOR_CODEX)} {_display_name(row)}",
            subtitle=f"login expires {when}" if when else "login expires within a day",
            message="Log in again from the menu",
        )
    return out


_CLAUDE_EXPIRY_BUCKET_SECONDS: Final[int] = 3600
"""1-hour bucket for Claude pre-expiry dedup keys (absorbs minor clock jitter
while staying distinct across subsequent re-login cycles)."""


def _safe_alias(row: Any) -> str:
    """Privacy-safe row label: never returns a raw email address."""
    name = _display_name(row).strip()
    if "@" in name:
        name = name.split("@", 1)[0].strip()
    return name or f"slot {getattr(row, 'slot', '?')}"


def _expiry_bucket(epoch: float) -> str:
    """Stable dedup bucket for a login expiry epoch, rounded to the nearest hour."""
    return str(int(round(float(epoch) / _CLAUDE_EXPIRY_BUCKET_SECONDS)) * _CLAUDE_EXPIRY_BUCKET_SECONDS)


def _format_hours_left(seconds: float) -> str:
    """Human countdown for a <= 24h login-expiry alert (``12h``, ``45m``)."""
    if seconds >= 3600.0:
        return f"{max(1, int(round(seconds / 3600.0)))}h"
    return f"{max(1, int(round(seconds / 60.0)))}m"


def _claude_login_expiring_conditions(snapshot: Any, *, now: float) -> dict[str, Event]:
    """``claude-login-expiring:<slot>:<expiry_bucket>`` — Claude login expiring
    within :data:`NOTIFY_EXPIRING_SECONDS` (24 hours; upstream claude-swap #392).

    Reads ``AccountRow.login_expires_at`` via ``getattr`` so builds without the
    field emit nothing. Keyed on ``(slot, expiry_bucket)`` — never on the
    countdown text — so a shrinking remaining time notifies once per login
    expiry cycle and releases automatically once refreshed past 24h or expired.
    """
    out: dict[str, Event] = {}
    kinds = getattr(snapshot, "account_note_kinds", None)
    kinds_map = kinds if isinstance(kinds, Mapping) else {}
    for key, row in _rows(snapshot).items():
        if getattr(row, "vendor", "") != VENDOR_CLAUDE:
            continue
        raw_exp = getattr(row, "login_expires_at", None)
        if raw_exp is None or isinstance(raw_exp, bool):
            continue
        expires_val: float | None = None
        if isinstance(raw_exp, (int, float)):
            val = float(raw_exp)
            if math.isfinite(val):
                expires_val = val
        elif isinstance(raw_exp, str):
            expires_val = _parse_iso_epoch(raw_exp)
        if expires_val is None:
            continue
        left = expires_val - float(now)
        if not 0.0 < left <= NOTIFY_EXPIRING_SECONDS:
            continue
        slot = getattr(row, "slot", "?")
        # Skip if a dead-login sentinel is already active for this slot.
        slot_sentinel = str(kinds_map.get(slot, kinds_map.get(str(slot), "")) or "").strip().lower()
        if slot_sentinel in ("re-login needed", "relogin"):
            continue
        alias = _safe_alias(row)
        countdown = _format_hours_left(left)
        bucket = _expiry_bucket(expires_val)
        ledger_key = f"claude-login-expiring:{slot}:{bucket}"
        out[ledger_key] = Event(
            key=ledger_key,
            kind="expiring",
            severity=SEVERITY_WARN,
            scope=key,
            title=f"{vendor_label(VENDOR_CLAUDE)} #{slot} ({alias})",
            subtitle=f"login expires in {countdown}",
            message="Run `bswap add` to refresh before lockout",
        )
    return out


def _claude_plan_expired_conditions(snapshot: Any) -> dict[str, Event]:
    """``claude-plan-expired:<slot>`` — Claude seat with a lapsed subscription
    (``AccountRow.plan_expired``; upstream claude-swap #499).

    Deduped once per slot while lapsed; released when ``plan_expired`` returns
    to False (subscription renewed). Never includes raw email addresses.
    """
    out: dict[str, Event] = {}
    for key, row in _rows(snapshot).items():
        if getattr(row, "vendor", "") != VENDOR_CLAUDE:
            continue
        if not bool(getattr(row, "plan_expired", False)):
            continue
        slot = getattr(row, "slot", "?")
        alias = _safe_alias(row)
        ledger_key = f"claude-plan-expired:{slot}"
        out[ledger_key] = Event(
            key=ledger_key,
            kind="plan-expired",
            severity=SEVERITY_WARN,
            scope=key,
            title=f"{vendor_label(VENDOR_CLAUDE)} #{slot} ({alias})",
            subtitle="subscription lapsed",
            message="Plan expired — renew subscription or remove slot from rotation",
        )
    return out


def _money(amount: float, currency: str) -> str:
    """``480.00`` + ``USD`` -> ``"$480.00"``; any other code rides verbatim
    (``"480.00 EUR"``). The figure itself is the source's, never recomputed."""
    if currency.upper() == "USD":
        return f"${amount:,.2f}"
    return f"{amount:,.2f} {currency}".rstrip()


def _spend_conditions(snapshot: Any, *, threshold: float) -> dict[str, Event]:
    """``spend:<row>:threshold`` / ``spend:<row>:capped`` — extra-usage spend.

    Reads ``AccountRow.spend_*`` (lane swap-forensics; ``getattr`` because the
    fields land from that branch). A row with no ``spend_limit`` or no
    ``spend_pct`` is a row with no spend limit, and says nothing. At or past
    :data:`SPEND_CAP_PCT` only the ``capped`` key stands, so a jump straight to
    100 % is one ``crit`` rather than a warn and a crit in the same batch;
    :func:`retained_keys` holds the threshold key too while capped. Released
    when the percentage drops back under (a new billing period), which re-arms
    both.
    """
    out: dict[str, Event] = {}
    for key, row in _rows(snapshot).items():
        limit = getattr(row, "spend_limit", None)
        pct = getattr(row, "spend_pct", None)
        used = getattr(row, "spend_used", None)
        if limit is None or pct is None:
            continue
        try:
            pct_value = float(pct)
        except (TypeError, ValueError):
            continue
        if pct_value >= SPEND_CAP_PCT:
            level, severity, message = "capped", SEVERITY_CRIT, "extra-usage limit reached"
        elif pct_value >= threshold:
            level, severity, message = "threshold", SEVERITY_WARN, f"crossed {threshold:g}% of the extra-usage limit"
        else:
            continue
        currency = str(getattr(row, "spend_currency", "") or "")
        try:
            figures = (
                f"{_money(float(used), currency)} / {_money(float(limit), currency)}"
                if used is not None
                else f"limit {_money(float(limit), currency)}"
            )
        except (TypeError, ValueError):
            continue
        ledger_key = f"spend:{key}:{level}"
        out[ledger_key] = Event(
            key=ledger_key,
            kind="spend",
            severity=severity,
            scope=key,
            title=f"{vendor_label(getattr(row, 'vendor', 'claude'))} {_display_name(row)}",
            subtitle=f"extra usage {figures} ({format_pct(pct_value)})",
            message=message,
        )
    return out


def _unpriced_buckets(snapshot: Any) -> list[tuple[str, tuple[str, ...], int]]:
    """``(vendor, raw model names, today's tokens)`` per unpriced bucket.

    Empty unless the snapshot carries a COMPLETE breakdown: while the first
    index is still filling in, today's figure is a partial count and the
    alert would fire on a number that is still growing for a reason other
    than use.
    """
    cost = getattr(snapshot, "cost", None)
    if cost is None or getattr(cost, "is_partial", True):
        return []
    out: list[tuple[str, tuple[str, ...], int]] = []
    for model_row in getattr(cost, "by_model", ()) or ():
        if not getattr(model_row, "is_unknown", False):
            continue
        names = tuple(name for name in (getattr(model_row, "raw_models", ()) or ()) if name)
        if not names:
            continue
        try:
            tokens = int(getattr(model_row, "total_tokens", 0) or 0)
        except (TypeError, ValueError):
            continue
        out.append((str(getattr(model_row, "vendor", "") or ""), names, tokens))
    return out


def _unpriced_conditions(snapshot: Any, *, min_tokens: int) -> dict[str, Event]:
    """``unpriced:<model>`` — a model with no published rate, over the floor.

    ``by_model`` is today, and the rollup folds every unrecognised model of one
    vendor into ONE bucket, so a bucket with two names cannot say how its
    tokens split. The message therefore quotes the bucket's figure as the
    bucket's ("between them"), never as one model's, and every name in it gets
    its own key so a NEW unpriced model joining an old one still announces
    itself. Held (see :func:`retained_keys`) while the name is in the 30-day
    ``unknown_models`` list, so a model that stays unpriced notifies once, not
    once a day. No network: the names and counts are the rollup's.
    """
    out: dict[str, Event] = {}
    for vendor, names, tokens in _unpriced_buckets(snapshot):
        if tokens < min_tokens:
            continue
        figure = f"{format_tokens(tokens)} tokens today"
        if len(names) > 1:
            figure = f"{figure} between {', '.join(names)}"
        for name in names:
            ledger_key = f"unpriced:{name}"
            out[ledger_key] = Event(
                key=ledger_key,
                kind="unpriced",
                severity=SEVERITY_WARN,
                scope=SCOPE_COST,
                title=f"{APP_TITLE} · unpriced model",
                subtitle=f"{vendor_label(vendor) if vendor else ''} {name}".strip(),
                message=f"{figure}, counted at $0 (no published rate)",
            )
    return out


def _reset_imminent_enabled(snapshot: Any, override: bool | None = None) -> bool:
    """Whether imminent-unlock and Codex reset-credit alerts are enabled."""
    if override is not None:
        return bool(override)
    snap_settings = getattr(snapshot, "settings", None)
    if isinstance(snap_settings, Mapping):
        return bool(
            snap_settings.get(
                "reset_imminent_alert_enabled",
                SETTINGS_DEFAULTS["reset_imminent_alert_enabled"],
            )
        )
    return bool(SETTINGS_DEFAULTS["reset_imminent_alert_enabled"])


_WEEKDAY_ABBR: Final[Mapping[str, int]] = {
    "mon": 0,
    "tue": 1,
    "wed": 2,
    "thu": 3,
    "fri": 4,
    "sat": 5,
    "sun": 6,
}


def _parse_reset_epoch(value: Any, *, now: float | None = None) -> float | None:
    """Parse an epoch, ISO-8601 timestamp, or local reset clock to POSIX seconds.

    Delegates to ``cc_usage_widget.resets.parse_reset_epoch`` when available,
    falling back to a pure-stdlib parser so this works before and after merge.
    """
    if value is None or isinstance(value, bool):
        return None
    try:
        from . import resets as _resets_mod
    except Exception:
        _resets_mod = None
    parser = getattr(_resets_mod, "parse_reset_epoch", None)
    if callable(parser):
        try:
            res = parser(value, now=now)
            if res is not None:
                return float(res)
        except Exception:
            pass
    if isinstance(value, (int, float)):
        val = float(value)
        return val if math.isfinite(val) and val > 0.0 else None
    raw = str(value or "").strip()
    if not raw:
        return None
    iso = _parse_iso_epoch(raw)
    if iso is not None:
        return iso
    if now is None:
        return None
    try:
        base = dt.datetime.fromtimestamp(float(now))
    except (OSError, OverflowError, TypeError, ValueError):
        return None
    parts = raw.split()
    # "HH:MM"
    if len(parts) == 1 and ":" in parts[0]:
        hh_s, _, mm_s = parts[0].partition(":")
        if hh_s.isdigit() and mm_s.isdigit() and len(mm_s) == 2:
            hh, mm = int(hh_s), int(mm_s)
            if 0 <= hh <= 23 and 0 <= mm <= 59:
                cand = base.replace(hour=hh, minute=mm, second=0, microsecond=0)
                if cand.timestamp() < float(now) - 30.0:
                    cand = cand + dt.timedelta(days=1)
                return cand.timestamp()
    # "Mon HH:MM"
    if len(parts) == 2 and parts[0].lower()[:3] in _WEEKDAY_ABBR and ":" in parts[1]:
        hh_s, _, mm_s = parts[1].partition(":")
        if hh_s.isdigit() and mm_s.isdigit() and len(mm_s) == 2:
            hh, mm = int(hh_s), int(mm_s)
            if 0 <= hh <= 23 and 0 <= mm <= 59:
                target_wd = _WEEKDAY_ABBR[parts[0].lower()[:3]]
                delta_days = (target_wd - base.weekday()) % 7
                cand = (base + dt.timedelta(days=delta_days)).replace(
                    hour=hh, minute=mm, second=0, microsecond=0
                )
                if cand.timestamp() < float(now) - 30.0:
                    cand = cand + dt.timedelta(days=7)
                return cand.timestamp()
    # "Nov 27 13:00"
    try:
        cand = dt.datetime.strptime(f"{base.year} {raw}", "%Y %b %d %H:%M")
    except ValueError:
        return None
    if cand < base - dt.timedelta(days=183):
        try:
            cand = cand.replace(year=base.year + 1)
        except ValueError:
            return None
    elif cand > base + dt.timedelta(days=183):
        try:
            cand = cand.replace(year=base.year - 1)
        except ValueError:
            return None
    return cand.timestamp()


def _reset_bucket(epoch: float | None) -> str:
    """Stable dedup bucket for a reset window, rounded to nearest 30 minutes."""
    if epoch is None:
        return "none"
    try:
        val = float(epoch)
    except (TypeError, ValueError):
        return "none"
    if not math.isfinite(val):
        return "none"
    return str(int(round(val / _RESET_BUCKET_SECONDS)) * _RESET_BUCKET_SECONDS)


def _imminent_unlock_conditions(snapshot: Any, *, now: float) -> dict[str, Event]:
    """``unlock_soon:<vendor>:<slot>:<window>:<reset_bucket>`` — capped seat
    (>= 95% Claude Fable or Codex) unlocking within 15 minutes.
    """
    out: dict[str, Event] = {}
    notes = getattr(snapshot, "account_notes", None)
    noted_slots = set(notes.keys()) if isinstance(notes, Mapping) else set()
    for key, row in _rows(snapshot).items():
        if bool(getattr(row, "disabled", False)):
            continue
        vendor = str(getattr(row, "vendor", "claude") or "claude")
        attn_kind = (getattr(row, "attention_kind", "") or "").strip()
        if attn_kind == SEVERITY_WARN:
            continue
        slot = getattr(row, "slot", "?")
        if vendor == "claude" and slot in noted_slots:
            continue
        expired = set(getattr(row, "expired_windows", ()) or ())
        candidates: list[tuple[str, float, Any, Any]] = []
        if vendor == "claude":
            scoped_resets = dict(getattr(row, "scoped_resets_at", ()) or ())
            for name, pct in getattr(row, "scoped_windows", ()) or ():
                if name in expired or pct is None or isinstance(pct, bool):
                    continue
                if not str(name).strip().lower().startswith("fable"):
                    continue
                try:
                    pct_val = float(pct)
                except (TypeError, ValueError):
                    continue
                if pct_val >= IMMINENT_UNLOCK_PCT:
                    candidates.append((str(name), pct_val, scoped_resets.get(name), None))
        elif vendor == VENDOR_CODEX:
            soonest = getattr(row, "soonest_reset_at", None)
            if _SEVEN_DAY_KEY not in expired:
                pct7 = getattr(row, "seven_day_pct", None)
                if pct7 is not None and not isinstance(pct7, bool):
                    try:
                        pct7_val = float(pct7)
                    except (TypeError, ValueError):
                        pct7_val = -1.0
                    if pct7_val >= IMMINENT_UNLOCK_PCT:
                        candidates.append(
                            ("7d", pct7_val, getattr(row, "seven_day_resets_at", None), soonest)
                        )
            if _FIVE_HOUR_KEY not in expired:
                pct5 = getattr(row, "five_hour_pct", None)
                if pct5 is not None and not isinstance(pct5, bool):
                    try:
                        pct5_val = float(pct5)
                    except (TypeError, ValueError):
                        pct5_val = -1.0
                    if pct5_val >= IMMINENT_UNLOCK_PCT:
                        candidates.append(
                            (
                                "5h",
                                pct5_val,
                                getattr(row, "five_hour_resets_at", None),
                                soonest if not candidates else None,
                            )
                        )
        name = _display_name(row)
        for win_label, _pct_val, raw_reset, fallback_epoch in candidates:
            reset_epoch = _parse_reset_epoch(raw_reset, now=now)
            if reset_epoch is None and fallback_epoch is not None:
                reset_epoch = _parse_reset_epoch(fallback_epoch, now=now)
            if reset_epoch is None:
                continue
            left = reset_epoch - float(now)
            if not (0.0 < left <= IMMINENT_UNLOCK_SECONDS):
                continue
            mins = max(1, int(round(left / 60.0)))
            bucket = _reset_bucket(reset_epoch)
            ledger_key = f"unlock_soon:{vendor}:{slot}:{win_label}:{bucket}"
            out[ledger_key] = Event(
                key=ledger_key,
                kind="unlock_soon",
                severity=SEVERITY_INFO,
                scope=key,
                title=f"{vendor_label(vendor)} {name}",
                subtitle=f"{win_label} unlocks in {mins}m",
                message=f"🔓 {name} ({win_label}) unlocks in {mins}m — fresh capacity incoming",
            )
    return out


def _codex_reset_credit_conditions(
    snapshot: Any, *, now: float | None = None
) -> dict[str, Event]:
    """``reset_credit:<slot>:<reset_bucket>`` — Codex seat >= 90% with usable reset credits."""
    out: dict[str, Event] = {}
    for key, row in _rows(snapshot).items():
        if getattr(row, "vendor", "") != VENDOR_CODEX:
            continue
        if bool(getattr(row, "disabled", False)):
            continue
        if (getattr(row, "attention_kind", "") or "").strip() == SEVERITY_WARN:
            continue
        expired = set(getattr(row, "expired_windows", ()) or ())
        if _SEVEN_DAY_KEY in expired:
            continue
        usable = getattr(row, "reset_credits_usable", None)
        if usable is None or isinstance(usable, bool):
            continue
        try:
            count = int(usable)
        except (TypeError, ValueError):
            continue
        if count < 1:
            continue
        pct = getattr(row, "seven_day_pct", None)
        if pct is None or isinstance(pct, bool):
            continue
        try:
            pct_val = float(pct)
        except (TypeError, ValueError):
            continue
        if pct_val < RESET_CREDIT_ALERT_PCT:
            continue
        reset_epoch = _parse_reset_epoch(getattr(row, "seven_day_resets_at", None), now=now)
        if reset_epoch is None:
            reset_epoch = _parse_reset_epoch(getattr(row, "soonest_reset_at", None), now=now)
        bucket = _reset_bucket(reset_epoch)
        slot = getattr(row, "slot", "?")
        name = _display_name(row)
        noun = "credit" if count == 1 else "credits"
        ledger_key = f"reset_credit:{slot}:{bucket}"
        out[ledger_key] = Event(
            key=ledger_key,
            kind="reset_credit",
            severity=SEVERITY_WARN,
            scope=key,
            title=f"{vendor_label(VENDOR_CODEX)} {name}",
            subtitle=f"Codex {format_pct(pct_val)} · {count} reset {noun} usable",
            message=f"⚡ {name} (Codex {format_pct(pct_val)}) has {count} usable reset {noun} available",
        )
    return out


def _reset_usable_conditions(snapshot: Any) -> dict[str, Event]:
    """``reset-usable:<row>`` — a Codex reset credit that can be spent now.

    Reads ``AccountRow.reset_credits_usable`` (lane codex-resets) with
    ``getattr``: ``None`` means "not reported" and never fires. Standing while
    the count is >= 1; released when it returns to 0, which re-arms it. The
    ledger makes it once per transition and once across a restart.
    """
    out: dict[str, Event] = {}
    for key, row in _rows(snapshot).items():
        if getattr(row, "vendor", "") != VENDOR_CODEX:
            continue
        usable = getattr(row, "reset_credits_usable", None)
        if usable is None or isinstance(usable, bool):
            continue
        try:
            count = int(usable)
        except (TypeError, ValueError):
            continue
        if count < 1:
            continue
        noun = "reset credit" if count == 1 else "reset credits"
        message = f"{_display_name(row)}: {count} {noun} usable now"
        weekly = _pct_of(row, _SEVEN_DAY_KEY)
        if weekly is not None:
            message = f"{message} — weekly {format_pct(weekly)}"
        ledger_key = f"reset-usable:{key}"
        out[ledger_key] = Event(
            key=ledger_key,
            kind="reset-usable",
            severity=SEVERITY_INFO,
            scope=key,
            title="Codex reset available",
            subtitle="",
            message=message,
        )
    return out


def _active_claude_row(snapshot: Any) -> Any | None:
    """Return the snapshot's active Claude row, if any."""
    active = getattr(snapshot, "active", None)
    if active is not None:
        return active
    for row in getattr(snapshot, "accounts", ()) or ():
        if getattr(row, "is_active", False):
            return row
    return None


def _session_dir_name(cwd: Any) -> str:
    """Short workspace directory basename for a notification (never a full path)."""
    text = str(cwd or "").strip().rstrip("/")
    if not text:
        return "workspace"
    return text.rsplit("/", 1)[-1] or "workspace"


def _latched_session_conditions(snapshot: Any) -> dict[str, Event]:
    """``latched:<pid>:<session_id>`` — live Claude session stuck on usage-credits latch.

    Deduped per ``(pid, session_id)`` so each latched session notifies ONCE per
    latch episode (and stays suppressed across restarts via the ledger).
    """
    out: dict[str, Event] = {}
    sessions = getattr(snapshot, "sessions", ()) or ()
    if not sessions:
        return out
    active = _active_claude_row(snapshot)
    active_alias = _display_name(active) if active is not None else ""
    for sess in sessions:
        if not bool(getattr(sess, "latched_credits", False)):
            continue
        try:
            pid = int(getattr(sess, "pid", 0) or 0)
        except (TypeError, ValueError):
            pid = 0
        sid = str(getattr(sess, "session_id", "") or "").strip()
        dir_name = _session_dir_name(getattr(sess, "cwd", ""))
        if active_alias:
            msg = (
                f"Session {dir_name} hit usage-credits latch — "
                f"run /exit && claude --resume to switch to {active_alias}"
            )
        else:
            msg = f"Session {dir_name} hit usage-credits latch — run /exit && claude --resume"
        ledger_key = f"latched:{pid}:{sid}"
        out[ledger_key] = Event(
            key=ledger_key,
            kind="latched",
            severity=SEVERITY_WARN,
            scope=SCOPE_FLEET,
            title=f"{APP_TITLE} · session latched",
            subtitle=dir_name,
            message=msg,
        )
    return out


def _asking_session_conditions(snapshot: Any) -> dict[str, Event]:
    """Per-session ``asking:<pid>:<session_id>`` standing conditions (SPEC-CAPACITY 17.8)."""
    out: dict[str, Event] = {}
    sessions = getattr(snapshot, "sessions", ()) or ()
    if not sessions:
        return out
    settings = getattr(snapshot, "settings", None)
    if not isinstance(settings, Mapping):
        settings = SETTINGS_DEFAULTS
    if not bool(settings.get("notify_session_asking", SETTINGS_DEFAULTS["notify_session_asking"])):
        return out
    for sess in sessions:
        if not bool(getattr(sess, "awaiting_account_choice", False)):
            continue
        try:
            pid = int(getattr(sess, "pid", 0) or 0)
        except (TypeError, ValueError):
            pid = 0
        sid = str(getattr(sess, "session_id", "") or "").strip()
        dir_name = _session_dir_name(getattr(sess, "cwd", ""))
        key = f"asking:{pid}:{sid}"
        out[key] = Event(
            key=key,
            kind="asking",
            severity=SEVERITY_WARN,
            scope=SCOPE_FLEET,
            title=f"{APP_TITLE} · session asks for an account",
            subtitle=dir_name,
            message=f"Session {dir_name} is waiting for you to pick an account — answer it in that session",
        )
    return out


def _thinking_dropped_conditions(snapshot: Any) -> dict[str, Event]:
    """Per-session ``thinking-dropped:<pid>:<session_id>`` standing conditions (SPEC-CAPACITY 17.8)."""
    out: dict[str, Event] = {}
    sessions = getattr(snapshot, "sessions", ()) or ()
    if not sessions:
        return out
    settings = getattr(snapshot, "settings", None)
    if not isinstance(settings, Mapping):
        settings = SETTINGS_DEFAULTS
    if not bool(settings.get("notify_thinking_dropped", SETTINGS_DEFAULTS["notify_thinking_dropped"])):
        return out
    for sess in sessions:
        if not bool(getattr(sess, "thinking_dropped", False)):
            continue
        try:
            pid = int(getattr(sess, "pid", 0) or 0)
        except (TypeError, ValueError):
            pid = 0
        sid = str(getattr(sess, "session_id", "") or "").strip()
        dir_name = _session_dir_name(getattr(sess, "cwd", ""))
        key = f"thinking-dropped:{pid}:{sid}"
        out[key] = Event(
            key=key,
            kind="thinking-dropped",
            severity=SEVERITY_WARN,
            scope=SCOPE_FLEET,
            title=f"{APP_TITLE} · session lost its thinking",
            subtitle=dir_name,
            message=(
                f"Session {dir_name} cannot use its thinking from another organization "
                "and goes on without it"
            ),
        )
    return out


def _session_notice_conditions(snapshot: Any) -> dict[str, Event]:
    """Two notices about a live session (SPEC-CAPACITY 17.8), each behind its own
    setting (``notify_session_asking``, ``notify_thinking_dropped``; the
    notifications switch gates both in :meth:`Notifier.notify`):

    * ``asking:<pid>:<session_id>`` while the session waits for the person to
      pick an account (``awaiting_account_choice``, Claude Code's refusal E3);
    * ``thinking-dropped:<pid>:<session_id>`` while it goes on without its
      thinking from another organization (``thinking_dropped``, E4).

    The fleet clears each flag on the reply that answers it, so the ledger holds
    the key for as long as that one ask or drop stands (one notice) and releases
    it when a pass sees it ended (and :data:`THROTTLE_SECONDS` have gone by since
    it was sent), which lets the next ask or drop of the same session notify
    again. An ask answered and asked again between two passes is one notice: the
    person was at that session. Named the way the latched-session notice names a session: the folder's
    own name, never its path; no branch, command or id reaches the words."""
    out = _asking_session_conditions(snapshot)
    out.update(_thinking_dropped_conditions(snapshot))
    return out


def _format_coalesced_dirs(events: Sequence[Event]) -> str:
    """Format up to two unique folder basenames plus a ``+N`` overflow counter."""
    unique_names: list[str] = []
    for ev in events:
        name = (ev.subtitle or "").strip() or "session"
        if name not in unique_names:
            unique_names.append(name)
    head = unique_names[:2]
    extra = len(events) - len(head)
    return ", ".join(head) + (f" +{extra}" if extra > 0 else "")


def _coalesce_session_events(events: Sequence[Event]) -> list[Event]:
    """Collapse ``>= 2`` simultaneous ``asking`` or ``thinking-dropped`` events
    into one calm summary banner per kind while leaving single-session events
    byte-for-byte unchanged."""
    asking = [ev for ev in events if ev.kind == "asking"]
    dropped = [ev for ev in events if ev.kind == "thinking-dropped"]
    coalesce_asking = len(asking) >= 2
    coalesce_dropped = len(dropped) >= 2
    if not coalesce_asking and not coalesce_dropped:
        return list(events)

    out: list[Event] = []
    emitted_asking = False
    emitted_dropped = False
    for ev in events:
        if ev.kind == "asking" and coalesce_asking:
            if not emitted_asking:
                emitted_asking = True
                shown = _format_coalesced_dirs(asking)
                count = len(asking)
                out.append(
                    Event(
                        key="asking:coalesced",
                        kind="asking",
                        severity=SEVERITY_WARN,
                        scope=SCOPE_FLEET,
                        title=f"{APP_TITLE} · sessions ask for an account",
                        subtitle=f"{count} sessions ({shown})",
                        message=f"{count} Claude sessions waiting for account choice ({shown})",
                    )
                )
            continue
        if ev.kind == "thinking-dropped" and coalesce_dropped:
            if not emitted_dropped:
                emitted_dropped = True
                shown = _format_coalesced_dirs(dropped)
                count = len(dropped)
                out.append(
                    Event(
                        key="thinking-dropped:coalesced",
                        kind="thinking-dropped",
                        severity=SEVERITY_WARN,
                        scope=SCOPE_FLEET,
                        title=f"{APP_TITLE} · sessions lost their thinking",
                        subtitle=f"{count} sessions ({shown})",
                        message=f"{count} Claude sessions lost preserved thinking ({shown})",
                    )
                )
            continue
        out.append(ev)
    return out


PINNED_WEEKLY_LINE_DEFAULT: Final[float] = 88.0
"""The weekly/Fable proactive line when the snapshot carries none (the
Preserved-Thinking Guard's default ``weekly_threshold``)."""


def _snapshot_float(snapshot: Any, name: str) -> float | None:
    raw = getattr(snapshot, name, None)
    if raw is None or isinstance(raw, bool):
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def _pinned_threshold_conditions(snapshot: Any, *, threshold: float) -> dict[str, Event]:
    """``pinned-threshold:<slot>`` - a Claude slot at its proactive line while live
    PINNED sessions run on it.

    Autoswitch moves the default login, never a pinned session: one on a slot
    nearing its wall can only finish its work or hand off. The line is the lower
    of the notification threshold and the autoswitch line - 5h against
    ``autoswitch_threshold``, 7d/scoped against the weekly line
    (``autoswitch_weekly_threshold``, default 88%). One event per slot (the
    ledger holds it while the slot stays hot, whatever sessions come and go);
    names are the sessions' own labels or directory basenames, never paths."""
    out: dict[str, Event] = {}
    sessions = getattr(snapshot, "sessions", ()) or ()
    if not sessions:
        return out
    pinned_by_slot: dict[int, list[str]] = {}
    for sess in sessions:
        if not bool(getattr(sess, "pinned", False)):
            continue
        slot = getattr(sess, "slot", None)
        if slot is None or isinstance(slot, bool):
            continue
        try:
            slot_num = int(slot)
        except (TypeError, ValueError):
            continue
        label = str(getattr(sess, "name", "") or "").strip()[:32] or _session_dir_name(getattr(sess, "cwd", ""))[:32]
        names = pinned_by_slot.setdefault(slot_num, [])
        if label not in names:
            names.append(label)
    if not pinned_by_slot:
        return out
    five_line = threshold
    auto_5h = _snapshot_float(snapshot, "autoswitch_threshold")
    if auto_5h is not None:
        five_line = min(five_line, auto_5h)
    weekly_line = _snapshot_float(snapshot, "autoswitch_weekly_threshold")
    weekly_line = min(threshold, weekly_line if weekly_line is not None else PINNED_WEEKLY_LINE_DEFAULT)
    for row in getattr(snapshot, "accounts", ()) or ():
        if str(getattr(row, "vendor", VENDOR_CLAUDE) or VENDOR_CLAUDE) != VENDOR_CLAUDE:
            continue
        try:
            slot_num = int(getattr(row, "slot", -1))
        except (TypeError, ValueError):
            continue
        names = pinned_by_slot.get(slot_num)
        if not names:
            continue
        peak: float | None = None
        for window_key, _label, pct, _resets in _windows(row):
            if pct is None:
                continue
            line = five_line if window_key == _FIVE_HOUR_KEY else weekly_line
            if float(pct) >= line and (peak is None or float(pct) > peak):
                peak = float(pct)
        if peak is None:
            continue
        shown = ", ".join(names[:4]) + (f" +{len(names) - 4}" if len(names) > 4 else "")
        key = f"pinned-threshold:{slot_num}"
        out[key] = Event(
            key=key,
            kind="pinned-threshold",
            severity=SEVERITY_WARN,
            scope=SCOPE_FLEET,
            title=f"{APP_TITLE} · pinned slot nearing limit",
            subtitle=f"#{slot_num} at {format_pct(peak)}",
            message=f"#{slot_num} at {format_pct(peak)}: finish or hand off {shown}",
        )
    return out


def _fable_burn_conditions(
    snapshot: Any, *, max_minutes: float = FABLE_BURN_WARN_MINUTES
) -> dict[str, Event]:
    """``fable-burn:<row>`` — rapid Fable burn ETA < *max_minutes* while Auto-switch is OFF.

    Keyed on the active row (never the countdown minutes) so a shrinking ETA
    from 11m -> 9m -> 7m notifies once, not once per tick.
    """
    out: dict[str, Event] = {}
    if bool(getattr(snapshot, "autoswitch_enabled", False)):
        return out
    raw_eta = getattr(snapshot, "fable_burn_eta_minutes", None)
    if raw_eta is None or isinstance(raw_eta, bool):
        return out
    try:
        eta = float(raw_eta)
    except (TypeError, ValueError):
        return out
    if not math.isfinite(eta) or eta <= 0.0 or eta >= max_minutes:
        return out
    active = _active_claude_row(snapshot)
    if active is None:
        return out
    expired = set(getattr(active, "expired_windows", ()) or ())
    fable_pct = next(
        (
            pct
            for name, pct in (getattr(active, "scoped_windows", ()) or ())
            if pct is not None
            and str(name).strip().lower().startswith("fable")
            and name not in expired
        ),
        None,
    )
    if fable_pct is None:
        return out
    try:
        fable_val = float(fable_pct)
    except (TypeError, ValueError):
        return out
    if fable_val >= ATTENTION_PCT:
        return out
    rkey = _row_key(active)
    ledger_key = f"fable-burn:{rkey}"
    mins = max(1, int(round(eta)))
    vendor = vendor_label(getattr(active, "vendor", "claude"))
    name = _display_name(active)
    rate_part = ""
    raw_rate = getattr(snapshot, "fable_burn_rate_pct_per_min", None)
    if raw_rate is not None and not isinstance(raw_rate, bool):
        try:
            rv = float(raw_rate)
            if math.isfinite(rv) and rv > 0.0:
                rate_part = f" at {rv:.1f}%/min"
        except (TypeError, ValueError):
            pass
    out[ledger_key] = Event(
        key=ledger_key,
        kind="fable-burn",
        severity=SEVERITY_WARN,
        scope=rkey,
        title=f"{vendor} {name}",
        subtitle=f"Fable {format_pct(fable_val)} · ~{mins}m to wall",
        message=(
            f"Rapid Fable burn{rate_part} with Auto-switch OFF — "
            "switch seats or enable Auto-switch"
        ),
    )
    return out


def _update_available_conditions(snapshot: Any) -> dict[str, Event]:
    """``update:<ver>`` / ``update:runtime:<ver>`` — a newer Belkins Usage Panel release.

    Reads ``snapshot.update_info`` defensively via ``getattr``. Skips mock
    preview objects (``is_mock=True``) so previewing the UI banner never spams
    real macOS Notification Center or Telegram.
    """
    out: dict[str, Event] = {}
    info = getattr(snapshot, "update_info", None)
    if info is None or not bool(getattr(info, "update_available", False)):
        return out
    if bool(getattr(info, "is_mock", False)):
        return out
    brand = str(getattr(info, "brand", "") or APP_BRAND).strip() or APP_BRAND
    panel_avail = bool(getattr(info, "panel_update_available", False))
    target_ver = str(getattr(info, "latest_version", "") or "").strip().lstrip("vV")
    eng_avail = bool(getattr(info, "engine_update_available", False))
    eng_ver = str(getattr(info, "engine_latest_version", "") or "").strip().lstrip("vV")
    if panel_avail and target_ver:
        ledger_key = f"update:{target_ver}"
        title = f"{brand} v{target_ver} ready"
    elif eng_avail and eng_ver:
        ledger_key = f"update:runtime:{eng_ver}"
        title = f"{brand} runtime v{eng_ver} ready"
    elif target_ver:
        ledger_key = f"update:{target_ver}"
        title = f"{brand} v{target_ver} ready"
    else:
        return out
    out[ledger_key] = Event(
        key=ledger_key,
        kind="update",
        severity=SEVERITY_INFO,
        scope=SCOPE_UPDATE,
        title=title,
        subtitle="New version available",
        message=f"Run bswap update or click Update in {APP_BRAND}",
    )
    return out


_RUNAWAY_WORDS: Final[Mapping[str, str]] = {
    "fast": "grew fast and is still running",
    "stuck": "detached and burning CPU",
    "slow": "growing for hours",
}


def _capacity_settings(snapshot: Any) -> Mapping[str, Any]:
    settings = getattr(snapshot, "settings", None)
    return settings if isinstance(settings, Mapping) else SETTINGS_DEFAULTS


def _capacity_on(settings: Mapping[str, Any], key: str) -> bool:
    return bool(settings.get(key, SETTINGS_DEFAULTS[key]))


def _capacity_conditions(snapshot: Any) -> dict[str, Event]:
    """Capacity's standing conditions (SPEC-CAPACITY 4.11, 4.12), by stable machine key.

    * ``capacity:critical`` (crit) while the state is critical;
    * ``capacity:runaway:<pid>:<start_us>`` per runaway: the pid AND its start
      time, because a pid alone is not an identity (trap 2.2) and a reused pid
      must not inherit a "seen" mark;
    * ``capacity:self`` while the panel is over its own cap (SPEC 4.9);
    * ``capacity:big:<pid>:<start_us>`` per leftover that asks for attention
      (``capacity.LEFTOVER_ATTENTION``) and holds 1 GB or more (SPEC 12.8);
    * ``capacity:state:<state>`` for ``few_left``, ``swapping``, ``wall``,
      ``heat`` and ``cpu``, only with ``capacity_notify_soft_states`` on.

    ``capacity:critical`` has two causes, kernel pressure and the compressor's
    store at 90% of its limit (SPEC-CAPACITY 15.7); its subtitle is the engine's
    reason, which names the cause.

    The ledger turns "while" into "on entering": a state that holds for six
    hours is one notification (trap 2.10). The engine's own windows (raised
    after a minute, cleared after two) are what keep a flapping reading from
    becoming a stream of them; this function adds none, so the two cannot
    disagree.

    Nothing is raised from a pass that failed (``ok`` False): its figures are
    absent or old. Everything is gated on ``capacity_enabled`` and
    ``capacity_notifications_enabled``. The wording uses the snapshot's own
    reason sentence, labels and sizes (``capacity.fmt_size``): no argv and no
    path can reach a notification, because none reaches the snapshot.
    """
    out: dict[str, Event] = {}
    cap = getattr(snapshot, "capacity", None)
    if cap is None or not bool(getattr(cap, "ok", False)):
        return out
    settings = _capacity_settings(snapshot)
    if not _capacity_on(settings, "capacity_enabled") or not _capacity_on(
        settings, "capacity_notifications_enabled"
    ):
        return out
    from .capacity import (  # noqa: PLC0415 - one module, one format
        LEFTOVER_ATTENTION,
        STATE_CRITICAL,
        STATE_WORDS,
        fmt_size,
    )

    machine = getattr(cap, "machine", None)
    reason = str(getattr(cap, "reason", "") or "").strip()
    states = tuple(getattr(cap, "states", ()) or ())
    state = str(getattr(cap, "state", "") or "")
    if state and state not in states:
        states = (state,) + states

    def holder() -> str:
        groups = list(getattr(cap, "tools", ()) or ()) + list(getattr(cap, "other_apps", ()) or ())
        groups += [
            _Holder(str(getattr(s, "name", "") or "a session"), int(getattr(s, "footprint", 0) or 0))
            for s in (getattr(cap, "sessions", ()) or ())
        ]
        if not groups:
            return ""
        top = max(groups, key=lambda g: int(getattr(g, "footprint", 0) or 0))
        label = str(getattr(top, "label", "") or "")[:48]
        return f"largest holder: {label} {fmt_size(int(getattr(top, 'footprint', 0) or 0))}" if label else ""

    if STATE_CRITICAL in states:
        swap = int(getattr(machine, "swap_used", 0) or 0) if machine is not None else 0
        out["capacity:critical"] = Event(
            key="capacity:critical",
            kind="capacity",
            severity=SEVERITY_CRIT,
            scope=SCOPE_CAPACITY,
            title=f"{APP_TITLE} · memory critical",
            subtitle=reason or f"macOS reports critical memory pressure, {fmt_size(swap)} in swap",
            message=holder(),
        )
    for runaway in getattr(cap, "runaways", ()) or ():
        try:
            pid, start_us = int(runaway.pid), int(runaway.start_us)
        except (AttributeError, TypeError, ValueError):
            continue
        key = f"capacity:runaway:{pid}:{start_us}"
        label = str(getattr(runaway, "label", "") or "a process")[:48]
        owner = str(getattr(runaway, "owner", "") or "")[:48]
        rule = str(getattr(runaway, "rule", "") or "")
        growth = float(getattr(runaway, "growth_mb_min", 0.0) or 0.0)
        cpu = float(getattr(runaway, "cpu_pct", 0.0) or 0.0)
        detail = [_RUNAWAY_WORDS.get(rule, "runaway")]
        if growth > 0:
            detail.append(f"{growth:.0f} MB/min")
        if cpu >= 1:
            detail.append(f"{cpu:.0f}% CPU")
        out[key] = Event(
            key=key,
            kind="capacity",
            severity=SEVERITY_WARN,
            scope=SCOPE_CAPACITY,
            title=f"{APP_TITLE} · runaway process",
            subtitle=f"{label}{f' ({owner})' if owner else ''} at {fmt_size(int(getattr(runaway, 'footprint', 0) or 0))}",
            message=", ".join(detail),
        )
    if bool(getattr(cap, "self_over_cap", False)):
        try:
            cap_mb = int(settings.get("capacity_self_cap_mb", SETTINGS_DEFAULTS["capacity_self_cap_mb"]))
        except (TypeError, ValueError):
            cap_mb = int(SETTINGS_DEFAULTS["capacity_self_cap_mb"])
        out["capacity:self"] = Event(
            key="capacity:self",
            kind="capacity",
            severity=SEVERITY_WARN,
            scope=SCOPE_CAPACITY,
            title=f"{APP_TITLE} · over its memory cap",
            subtitle=f"this panel holds {fmt_size(int(getattr(cap, 'self_footprint', 0) or 0))}, cap {cap_mb} MB",
            message="it restarts itself to give the memory back; if it cannot, its menu says why",
        )
    for left in getattr(cap, "leftovers", ()) or ():
        # SPEC-CAPACITY 12.8: a leftover that asks for attention and holds a
        # gigabyte or more, once per identity (pid AND start time, trap 2.2).
        # A listed one only ever appears in the full list; a small one is not
        # worth an interruption. Label, size and evidence only (trap 2.9).
        try:
            pid, start_us = int(left.pid), int(left.start_us)
            footprint = int(getattr(left, "footprint", 0) or 0)
        except (AttributeError, TypeError, ValueError):
            continue
        # ``heavy`` is the engine's own 1 GB line, held at 90% once reached: the bare floor
        # here let a tree swinging around it drop out of the condition, be released by the
        # ledger a minute later, and notify again on the next swing.
        if str(getattr(left, "klass", "") or "") not in LEFTOVER_ATTENTION or not bool(getattr(left, "heavy", False)):
            continue
        key = f"capacity:big:{pid}:{start_us}"
        label = str(getattr(left, "label", "") or "a process")[:48]
        evidence = str(getattr(left, "evidence", "") or "")[:64]
        out[key] = Event(
            key=key,
            kind="capacity",
            severity=SEVERITY_WARN,
            scope=SCOPE_CAPACITY,
            title=f"{APP_TITLE} · left behind",
            subtitle=f"{label} holds {fmt_size(footprint)}",
            message=f"{evidence + '; ' if evidence else ''}the menu can stop it",
        )
    if _capacity_on(settings, "capacity_notify_soft_states"):
        for soft in _CAPACITY_SOFT_STATES:
            if soft not in states:
                continue
            key = f"capacity:state:{soft}"
            out[key] = Event(
                key=key,
                kind="capacity",
                severity=SEVERITY_WARN,
                scope=SCOPE_CAPACITY,
                title=f"{APP_TITLE} · {STATE_WORDS.get(soft, soft)}",
                subtitle=reason,
                message=holder() if soft in ("few_left", "swapping", "wall") else "",
            )
    return out


@dataclass(frozen=True, slots=True)
class _Holder:
    """A session seen as a holder: its name as the label, its tree's footprint."""

    label: str
    footprint: int


def rearms(key: str) -> bool:
    """Whether a held *key* is sent again after :data:`ATTENTION_REARM_SECONDS`.

    Codex ``warn`` attention keys only (``attention:codex:<slot>:<alias>:warn``):
    a dead login, no access, offline. Claude sentinel keys (``sentinel:*``) are
    deliberately NOT re-armed - claude-swap owns those faults and their
    remedies, and the same constant is not applied to them unless someone
    decides to on purpose. ``crit`` (a capped plan) is a wall with its own
    ``back`` event, not a thing to be reminded of.
    """
    return key.startswith(f"attention:{VENDOR_CODEX}:") and key.endswith(f":{SEVERITY_WARN}")


def _detect_raw(
    previous: Any,
    current: Any,
    *,
    threshold: float | None = None,
    now: float | None = None,
    unpriced_min_tokens: int | None = None,
    reset_imminent_alert_enabled: bool | None = None,
) -> list[Event]:
    """Uncoalesced transition events keyed individually for ledger tracking."""
    limit = _threshold_of({"notification_threshold_pct": threshold} if threshold is not None else None)
    floor = _unpriced_floor_of(
        {"unpriced_alert_min_tokens": unpriced_min_tokens} if unpriced_min_tokens is not None else None
    )
    events = _pct_events(previous, current, threshold=limit)
    options = {
        "now": now,
        "threshold": limit,
        "unpriced_min_tokens": floor,
        "reset_imminent_alert_enabled": reset_imminent_alert_enabled,
    }
    before = _standing_conditions(previous, **options)
    standing = _standing_conditions(current, **options)
    for key in sorted(standing):
        if key not in before:
            events.append(standing[key])
    return events


def detect(
    previous: Any,
    current: Any,
    *,
    threshold: float | None = None,
    now: float | None = None,
    unpriced_min_tokens: int | None = None,
    reset_imminent_alert_enabled: bool | None = None,
) -> list[Event]:
    """Everything that became true between *previous* and *current*. PURE.

    No I/O, no clock, no ledger, no sending. ``previous`` may be ``None`` (the
    very first publish), in which case only the standing conditions of
    *current* are reported — a percentage rule needs two readings.

    Args:
        previous: the snapshot last published, or ``None``.
        current: the snapshot being published now.
        threshold: alert percentage; defaults to the settings default.
        now: the instant to judge a login's expiry against. ``None`` (no
            clock) leaves the pre-expiry rule out, which keeps this pure.
        unpriced_min_tokens: the unpriced-model floor; ``None`` means the
            settings default, 0 turns the rule off.
        reset_imminent_alert_enabled: override for imminent-unlock and Codex
            reset-credit alerts; ``None`` reads ``snapshot.settings``.

    Returns:
        Events in a stable order: percentage transitions first, then standing
        conditions sorted by key (with ``>= 2`` simultaneous ``asking`` or
        ``thinking-dropped`` session notices coalesced into one calm summary),
        so two runs over the same pair of snapshots produce the same list.
    """
    return _coalesce_session_events(
        _detect_raw(
            previous,
            current,
            threshold=threshold,
            now=now,
            unpriced_min_tokens=unpriced_min_tokens,
            reset_imminent_alert_enabled=reset_imminent_alert_enabled,
        )
    )


def retained_keys(
    snapshot: Any,
    *,
    threshold: float,
    now: float | None = None,
    unpriced_min_tokens: int | None = None,
    reset_imminent_alert_enabled: bool | None = None,
) -> set[str]:
    """Ledger keys whose condition is still true of *snapshot*.

    The ledger releases everything else — subject to the throttle, and to
    :func:`observed_scopes`, which is what stops a tick that saw nothing from
    counting as a tick that saw the problem go away.
    """
    keys: set[str] = set(
        _standing_conditions(
            snapshot,
            now=now,
            threshold=threshold,
            unpriced_min_tokens=unpriced_min_tokens,
            reset_imminent_alert_enabled=reset_imminent_alert_enabled,
        )
    )
    if snapshot is not None:
        # Hold the rapid Fable burn key through the hysteresis band (< 15 min)
        # so jitter around the 12 min threshold cannot fire twice.
        keys.update(_fable_burn_conditions(snapshot, max_minutes=FABLE_BURN_RECOVER_MINUTES))
    for key in list(keys):
        if key.startswith("spend:") and key.endswith(":capped"):
            # A capped spend limit still stands past the threshold: dropping
            # the threshold key here would let it fire the moment the
            # percentage slips back from 100 to 99.
            keys.add(key[: -len("capped")] + "threshold")
    cost = getattr(snapshot, "cost", None) if snapshot is not None else None
    if cost is not None and not getattr(cost, "is_partial", True):
        # Once per model name, not once per day: the key is held for as long
        # as the name is still in the 30-day unpriced list.
        for name in getattr(cost, "unknown_models", ()) or ():
            if name:
                keys.add(f"unpriced:{name}")
    rows = _rows(snapshot)
    for key, row in rows.items():
        for window_key, _label, pct, _resets in _windows(row):
            if pct is None:
                continue
            if pct >= ATTENTION_PCT:
                keys.add(f"capped:{key}:{window_key}")
            if pct >= threshold:
                keys.add(f"threshold:{key}:{window_key}")
            if pct < RECOVERY_PCT:
                keys.add(f"back:{key}:{window_key}")
    return keys


def observed_scopes(snapshot: Any) -> set[str]:
    """Which :attr:`Event.scope` values this snapshot can speak for.

    A row absent from the snapshot was not *observed to be fine*: the source
    may simply have failed this tick (``quota_rows`` goes empty on a Codex poll
    error). Its keys are therefore held rather than released, and the operator
    is not told twice about the same wall because a poll blipped.
    """
    scopes: set[str] = set(_rows(snapshot))
    scopes.add(SCOPE_AUDIT)  # a snapshot always answers "is there drift"
    cost = getattr(snapshot, "cost", None) if snapshot is not None else None
    if cost is not None and not getattr(cost, "is_partial", True):
        scopes.add(SCOPE_COST)
    notes = getattr(snapshot, "account_notes", None)
    if (
        (notes and isinstance(notes, Mapping))
        or (getattr(snapshot, "accounts", ()) or ())
        or getattr(snapshot, "alert", None)
    ):
        scopes.add(SCOPE_SENTINEL)
    if snapshot is not None and hasattr(snapshot, "sessions"):
        fleet_notes = getattr(snapshot, "fleet_notes", ()) or ()
        if not any("fleet unreadable" in str(note) for note in fleet_notes):
            scopes.add(SCOPE_FLEET)
    upd_info = getattr(snapshot, "update_info", None)
    if upd_info is not None and not bool(getattr(upd_info, "is_mock", False)):
        scopes.add(SCOPE_UPDATE)
    # Only a capacity pass that READ something speaks for capacity. No
    # snapshot field (off, or not sampled yet) or ok=False (the table could not
    # be read) holds every capacity key rather than releasing it.
    cap = getattr(snapshot, "capacity", None) if snapshot is not None else None
    if cap is not None and bool(getattr(cap, "ok", False)):
        scopes.add(SCOPE_CAPACITY)
    return scopes


# ---------------------------------------------------------------------------
# The ledger
# ---------------------------------------------------------------------------


def _atomic_write_json(path: Path, payload: Any, *, log: Callable[[str], None]) -> bool:
    """Write *payload* to *path* atomically at 0600. Never raises.

    Same contract as ``state._JsonStore._write`` — temp file in the same
    directory, fsync, ``os.replace`` — but local, because this file holds a
    credential in one of its two uses and must never inherit a mode from an
    existing file the way the settings store deliberately does.
    """
    tmp_path: Path | None = None
    try:
        data = json.dumps(payload, indent=2, sort_keys=True).encode("utf-8")
        path.parent.mkdir(parents=True, exist_ok=True)
        # ``.tmp.json`` rather than ``.tmp``: the widget home IS this
        # repository on a source install, and the tree's ignore convention for
        # a half-written file is ``*.tmp.*``. A crash between ``mkstemp`` and
        # ``os.replace`` leaves this file behind, and an orphan holding a
        # Telegram token must not be able to show up as an untracked file that
        # someone commits (the notify.json / notify_state.json ignore lines
        # cover only the final names).
        fd, tmp_name = tempfile.mkstemp(
            dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp.json"
        )
        tmp_path = Path(tmp_name)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, _FILE_MODE)
        os.replace(tmp_path, path)
        tmp_path = None
    except (OSError, TypeError, ValueError) as exc:
        log(f"notify: cannot write {path.name}: {type(exc).__name__}: {exc}")
        return False
    else:
        return True
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink()
            except OSError:
                pass


class _Ledger:
    """``{key: (last_fired_epoch, scope)}``, persisted, never authoritative.

    Loaded lazily and only when there is something to decide: a tick with no
    transition and no release performs no write at all, which is what keeps
    this feature inside the SPEC 2.1 idle budget.
    """

    def __init__(self, path: Path, *, log: Callable[[str], None] = _log_noop) -> None:
        self._path = Path(path)
        self._log = log
        self._fired: dict[str, tuple[float, str]] | None = None

    @property
    def path(self) -> Path:
        return self._path

    def _load(self) -> dict[str, tuple[float, str]]:
        if self._fired is not None:
            return self._fired
        fired: dict[str, tuple[float, str]] = {}
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raw = None
        except (OSError, ValueError, UnicodeDecodeError) as exc:
            self._log(f"notify: unreadable ledger ({type(exc).__name__}); starting empty")
            raw = None
        if isinstance(raw, Mapping):
            entries = raw.get("fired")
            if isinstance(entries, Mapping):
                for key, entry in entries.items():
                    when, scope = entry, ""
                    if isinstance(entry, Mapping):
                        when, scope = entry.get("at"), str(entry.get("scope", "") or "")
                    try:
                        fired[str(key)] = (float(when), scope)
                    except (TypeError, ValueError):
                        continue
        self._fired = fired
        return fired

    def suppressed(self, key: str) -> bool:
        """True when *key* has already been announced and not yet released."""
        return key in self._load()

    def age(self, key: str, now: float) -> float | None:
        """Seconds since *key* was last sent, or ``None`` when it is not held.

        What the per-kind re-arm reads (:func:`rearms`): a held key is released
        only when its condition goes false, so a condition that never goes
        false needs its age, not its presence, to be sent again.
        """
        entry = self._load().get(key)
        return None if entry is None else float(now) - entry[0]

    def commit(
        self,
        events: Sequence[Event],
        retained: set[str],
        observed: set[str],
        *,
        now: float,
    ) -> bool:
        """Record what was just sent and release what is no longer true.

        Called on EVERY publish, not only on a publish that notified: a key is
        released when its condition goes false, and a tick where nothing fires
        is exactly the tick where that usually happens. The write is what costs,
        so it happens only when the map actually changed — an idle widget with
        nothing standing performs no I/O here at all (SPEC 2.1).

        A key is released only when its scope was actually *observed*: a source
        that failed this tick published no rows, and "I did not see it" must not
        be read as "it is fixed". :data:`LEDGER_MAX_AGE_SECONDS` bounds the
        entries that are held that way forever (an account that was deleted).

        Returns whether anything changed.
        """
        fired = self._load()
        before = dict(fired)
        for event in events:
            fired[event.key] = (now, event.scope)
        for key, (when, scope) in list(fired.items()):
            if key in retained:
                continue
            age = now - when
            if scope and scope not in observed:
                if age > LEDGER_MAX_AGE_SECONDS:
                    del fired[key]
                continue
            if age > THROTTLE_SECONDS:
                del fired[key]
        if fired == before:
            return False
        payload = {
            "version": _LEDGER_VERSION,
            "fired": {key: {"at": when, "scope": scope} for key, (when, scope) in fired.items()},
        }
        _atomic_write_json(self._path, payload, log=self._log)
        return True

    def entry_count(self) -> int:
        return len(self._load())


# ---------------------------------------------------------------------------
# Credentials
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True, repr=False)
class TelegramCredentials:
    """A bot token and a chat id. Its ``repr`` never contains the token.

    ``repr`` is overridden rather than trusted to be unused: a credential
    object reaches a log line the moment somebody writes ``f"{creds}"`` in a
    debug print, and the privacy test in ``tests/test_privacy.py`` treats a
    plain dataclass repr as a leak.
    """

    token: str
    chat_id: str

    def __repr__(self) -> str:  # pragma: no cover - trivial, asserted in tests
        return f"TelegramCredentials(chat_id={self.chat_id!r}, token={_REDACTED})"

    def redact(self, text: str) -> str:
        """*text* with the token replaced. Applied to anything that may be logged."""
        return text.replace(self.token, _REDACTED) if self.token else text


def load_telegram_credentials(
    path: Path | str = NOTIFY_CREDENTIALS_PATH,
) -> tuple[TelegramCredentials | None, str]:
    """Read ``notify.json``. Returns ``(credentials, reason)``.

    ``reason`` is a human line for ``status`` and the Settings menu; it never
    contains any part of the token. A file that anyone but the owner can read
    is REFUSED rather than used — a bot token is a password, and the widget
    would otherwise happily send from a credential the whole machine can see.
    """
    target = Path(path)
    try:
        info = target.lstat()
    except FileNotFoundError:
        return None, f"no {target.name}"
    except OSError as exc:
        return None, f"cannot stat {target.name}: {type(exc).__name__}"
    if stat.S_ISLNK(info.st_mode):
        return None, f"{target.name} is a symlink; refusing credentials"
    if not stat.S_ISREG(info.st_mode):
        return None, f"{target.name} is not a regular file"
    if stat.S_IMODE(info.st_mode) & 0o077:
        return None, f"{target.name} is group/world readable; chmod 600 it"
    open_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(target), open_flags)
        try:
            finfo = os.fstat(fd)
            if not stat.S_ISREG(finfo.st_mode):
                return None, f"{target.name} is not a regular file"
            if stat.S_IMODE(finfo.st_mode) & 0o077:
                return None, f"{target.name} is group/world readable; chmod 600 it"
            with os.fdopen(fd, "r", encoding="utf-8") as handle:
                fd = -1
                raw = json.loads(handle.read())
        finally:
            if fd >= 0:
                os.close(fd)
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        return None, f"{target.name} is not readable JSON ({type(exc).__name__})"
    if not isinstance(raw, Mapping):
        return None, f"{target.name} is not an object"
    block = raw.get("telegram")
    block = block if isinstance(block, Mapping) else raw
    token = str(block.get("token", "") or "")
    chat_id = str(block.get("chat_id", "") or "")
    if not token:
        return None, f"{target.name} carries no telegram token"
    if not chat_id:
        return None, f"{target.name} carries no chat_id"
    return TelegramCredentials(token=token, chat_id=chat_id), "ok"


# ---------------------------------------------------------------------------
# Senders
# ---------------------------------------------------------------------------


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

    Preserves test monkeypatches on ``notify.subprocess`` or ``subprocess.run``;
    otherwise prefers ``claude_swap.spawn.run`` when importable and falls back
    to CPython's Darwin ``posix_spawn`` path.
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


class MacSender:
    """Notification Center, via ``rumps`` with an ``osascript`` fallback.

    ``rumps.notification`` only works from inside a running, bundled rumps app;
    from the CLI (``notify test``) there is no app, so the fallback is not
    defensive decoration — it is the path that CLI takes every time.
    """

    def __init__(
        self,
        *,
        notifier: Callable[[str, str, str], Any] | None = None,
        runner: Callable[[Sequence[str]], Any] | None = None,
        log: Callable[[str], None] = _log_noop,
    ) -> None:
        self._notifier = notifier
        self._runner = runner
        self._log = log

    def send(self, event: Event) -> bool:
        if self._try_rumps(event):
            return True
        return self._try_osascript(event)

    def _try_rumps(self, event: Event) -> bool:
        notifier = self._notifier
        if notifier is None:
            try:
                import rumps  # noqa: PLC0415 - optional, and only on macOS
            except Exception:
                return False
            notifier = rumps.notification
        try:
            notifier(event.title, event.subtitle, event.message)
        except Exception as exc:
            self._log(f"notify: rumps notification failed ({type(exc).__name__}); using osascript")
            return False
        return True

    def _try_osascript(self, event: Event) -> bool:
        runner = self._runner
        if runner is None:
            def runner(argv: Sequence[str]) -> Any:  # type: ignore[misc]
                return _spawn_run(list(argv), check=True, capture_output=True, timeout=10)

        body = str(event.message or event.subtitle)
        title = str(event.title)
        subtitle = str(event.subtitle) if event.message else ""
        if subtitle:
            argv = [
                "osascript",
                "-e",
                "on run argv",
                "-e",
                "display notification (item 1 of argv) with title (item 2 of argv) subtitle (item 3 of argv)",
                "-e",
                "end run",
                "--",
                body,
                title,
                subtitle,
            ]
        else:
            argv = [
                "osascript",
                "-e",
                "on run argv",
                "-e",
                "display notification (item 1 of argv) with title (item 2 of argv)",
                "-e",
                "end run",
                "--",
                body,
                title,
            ]
        try:
            runner(argv)
        except Exception as exc:
            self._log(f"notify: osascript failed ({type(exc).__name__})")
            return False
        return True


class TelegramSender:
    """``POST /bot<token>/sendMessage``, with the token confined to the URL.

    The URL is never logged, never returned and never stored: the only thing
    that leaves this class is a boolean and, on failure, an exception TYPE plus
    a message run through :meth:`TelegramCredentials.redact`.
    """

    def __init__(
        self,
        credentials: TelegramCredentials,
        *,
        opener: Callable[..., Any] | None = None,
        timeout: float = TELEGRAM_TIMEOUT_SECONDS,
        log: Callable[[str], None] = _log_noop,
        api_root: str = TELEGRAM_API_ROOT,
    ) -> None:
        self._credentials = credentials
        self._opener = opener if opener is not None else urllib.request.urlopen
        self._timeout = float(timeout)
        self._log = log
        self._api_root = api_root.rstrip("/")

    def send(self, event: Event) -> bool:
        creds = self._credentials
        url = f"{self._api_root}/bot{creds.token}/sendMessage"
        payload = urllib.parse.urlencode(
            {
                "chat_id": creds.chat_id,
                "text": event.text,
                "disable_notification": "false",
            }
        ).encode("utf-8")
        request = urllib.request.Request(
            url,
            data=payload,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        try:
            response = self._opener(request, timeout=self._timeout)
        except Exception as exc:
            self._log(
                "notify: telegram send failed "
                f"({type(exc).__name__}: {creds.redact(str(exc))})"
            )
            return False
        try:
            status = int(getattr(response, "status", 0) or getattr(response, "code", 0) or 0)
        except (TypeError, ValueError):
            status = 0
        closer = getattr(response, "close", None)
        if callable(closer):
            try:
                closer()
            except Exception:  # pragma: no cover - a fake with a broken close
                pass
        if status and status >= 400:
            self._log(f"notify: telegram refused the message (HTTP {status})")
            return False
        return True


# ---------------------------------------------------------------------------
# The notifier
# ---------------------------------------------------------------------------


def _dispatch_on_daemon_thread(work: Callable[[], None]) -> None:
    """Run *work* on a short-lived daemon thread.

    The worker thread owns a cadence; a Telegram request owns up to ten seconds
    of timeout. Those two facts must not meet.
    """
    threading.Thread(target=work, name="cc-usage-notify", daemon=True).start()


class Notifier:
    """Detection + ledger + dispatch, wired into the worker's publish path."""

    def __init__(
        self,
        *,
        settings: Callable[[], Mapping[str, Any]] | None = None,
        ledger_path: Path | str = NOTIFY_STATE_PATH,
        credentials_path: Path | str = NOTIFY_CREDENTIALS_PATH,
        mac_sender: Any | None = None,
        telegram_sender: Any | None = None,
        clock: Callable[[], float] = time.time,
        dispatch: Callable[[Callable[[], None]], None] = _dispatch_on_daemon_thread,
        log: Callable[[str], None] = _log_noop,
    ) -> None:
        self._settings = settings if settings is not None else (lambda: dict(SETTINGS_DEFAULTS))
        self._ledger = _Ledger(Path(ledger_path), log=log)
        self._credentials_path = Path(credentials_path)
        self._mac_sender = mac_sender
        self._telegram_sender = telegram_sender
        self._telegram_injected = telegram_sender is not None
        self._credentials_sig: tuple[int, int, int] | None = None
        self._credentials_checked = False
        self._tg_update_offset: int = 0
        self._clock = clock
        self._dispatch = dispatch
        self._log = log

    # -- detection (pure) --------------------------------------------------

    def observe(self, previous: Any, current: Any, *, now: float | None = None) -> list[Event]:
        """:func:`detect` at the configured threshold and unpriced floor, judged
        at *now* (default: the injected clock). No I/O, no sends."""
        settings = self._current_settings()
        reset_imminent = bool(
            settings.get(
                "reset_imminent_alert_enabled",
                SETTINGS_DEFAULTS["reset_imminent_alert_enabled"],
            )
        )
        return detect(
            previous,
            current,
            threshold=self.threshold(),
            now=float(self._clock()) if now is None else float(now),
            unpriced_min_tokens=self.unpriced_floor(),
            reset_imminent_alert_enabled=reset_imminent,
        )

    def unpriced_floor(self) -> int:
        return _unpriced_floor_of(self._current_settings())

    def threshold(self) -> float:
        return _threshold_of(self._current_settings())

    def _current_settings(self) -> Mapping[str, Any]:
        try:
            settings = self._settings()
        except Exception:
            return dict(SETTINGS_DEFAULTS)
        return settings if isinstance(settings, Mapping) else dict(SETTINGS_DEFAULTS)

    # -- the impure half ---------------------------------------------------

    def notify(self, previous: Any, current: Any) -> list[Event]:
        """Detect, deduplicate, persist, dispatch. Returns what was sent.

        Called on the worker thread from ``BackgroundWorker._publish``. It is
        allowed to touch the disk (a sub-kilobyte ledger, only when something
        happened) but never to send: that is handed to ``dispatch``.
        """
        settings = self._current_settings()
        if not bool(settings.get("notifications_enabled", SETTINGS_DEFAULTS["notifications_enabled"])):
            return []
        threshold = self.threshold()
        floor = self.unpriced_floor()
        reset_imminent = bool(
            settings.get(
                "reset_imminent_alert_enabled",
                SETTINGS_DEFAULTS["reset_imminent_alert_enabled"],
            )
        )
        now = float(self._clock())
        raw_events = _detect_raw(
            previous,
            current,
            threshold=threshold,
            now=now,
            unpriced_min_tokens=floor,
            reset_imminent_alert_enabled=reset_imminent,
        )
        fresh_raw = [event for event in raw_events if not self._ledger.suppressed(event.key)]
        # Per-kind re-arm (CX-6): a standing Codex warn that has been held for
        # ATTENTION_REARM_SECONDS is sent again. `detect` cannot see it - the
        # condition was already true of `previous` - so it is read from the
        # standing set directly, and committing it below restamps its age.
        sent = {event.key for event in fresh_raw}
        standing = _standing_conditions(
            current,
            now=now,
            threshold=threshold,
            unpriced_min_tokens=floor,
            reset_imminent_alert_enabled=reset_imminent,
        )
        for key in sorted(standing):
            if key in sent or not rearms(key):
                continue
            age = self._ledger.age(key, now)
            if age is not None and age >= ATTENTION_REARM_SECONDS:
                fresh_raw.append(standing[key])
        # Reconcile on every publish, fired or not: commit individual session keys
        # even when dispatched as one coalesced banner so partial resolution or a
        # restart never re-notifies sessions already announced in the batch.
        self._ledger.commit(
            fresh_raw,
            retained_keys(
                current,
                threshold=threshold,
                now=now,
                unpriced_min_tokens=floor,
                reset_imminent_alert_enabled=reset_imminent,
            ),
            observed_scopes(current),
            now=now,
        )
        if not fresh_raw:
            return []
        fresh = _coalesce_session_events(fresh_raw)
        telegram_on = bool(
            settings.get(
                "telegram_notifications_enabled",
                SETTINGS_DEFAULTS["telegram_notifications_enabled"],
            )
        )
        batch = tuple(fresh)
        self._dispatch(lambda: self._send_all(batch, telegram=telegram_on))
        return fresh

    def _send_all(self, events: Sequence[Event], *, telegram: bool) -> None:
        """Runs on the dispatcher's thread. Never raises into it."""
        mac = self._mac_sender
        if mac is None:
            mac = self._mac_sender = MacSender(log=self._log)
        for event in events:
            try:
                ok = mac.send(event)
            except Exception as exc:  # a sender must not kill the batch
                self._log(f"notify: macOS send raised {type(exc).__name__}")
                continue
            if ok:
                # The KEY, never the wording: it is machine-stable, carries no
                # figure that could be stale in a log, and is how a later
                # reader proves an announcement happened (0 such lines existed
                # before CX-6, so nothing proved Sep 20 was ever sent).
                self._log(f"notify: sent {event.key}")
        if not telegram:
            return
        sender = self._telegram()
        if sender is None:
            return
        for event in events:
            try:
                ok = sender.send(event)
            except Exception:
                self._log("notify: telegram send raised")
                continue
            if ok:
                self._log(f"notify: sent {event.key} via telegram")

    def _telegram(self) -> Any | None:
        if self._telegram_injected:
            return self._telegram_sender
        sig: tuple[int, int, int] | None = None
        try:
            st = self._credentials_path.lstat()
            sig = (int(st.st_mtime_ns), int(st.st_size), int(stat.S_IMODE(st.st_mode)))
        except OSError:
            sig = None
        if self._credentials_checked and sig == self._credentials_sig:
            return self._telegram_sender
        self._credentials_checked = True
        self._credentials_sig = sig
        credentials, reason = load_telegram_credentials(self._credentials_path)
        if credentials is None:
            self._log(f"notify: telegram disabled ({reason})")
            self._telegram_sender = None
        else:
            self._telegram_sender = TelegramSender(credentials, log=self._log)
        return self._telegram_sender

    # -- opt-in 2-way Telegram commands -----------------------------------

    def _format_status_reply(self, snapshot: Any) -> str:
        """Build a privacy-safe status summary (aliases & slots only; never emails or tokens)."""
        parts: list[str] = []
        active = getattr(snapshot, "active", None)
        if active is not None:
            alias = getattr(active, "alias", "") or f"#{getattr(active, 'slot', '?')}"
            fh = getattr(active, "five_hour_pct", None)
            wk = getattr(active, "seven_day_pct", None)
            win_bits = []
            if fh is not None:
                win_bits.append(f"5h {format_pct(fh)}")
            if wk is not None:
                win_bits.append(f"7d {format_pct(wk)}")
            parts.append(f"Claude #{getattr(active, 'slot', '?')} ({alias}): " + (", ".join(win_bits) or "ok"))
        accounts = tuple(getattr(snapshot, "accounts", ()) or ())
        if accounts:
            ready = sum(
                1
                for r in accounts
                if not getattr(r, "disabled", False)
                and not (getattr(r, "attention_note", "") or "").strip()
                and (getattr(r, "five_hour_pct", None) or 0.0) < 100.0
                and (getattr(r, "seven_day_pct", None) or 0.0) < 100.0
            )
            parts.append(f"Fleet {ready}/{len(accounts)} ready")
        codex_rows = [
            r
            for r in (getattr(snapshot, "quota_rows", ()) or ())
            if getattr(r, "vendor", "") == VENDOR_CODEX and getattr(r, "slot", 0) < 0
        ]
        act_codex = next((r for r in codex_rows if getattr(r, "is_active", False)), None)
        if act_codex is not None:
            calias = getattr(act_codex, "alias", "") or "codex"
            cwk = getattr(act_codex, "seven_day_pct", None)
            parts.append(f"Codex {calias}: {format_pct(cwk) if cwk is not None else 'ok'}")
        cost = getattr(snapshot, "cost", None)
        if cost is not None and not getattr(cost, "is_partial", True):
            today_usd = float(getattr(getattr(cost, "today", None), "usd", 0.0) or 0.0)
            parts.append(f"Today {format_usd(today_usd)}")
        return " | ".join(parts) if parts else f"{APP_BRAND} running (no active snapshot yet)"

    def poll_telegram_commands(
        self,
        snapshot: Any,
        handlers: Mapping[str, Callable[[str], str]] | None = None,
        *,
        opener: Callable[..., Any] | None = None,
        api_root: str = TELEGRAM_API_ROOT,
    ) -> int:
        """Poll ``getUpdates`` when ``telegram_commands_enabled`` is explicitly ``True``.

        Strict security invariants:
        * Zero I/O unless ``notifications_enabled``, ``telegram_notifications_enabled``,
          AND ``telegram_commands_enabled`` are all ``True``.
        * Rejects any message whose ``chat.id`` does not match ``notify.json``'s ``chat_id``.
        * Never logs or echoes tokens, emails, or transcript text.
        """
        settings = self._current_settings()
        if not (
            bool(settings.get("notifications_enabled", False))
            and bool(settings.get("telegram_notifications_enabled", False))
            and bool(settings.get("telegram_commands_enabled", False))
        ):
            return 0
        credentials, _reason = load_telegram_credentials(self._credentials_path)
        if credentials is None:
            return 0
        url_opener = opener if opener is not None else urllib.request.urlopen
        root = api_root.rstrip("/")
        params: dict[str, Any] = {
            "timeout": 0,
            "limit": 10,
            "allowed_updates": '["message"]',
        }
        if self._tg_update_offset > 0:
            params["offset"] = self._tg_update_offset
        query = urllib.parse.urlencode(params)
        url = f"{root}/bot{credentials.token}/getUpdates?{query}"
        request = urllib.request.Request(url, method="GET")
        try:
            response = url_opener(request, timeout=4.0)
            raw_bytes = response.read()
            closer = getattr(response, "close", None)
            if callable(closer):
                closer()
        except Exception as exc:
            self._log(
                "notify: telegram getUpdates failed "
                f"({type(exc).__name__}: {credentials.redact(str(exc))})"
            )
            return 0
        try:
            payload = json.loads(raw_bytes.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return 0
        if not isinstance(payload, Mapping) or not payload.get("ok"):
            return 0
        results = payload.get("result")
        if not isinstance(results, list) or not results:
            return 0

        dispatch_map = dict(handlers or {})
        reply_sender = TelegramSender(
            credentials,
            opener=opener,
            timeout=6.0,
            log=self._log,
            api_root=root,
        )
        handled = 0
        for upd in results:
            if not isinstance(upd, Mapping):
                continue
            try:
                upd_id = int(upd.get("update_id", 0) or 0)
            except (TypeError, ValueError):
                upd_id = 0
            if upd_id >= self._tg_update_offset:
                self._tg_update_offset = upd_id + 1
            msg = upd.get("message")
            if not isinstance(msg, Mapping):
                continue
            chat = msg.get("chat")
            chat_id = str(chat.get("id", "") if isinstance(chat, Mapping) else "")
            if chat_id != str(credentials.chat_id):
                self._log("notify: ignored telegram message from unauthorized chat")
                continue
            text = str(msg.get("text", "") or "").strip()
            if not text.startswith("/"):
                continue
            parts = text.split(None, 1)
            cmd = parts[0].split("@", 1)[0].lower()
            arg = parts[1].strip() if len(parts) > 1 else ""
            reply_msg = ""
            if cmd in ("/status", "/start"):
                reply_msg = self._format_status_reply(snapshot)
            elif cmd == "/help":
                reply_msg = "Commands: /status · /best · /switch <slot> · /codex <alias>"
            elif cmd == "/best" and callable(dispatch_map.get("best")):
                reply_msg = str(dispatch_map["best"](arg) or "Queued switch to best Claude slot")
            elif cmd == "/switch" and callable(dispatch_map.get("switch")):
                if not arg:
                    reply_msg = "Usage: /switch <slot>"
                else:
                    reply_msg = str(dispatch_map["switch"](arg) or f"Queued switch to slot {arg}")
            elif cmd == "/codex" and callable(dispatch_map.get("codex")):
                if not arg:
                    reply_msg = "Usage: /codex <alias>"
                else:
                    reply_msg = str(dispatch_map["codex"](arg) or f"Queued Codex switch to {arg}")
            else:
                reply_msg = "Unknown command. Try /status, /best, /switch <slot>, /codex <alias>"
            reply_sender.send(
                Event(
                    key="tg:reply",
                    kind="command",
                    severity=SEVERITY_INFO,
                    title=APP_TITLE,
                    message=reply_msg,
                )
            )
            handled += 1
        return handled

    # -- introspection for the menu ---------------------------------------

    def telegram_configured(self) -> bool:
        """Whether ``notify.json`` holds usable credentials right now.

        Read live rather than cached: the Settings item that greys out the
        Telegram toggle must go live the moment ``notify setup`` has run, and
        the answer costs one ``stat`` plus a sub-kilobyte read.
        """
        credentials, _reason = load_telegram_credentials(self._credentials_path)
        return credentials is not None


def build_notifier(
    *,
    settings: Callable[[], Mapping[str, Any]],
    log: Callable[[str], None] = _log_noop,
) -> Notifier:
    """The production notifier: real paths, real senders, daemon dispatch."""
    return Notifier(settings=settings, log=log)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

_USAGE = """usage: python -m cc_usage_widget.notify <command>

  setup --telegram-token-from-env NAME --chat-id N
                 write notify.json (0600) with the bot token read from the
                 NAMED ENVIRONMENT VARIABLE. The token is never taken from
                 the command line, so it cannot reach a shell history or a
                 process listing.
  test           send one macOS notification and, when configured, one
                 Telegram message. Nothing is written.
  status         where the files are, whether they are usable, how many
                 transitions are currently held. Prints no secret.
"""


def _parse_flags(args: Sequence[str]) -> tuple[dict[str, str], str]:
    """``--key value`` pairs. Returns ``(flags, error)``."""
    flags: dict[str, str] = {}
    index = 0
    while index < len(args):
        token = args[index]
        if not token.startswith("--"):
            return flags, f"unexpected argument {token!r}"
        if "=" in token:
            name, value = token[2:].split("=", 1)
            flags[name] = value
            index += 1
            continue
        if index + 1 >= len(args):
            return flags, f"{token} needs a value"
        flags[token[2:]] = args[index + 1]
        index += 2
    return flags, ""


def _cmd_setup(
    args: Sequence[str],
    *,
    credentials_path: Path,
    env: Mapping[str, str],
    write: Callable[[str], Any],
    log: Callable[[str], None],
) -> int:
    flags, error = _parse_flags(args)
    if error:
        write(error + "\n")
        return 2
    if "telegram-token" in flags or "token" in flags:
        write(
            "refusing a token on the command line: it would be visible in the "
            "process list and the shell history. Use "
            "--telegram-token-from-env NAME.\n"
        )
        return 2
    env_name = flags.get("telegram-token-from-env", "TELEGRAM_BOT_TOKEN")
    chat_id = flags.get("chat-id", "").strip()
    if not chat_id:
        write("setup needs --chat-id\n")
        return 2
    token = (env.get(env_name) or "").strip()
    if not token:
        write(f"${env_name} is empty or unset; export it and run setup again\n")
        return 2
    payload = {
        "version": _CREDENTIALS_VERSION,
        "telegram": {"token": token, "chat_id": chat_id},
    }
    if not _atomic_write_json(credentials_path, payload, log=log):
        write(f"could not write {credentials_path}\n")
        return 1
    mode = stat.S_IMODE(os.stat(credentials_path).st_mode)
    write(f"wrote {credentials_path} (mode {mode:04o}) for chat {chat_id}\n")
    write("token read from $" + env_name + "; it is not echoed anywhere\n")
    return 0


def _cmd_test(
    *,
    credentials_path: Path,
    write: Callable[[str], Any],
    log: Callable[[str], None],
    mac_sender: Any | None,
    telegram_sender: Any | None,
) -> int:
    event = Event(
        key="test",
        kind="test",
        severity=SEVERITY_INFO,
        title=APP_TITLE,
        subtitle="test notification",
        message="if you can read this, notifications work",
    )
    mac = mac_sender if mac_sender is not None else MacSender(log=log)
    ok_mac = bool(mac.send(event))
    write(f"macOS: {'sent' if ok_mac else 'FAILED'}\n")
    sender = telegram_sender
    if sender is None:
        credentials, reason = load_telegram_credentials(credentials_path)
        if credentials is None:
            write(f"telegram: skipped ({reason})\n")
            return 0 if ok_mac else 1
        sender = TelegramSender(credentials, log=log)
    ok_telegram = bool(sender.send(event))
    write(f"telegram: {'sent' if ok_telegram else 'FAILED'}\n")
    return 0 if (ok_mac and ok_telegram) else 1


def _cmd_status(
    *,
    credentials_path: Path,
    ledger_path: Path,
    write: Callable[[str], Any],
) -> int:
    credentials, reason = load_telegram_credentials(credentials_path)
    write(f"credentials: {credentials_path}\n")
    write(f"  telegram: {reason}\n")
    if credentials is not None:
        write(f"  chat_id: {credentials.chat_id}\n")
        write("  token: present (never printed)\n")
    write(f"ledger: {ledger_path}\n")
    ledger = _Ledger(ledger_path)
    write(f"  transitions held: {ledger.entry_count()}\n")
    return 0


def main(
    argv: Sequence[str],
    *,
    credentials_path: os.PathLike[str] | str | None = None,
    ledger_path: os.PathLike[str] | str | None = None,
    env: Mapping[str, str] | None = None,
    out: Any = None,
    mac_sender: Any | None = None,
    telegram_sender: Any | None = None,
) -> int:
    """``setup | test | status``. Keyword arguments are test seams only."""
    write = (out or sys.stdout).write
    args = list(argv)
    if not args or args[0] in {"-h", "--help", "help"}:
        write(_USAGE)
        return 0 if args else 2
    credentials = Path(credentials_path) if credentials_path is not None else NOTIFY_CREDENTIALS_PATH
    ledger = Path(ledger_path) if ledger_path is not None else NOTIFY_STATE_PATH
    environ = env if env is not None else os.environ

    def log(message: str) -> None:
        write(message + "\n")

    command = args[0]
    if command == "setup":
        return _cmd_setup(
            args[1:], credentials_path=credentials, env=environ, write=write, log=log
        )
    if command == "test":
        return _cmd_test(
            credentials_path=credentials,
            write=write,
            log=log,
            mac_sender=mac_sender,
            telegram_sender=telegram_sender,
        )
    if command == "status":
        return _cmd_status(credentials_path=credentials, ledger_path=ledger, write=write)
    write(_USAGE)
    return 2


if __name__ == "__main__":  # pragma: no cover - CLI entry
    raise SystemExit(main(sys.argv[1:]))
