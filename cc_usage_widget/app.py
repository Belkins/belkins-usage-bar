"""The menu-bar surface: title rendering, menu construction, and cadence.

This module owns everything the user sees (SPEC 4) and nothing else. It reads
:mod:`cc_usage_widget.contracts` shapes produced by the four seams
(:class:`~cc_usage_widget.contracts.AccountSource`,
:class:`~cc_usage_widget.contracts.TranscriptIndexer`,
:class:`~cc_usage_widget.contracts.RollupStore`,
:class:`~cc_usage_widget.contracts.PricingTable`) and never parses a transcript,
never touches ``claude_swap``, and never reads a file itself.

Threading (SPEC 2.3) - the whole design in five sentences
---------------------------------------------------------

1. ``rumps.Timer`` callbacks run on the **AppKit main thread**, so the only
   timer this module installs is :meth:`CCUsageWidgetApp._on_sync_tick`, a
   ~1 s tick that does one lock-guarded attribute read and, when a new snapshot
   has arrived, rebuilds ``NSMenu``. No I/O, no JSON, no ``claude_swap`` call
   ever runs on that thread.
2. All work - account reads, transcript scans, rollup merges, cost math,
   settings writes - happens on the single :class:`BackgroundWorker` thread,
   which owns the two independent cadences (``ui_interval_seconds`` and
   ``cost_interval_seconds``) and waits on a :class:`queue.Queue` so a menu
   click wakes it immediately instead of polling.
3. The two threads exchange exactly one thing: an immutable
   :class:`UiSnapshot`, published under a lock. Every value inside it is a
   frozen dataclass from ``contracts``, so the main thread cannot observe a
   half-built state.
4. A background *anything* can never kill the loop or the app: every job body is
   wrapped and the whole loop body is wrapped again in ``except BaseException``
   (``except Exception`` was not enough - a helper calling ``sys.exit()`` raises
   ``SystemExit``, which killed the thread outright), the failure is stringified
   into :attr:`UiSnapshot.accounts_error` / :attr:`UiSnapshot.cost_error`, and it
   surfaces as a ``!`` menu line while the loop keeps its schedule. Should the
   thread die anyway, :meth:`CCUsageWidgetApp._supervise_worker` notices on the
   next repaint tick, says so in the menu, and restarts it - a silently frozen
   widget is the one failure mode with no tell.
5. The first index is chunked: while
   :attr:`~cc_usage_widget.contracts.IndexProgress.complete` is False the cost
   job passes a short ``deadline`` to
   :meth:`~cc_usage_widget.contracts.TranscriptIndexer.scan_once` and
   re-schedules itself in a fraction of a second, so the menu stays live and
   cost fills in behind it (SPEC 3.2 "first run").

Honesty rules this module is responsible for (SPEC 4.3)
-------------------------------------------------------

* Every cost figure sits under a header carrying
  :data:`~cc_usage_widget.contracts.NOTIONAL_LABEL` verbatim.
* While the first index is incomplete the three window rows read
  ``indexing...`` plus an ``n/N`` progress line - never a partial dollar total
  that would look real. The title's cost slot degrades to ``$.../d`` for the
  same reason.
* Reset strings are printed exactly as
  :class:`~cc_usage_widget.contracts.AccountRow` carries them; nothing here
  recomputes a reset time.
* A stale usage read (SPEC's ``usageAgeSeconds``) prints its age on the row
  rather than implying live data.
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import inspect
import json
import math
import os
import queue
import re
import shlex
import shutil
import subprocess
import sys

_ORIG_SUBPROCESS_RUN = subprocess.run
import threading
import time
import traceback
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Final, Iterable, Iterator, Mapping, NamedTuple, Sequence

import rumps

from . import contracts as _contracts_mod, fleet, menubar, notify as notify_mod, render, statebackup
from .bridge import ns as _ns
from .contracts import (
    ALERT_ACCOUNT_QUARANTINED,
    ALERT_ALL_EXHAUSTED,
    ALERT_EXTERNAL_SWITCH,
    ALERT_GHOST_FLIP,
    ALERT_NO_TARGET,
    ALERT_UNMANAGED_LOGIN,
    APP_BRAND,
    ATTENTION_PCT,
    CODEX_SCAN_STATE_PATH,
    CODEX_ACCOUNTS_REGISTRY_PATH,
    CODEX_PSEUDO_ACCOUNT_SLOT,
    CODEX_SESSIONS_DIR,
    CODEX_WINDOW_MINUTES_WEEKLY,
    NOTIONAL_LABEL,
    PROJECTS_DIR,
    ROLLUPS_PATH,
    SCAN_STATE_PATH,
    SETTINGS_BOUNDS,
    SETTINGS_CHOICES,
    SETTINGS_DEFAULTS,
    SETTINGS_PATH,
    TITLE_ICON,
    UPDATE_CHECK_FAILURE_TTL_SECONDS,
    UPDATE_CHECK_TTL_SECONDS,
    VENDOR_CLAUDE,
    VENDOR_CODEX,
    AccountRow,
    AccountSource,
    CostBreakdown,
    IndexProgress,
    PricingTable,
    RollupStore,
    TranscriptIndexer,
    TranscriptSource,
    Vendor,
    WindowCost,
    format_pct,
    format_tokens,
    format_usd,
    local_day_key,
    merge_quota_rows,
    normalize_settings,
    spawn_run,
    vendor_label,
)

try:  # single-sourced wording; a broken accounts.py must not stop app.py importing
    from .accounts import (
        ACCOUNTS_UNAVAILABLE,
        account_choice_sentence as _account_choice_sentence,
        account_dialog_off_min_version as _account_dialog_off_min_version,
        account_dialog_off_supported as _accounts_dialog_off_supported,
        claude_code_version_tuple as _claude_code_version_tuple,
        fleet_has_fable_accounts as _fleet_has_fable_accounts,
        row_lacks_fable_quota as _row_lacks_fable_quota,
    )
except Exception:  # pragma: no cover - accounts.py is optional at import time
    ACCOUNTS_UNAVAILABLE = "accounts unavailable"
    _fleet_has_fable_accounts = lambda *_a, **_kw: False  # noqa: E731
    _row_lacks_fable_quota = lambda *_a, **_kw: False  # noqa: E731
    # Without the one gate there is no version we can vouch for: refuse, never
    # fall back to a version typed here (SHOULD 5, 5 Dec 2026).
    _account_choice_sentence = None
    _account_dialog_off_min_version = lambda: None  # noqa: E731
    _accounts_dialog_off_supported = lambda *_a, **_kw: False  # noqa: E731
    _claude_code_version_tuple = lambda *_a, **_kw: None  # noqa: E731

try:  # roadmap 11: a tier LABEL, imported the same optional way
    from .codex_accounts import pricing_tier_note as _pricing_tier_note
except Exception:  # pragma: no cover - codex_accounts is optional at import time

    def _pricing_tier_note(settings: Any = None) -> str:
        """No module, no claim about a tier: the heading keeps its old shape."""
        return ""


try:  # UX-5: the one "best Codex account" ranking, shared with `codex_accounts best`
    from .codex_accounts import best_codex_row, safe_switch_codex_auth
except Exception:  # pragma: no cover - codex_accounts is optional at import time
    best_codex_row = None  # type: ignore[assignment]
    safe_switch_codex_auth = None  # type: ignore[assignment]

_ORIG_BEST_CODEX_ROW = best_codex_row
_ORIG_SAFE_SWITCH_CODEX_AUTH = safe_switch_codex_auth

try:  # Track 1: proactive Codex autoswitch engine, optional at import time
    from .codex_accounts import CodexAutoSwitchState, evaluate_codex_autoswitch
except Exception:  # pragma: no cover - optional before Track 1 merges
    CodexAutoSwitchState = None  # type: ignore[assignment]
    evaluate_codex_autoswitch = None  # type: ignore[assignment]


try:  # CX-5/CX-7b: Codex relogin UX, optional the same way
    from . import codex_login as _codex_login
except Exception:  # pragma: no cover - codex_login is optional at import time
    _codex_login = None  # type: ignore[assignment]


try:  # design 3: native card themes; without them every theme renders as glance
    from . import card_base as _card_base
    from . import themes as _themes
except Exception:  # pragma: no cover - the text layouts need neither
    _card_base = None  # type: ignore[assignment]
    _themes = None  # type: ignore[assignment]


__all__ = [
    "APP_NAME",
    "UiSnapshot",
    "BackgroundWorker",
    "CCUsageWidgetApp",
    "UsageWidgetApp",
    "App",
    "copy_text",
    "build_app",
    "main",
]

APP_NAME = "cc-usage-widget"
"""``rumps.App`` name. Also names the Application Support folder, so keep it
stable across releases."""

# --- cadence constants (the two user-visible intervals live in settings.json) -

SYNC_INTERVAL_SECONDS = 1.0
"""Main-thread repaint tick. Does a lock-guarded flag read and returns; the
menu is only rebuilt when the worker published something new."""

TITLE_FIT_CHECK_SECONDS = 2.0
"""How often the repaint tick asks the window server whether the status item
is drawn (:mod:`menubar`). Two hidden readings in a row switch the title to
compact for the rest of the run (:meth:`CCUsageWidgetApp._check_title_fits`)."""

INDEX_CHUNK_SECONDS = 0.75
"""``scan_once`` deadline while the first index is still incomplete. Short
enough that the worker yields often, long enough to make real progress."""

INDEX_CHUNK_PAUSE_SECONDS = 0.25
"""Gap between first-run index chunks - the "yields between files" of SPEC 3.2
seen from the scheduler's side."""

STEADY_SCAN_DEADLINE_SECONDS = 30.0
"""Safety net for a steady-state scan, whose budget is < 30 ms (SPEC 2.1). It
exists only so a pathological corpus cannot wedge the worker forever."""

AUTOSWITCH_WAKE_FLOOR_SECONDS = 15.0
"""Floor on an engine-only wake-up. The adapter clamps its own tick delay to
the same 15 s, so this only guards against a surprising `next_tick_in()` (a
test double, a future upstream) turning the worker into a spin loop."""

_LIMIT_HIT_REWAKE_S = 300.0
"""While a session stays rate-limited and the accounts source holds the switch
for its followers (usage API 429), the worker wakes the switch again this often
(monotonic). The first wake for a newly limited session is immediate."""

ROLLUP_SAVE_MIN_INTERVAL_SECONDS = 5.0
"""Throttle on ``RollupStore.save()`` during a chunked first index, so a few
thousand files do not mean a few thousand atomic writes."""

MAX_ERROR_CHARS = 140
"""Menu lines are one line. Longer messages are truncated (full traceback goes
to stderr)."""

RECENT_SWITCH_LINES = 5
"""How many recent switch/verdict lines the menu shows. Enough to see a thrash
episode (tonight's was three flips), short enough that the block stays a
footnote under the accounts rather than the menu's centre of gravity."""

RIVAL_RESCAN_SECONDS = 300.0
"""How often the worker re-reads the process table for another switch actor.

Startup-only detection is a lie the moment a `cswap` TUI is opened after the
widget launched (2026-09-01: pid 15206, up since 19:22, invisible). One
``pgrep`` per five minutes is far off SPEC 2.1's per-tick budget - it is not a
per-tick cost at all - and five minutes is short next to how long a rival lives
(hours) but long next to a switch cycle."""

RIVAL_MARKER = "another switch actor:"
"""Prefix of the lines :meth:`BackgroundWorker._rescan_rivals` owns inside
``UiSnapshot.wiring_errors``. The rescan REPLACES every line carrying it, so a
rival that quit stops being reported and one still running is not duplicated;
wiring errors from any other seam are matched by nothing here and survive."""

_ZWSP = "\u200b"
"""Zero-width space. ``rumps`` keys menu items by title and *silently drops* an
item whose title already exists, so duplicate labels get invisible padding
appended rather than disappearing (see :func:`_dedupe_titles`)."""

_LOOKBACK_CHOICES = (7, 14, 30, 60, 90)
_UI_INTERVAL_CHOICES = (30, 60, 120, 300)
_COST_INTERVAL_CHOICES = (60, 300, 600, 1800)
_CODEX_QUOTA_INTERVAL_CHOICES = (60, 120, 300, 600, 1800)
_NOTIFICATION_THRESHOLD_CHOICES = (50, 60, 70, 75, 80, 85, 90, 95, 100)
_UNPRICED_ALERT_CHOICES = (1_000, 5_000, 10_000, 50_000, 100_000)
"""Per-account poll periods offered for the live Codex quota (SPEC-CODEX 6).

Every value is inside ``SETTINGS_BOUNDS["codex_quota_interval_seconds"]``
(60-3600), so no menu click can be clamped into something other than what it
says. The floor protects the endpoint, not the CPU: four accounts at 60 s is
four requests a minute against someone else's service."""

_TITLE_TOGGLES = (
    ("title_show_icon", "Icon"),
    ("title_show_alias", "Account alias"),
    ("title_show_five_hour_pct", "5h percentage"),
    ("title_show_seven_day_pct", "7d weekly percentage"),
    ("title_show_scoped_pct", "Weekly scoped percentage"),
    ("title_show_cost", "Today's cost"),
    ("title_show_tokens", "Today's tokens"),
    # Relabelled with SPEC-CODEX 6: the component now renders the ACTIVE Codex
    # account's figure only (the login ~/.codex holds), never a sum or a pick
    # across the four tracked accounts - so the old "weekly percentage" would
    # have named a number the title no longer shows.
    ("title_show_codex_pct", "Active Codex account %"),
    ("title_show_companion", "Companion Lv & Form"),
    ("title_show_coins", "SparkCoins wallet (🪙)"),
    ("title_show_boss", "Raid Boss HP"),
    ("title_show_fleet", "Fleet headroom (when at limit)"),
    # Design wave 2. The merge NARROWS the title (C⚠ + ⚠ -> one ⚠N); the
    # credit marker is listed only where Codex exists (see `_settings_submenu`).
    ("title_merge_alerts", "Merge alerts into ⚠N"),
    ("title_show_reset_credit", "Reset-credit marker (↺now)"),
    ("title_show_next_unlock", "Next unlock countdown (🔓3h)"),
    ("title_show_antigravity", "Antigravity status (✦G4)"),
    # SPEC-CAPACITY 13.6: the machine's room for another session, after the chip.
    ("title_show_capacity", "Room for another session (+4)"),
)

_HEADER_VIEW_LABELS: dict[str, str] = {
    "standard": "🎛️ Standard (Custom toggles)",
    "full": "📊 Full Detailed (Alias + 5h/7d + Codex + Cost)",
    "companion": "🐾 Companion HUD (Lv + Form + 5h% + Coins)",
    "raid": "⚔️ Boss Raid HUD (Boss HP + Lv + 5h%)",
    "cost": "💰 Cost & Burn ($/d + Tokens + 5h%)",
    "compact": "🤏 Compact (V·C 100/100)",
    "icon_only": "🔩 Icon Only",
}

_HEADER_ICON_LABELS: dict[str, str] = {
    "bolt": "⚡ Belkins Lightning",
    "companion": "🐾 Companion Pixel Sprite (Color)",
    "companion_mono": "🐾 Companion Silhouette (Mono)",
    "bars": "📊 Usage Bars",
    "flame": "🔥 Cyber Flame",
    "cpu": "🎮 Game Crest",
    "crown": "👑 Sovereign Crown",
    "shield": "🛡️ Cyber Shield",
    "sparkles": "✨ Sparkles",
    "arrows": "⇄ Swap Arrows",
    "none": "🚫 No Icon (Text only)",
}

_VENDOR_TITLE_TOGGLES = ("title_show_codex_pct", "title_show_reset_credit")
"""Title toggles that only mean something where a Codex source exists."""

_THEME_MENU_LABEL = "Theme"
"""Settings submenu for ``menu_theme`` (design 3). It replaced design wave 2's
``Classic menu layout`` toggle: Classic is one of its choices."""

_THEME_LABELS: dict[str, str] = (
    dict(_themes.THEME_LABELS)
    if _themes is not None
    else {"glance": "Glance (text)", "classic": "Classic (text)"}
)

_COMPACT_TITLE_LABEL = "Compact (V\u00b7C 100/100)"
"""The Title submenu's name for ``title_compact``.

Names the shape rather than the word "compact": the setting changes what the
menu bar says, and one look at the example answers what it will look like."""

_AUTO_COMPACT_SUFFIX = " — on for now: menu bar full"
"""Appended while :meth:`CCUsageWidgetApp._check_title_fits` has switched the
title to compact without the setting: the unticked item would otherwise
contradict the bar. Ticking it stores the setting; the next start retries the
full title only while it stays unticked."""

_RESTORE_BACKUP_LABEL = "Restore last backup\u2026"
"""The undo for ``Rebuild cost index`` (roadmap item 17). Ellipsis because it
asks before it acts, the same promise the Export items make."""

_TITLE_FLEET_THRESHOLD_DEFAULT = 85.0
"""Fallback for :attr:`UiSnapshot.autoswitch_threshold` — claude-swap's own
documented ``autoswitch.threshold`` default. Used only to bucket accounts into
"room" / "no room"; no percentage is ever derived from it."""

_TITLE_FLEET_BASE_BUDGET = 28
"""Characters the rest of the title may occupy before the fleet suffix starts
shedding parts.

A menu bar that is already full evicts items silently, and this widget is
found by its glyph (README troubleshooting). The suffix therefore pays for any
overshoot: ``· next HH:MM`` goes first (the count is the decision, the time is
the detail), then ``N/M``."""

_TITLE_FLEET_TAIL_BUDGET = len(" · next HH:MM")
"""What the ``· next`` half is allowed to buy back, as a NOMINAL width.

Budgeted against the shape rather than the realised string: with no usable
reset the tail is empty, and charging its real length would drop the count too
— making the title with LESS to say the one that says nothing."""

ALERT_ACCOUNT_CHOICE: Final[str] = str(
    getattr(_contracts_mod, "ALERT_ACCOUNT_CHOICE", "account_choice") or "account_choice"
)
"""A live session is holding on Claude Code's "which account?" prompt (ownership
E3). Read through ``getattr`` so this module imports before ``contracts`` grows
the constant; the fallback spelling is the one that worker publishes. Always a
warn, never crit: nothing is exhausted, a person just has to answer."""

ACCOUNT_CHOICE_LINE: Final[str] = (
    "A session is asking which account to use — send it a message to choose"
)
"""Fixed wording for :data:`ALERT_ACCOUNT_CHOICE` on every surface. Upstream's
line is never echoed: it can name an account or a folder, and neither belongs
in a menu someone may be screen-sharing (:func:`_alert_of` rewrites it)."""

_TITLE_FLEET_ALERT_KINDS = (ALERT_ALL_EXHAUSTED, ALERT_NO_TARGET)
"""Standing verdicts that make the fleet suffix worth its width even below the
threshold: the engine has said it cannot move.

Both are imported names, never literals. ``ALERT_NO_TARGET`` is raised in
``accounts.py`` and matched here; spelling it out in one of the two places
would give the no-target trigger a silently dead branch the moment the other
side spelled it differently — see :data:`ALERT_KINDS`."""

FIVE_HOUR_WINDOW_MINUTES = 300
"""Width of Claude's rolling 5-hour window, in minutes.

Only used to *name* a pseudo-account window through
:func:`~cc_usage_widget.render.window_minutes_label`; nothing schedules on it.
"""

# Worker commands.
_CMD_REFRESH = "refresh"
_CMD_SET_AUTOSWITCH = "set_autoswitch"
_CMD_SET_SETTING = "set_setting"
_CMD_SWITCH_TO = "switch_to"
_CMD_SWITCH_BEST = "switch_best"  # switch-ux
_CMD_ADD_LOGIN = "add_login"  # ALERT_UNMANAGED_LOGIN: `cswap add` the signed-in login
_CMD_REBUILD_INDEX = "rebuild_index"
_CMD_WIRE_SOURCES = "wire_sources"
_CMD_MAP_DIR = "map_dir"  # W3
_CMD_UNMAP_DIR = "unmap_dir"  # W3
_CMD_SET_CODEX_ACCOUNT = "set_codex_account"  # SPEC-CODEX 6
_CMD_EXPORT_HISTORY = "export_history"  # roadmap item 8
_CMD_OPEN_DASHBOARD = "open_dashboard"  # roadmap item 9
_CMD_RESTORE_BACKUP = "restore_backup"  # roadmap item 17

_HISTORY_OFF_NOTE = "history is off - nothing is being recorded"
_HISTORY_EMPTY_NOTE = "nothing recorded yet"
"""What the Cost section says INSTEAD of offering an export.

One string, used by the menu line and by the worker's refusal, so the line the
user reads before clicking and the line they read after cannot disagree."""

_DESKTOP_REVEAL = "reveal"
_DESKTOP_OPEN = "open"
_DESKTOP_REVEAL_SESSION = "reveal_session"
"""A session's folder (SPEC-CAPACITY 18.1): the parked payload is ``(folder, row name)`` so the
reveal's log line can name the session by the name its row shows, never by the folder."""
"""The two desktop hand-offs the worker may ASK for and never perform.

``NSWorkspace`` is AppKit, and AppKit is documented main-thread-only: the fact
that ``selectFile:`` and ``openURL:`` happen to return without crashing from a
background thread is not a promise, it is today's luck (and the reason the
first version of the export shipped calling them from the worker). So the
worker parks ``(action, path)`` and the AppKit thread's own repaint tick makes
the call - the same shape as ``_publish``, which hands a snapshot back rather
than painting from the worker."""

_DESKTOP_TERMINAL = "terminal"  # CX-5: a codex_login .command, opened in Terminal
_CMD_CODEX_LOGIN = "codex_login"  # CX-5: payload = account_id | None
_CMD_SWITCH_CODEX = "switch_codex"  # explicit user-clicked Codex account switch
_CMD_SET_AUTOSWITCH_THRESHOLD = "set_autoswitch_threshold"
_CMD_SET_AUTOSWITCH_STRATEGY = "set_autoswitch_strategy"
_CMD_REFRESH_ANTIGRAVITY = "refresh_antigravity"
# SPEC-CAPACITY 4.10. The person has already confirmed on the AppKit thread; the worker judges
# each identity again and signals. Payloads are identities, never pids alone (trap 2.2):
_CMD_CAPACITY_STOP = "capacity_stop"  # payload: tuple[tuple[int, int], ...] of (pid, start_us)
_CMD_CAPACITY_FORCE_STOP = "capacity_force_stop"  # payload: (pid, start_us)
_CMD_CHECK_UPDATE = "check_update"
_CMD_EXTERNAL_WAKE = "external_wake"
# SPEC-CAPACITY 14.5. The person has already confirmed on the AppKit thread; the worktrees job
# judges each folder again at the move. Payloads are tokens (``worktrees.token_for``), never paths:
_CMD_WORKTREE_TRASH = "worktree_trash"  # payload: worktrees_job.TrashAsk, or tuple[str, ...] of tokens (= 14.5)
_CMD_WORKTREE_PUT_BACK = "worktree_put_back"  # payload: one token
_CMD_WORKTREE_REVEAL = "worktree_reveal"  # payload: one token; the job resolves the folder for Finder
_CMD_WORKTREE_TRASH_STOP = "worktree_trash_stop"  # payload: None; ends a batch after the folder in hand
_WORKTREE_COMMANDS = (_CMD_WORKTREE_TRASH, _CMD_WORKTREE_PUT_BACK, _CMD_WORKTREE_REVEAL, _CMD_WORKTREE_TRASH_STOP)
_CMD_SESSION_END = "session_end"  # payload: (pid, start_us) of one idle session (SPEC-CAPACITY 15.6)
# SPEC-CAPACITY 18.1: show one session's folder. The worker reads the folder again from the
# registry for that pid and process start; the payload never carries a path:
_CMD_SESSION_OPEN_FOLDER = "session_open_folder"  # payload: (pid, start_us, session_id) of one session row
# SPEC-CAPACITY 16.3. The person has already confirmed on the AppKit thread; the worker lists the
# running apps again and acts only on the same app. Payload: (bundle_id, pid, launched_at):
_CMD_APP_QUIT = "app_quit"
_CMD_APP_RESTART = "app_restart"
_CMD_APP_NEWS = "app_news"
"""Internal: a restart's thread hands its ``apps.AppResult`` back to the worker through this
queue, so the worker thread stays the only publisher. Nothing else submits it."""
# SPEC-CAPACITY 19.3: the containers inside the VM, read only when the person opens the page.
_CMD_CONTAINERS_READ = "containers_read"  # payload: None, exactly
_CMD_APP_OPEN = "app_open"  # payload: one bundle id, of an app the published offers name
CONTAINERS_READ_SECONDS = 60.0
"""At most one containers read in this long (SPEC-CAPACITY 19.3): each is a run of the container
tool's own command line, and opening the Memory page twice is not a reason to run it twice."""
TUNING_SAVE_SECONDS = 60.0
"""``tuning.json`` is written at most once in this long (SPEC-CAPACITY 19.2): the counters are
folded on every Capacity pass, every 10 s, and a minute of them is all a crash can cost."""
CODEX_ALIASES_SECONDS = 300.0
"""How long the Codex homes' aliases (``codex_accounts.home_aliases``) and the default login's
time (``codex_accounts.default_login_changed_at``) are kept: they change when a person adds,
renames or switches an account, and reading them walks the registry and its homes. A change the
panel is told of (a ``codex`` or ``settings`` wake, a setting set here) drops them at once
(Y5 of the wave 7 fix round); this is the bound for a change nobody announced."""
_CODEX_ALIAS_WAKES = frozenset({"codex", "settings", "all"})
"""The wake scopes that drop the kept Codex aliases: every ``bswap codex`` change sends ``codex``,
a change of the settings ``settings``, and ``all`` covers both."""
_CONTAINER_KEY = "container_vm"
"""The Capacity group's key of the container VM: the one offer whose app ``app_open`` may open,
as the Memory page draws ``Open`` on that row alone (SPEC-CAPACITY 19.3)."""
_CMD_WORKTREE_NEWS = "worktree_news"
"""Internal: the worktrees job hands a ``worktrees_job.WorktreeNews`` to the worker through this
queue, so the worker thread stays the only publisher (SPEC 14.6). Nothing else submits it."""

def _worktree_token_ok(token: Any) -> bool:
    """Whether *token* has the shape ``worktrees.token_for`` gives, by ``worktrees.TOKEN_RE``:
    one pattern for the engine, the worker and the command line, so they cannot drift apart.
    Imported here and not at the top, as every use of ``worktrees`` in this module is."""
    from .worktrees import TOKEN_RE

    return isinstance(token, str) and TOKEN_RE.fullmatch(token) is not None


def _worktree_tokens(name: str, payload: Any) -> tuple[str, ...] | None:
    """The tokens a worktree command carries, or ``None`` when its payload is not the shape
    promised: for :data:`_CMD_WORKTREE_TRASH` a :class:`worktrees_job.TrashAsk` or a non-empty
    tuple of tokens (:func:`_worktree_trash_ask`), ``None`` and no token for
    :data:`_CMD_WORKTREE_TRASH_STOP`, one token for the other two. A repeated token is acted on
    once: a second move of one folder is not a second person's yes."""
    if name == _CMD_WORKTREE_TRASH_STOP:
        return () if payload is None else None
    if name != _CMD_WORKTREE_TRASH:
        token = payload if _worktree_token_ok(payload) else None
        return None if token is None else (token,)
    ask = _worktree_trash_ask(payload)
    return None if ask is None else ask.tokens


def _worktree_trash_ask(payload: Any) -> Any:
    """The :class:`worktrees_job.TrashAsk` a trash command carries, or ``None``: every token
    must have the shape :func:`worktrees.token_for` gives, and the rest is read by the job's own
    :func:`worktrees_job.trash_ask` (a bare tuple keeps 14.5's rule; ``work`` only for one token;
    tiers it does not know make the whole ask malformed)."""
    from .worktrees_job import TrashAsk, trash_ask

    tokens = payload.tokens if isinstance(payload, TrashAsk) else payload
    if not isinstance(tokens, tuple) or not tokens:
        return None
    if not all(_worktree_token_ok(t) for t in tokens):
        return None
    return trash_ask(payload)

SELF_RESTART_EXIT_STATUS = 75
"""The exit status of a Capacity self-restart (SPEC-CAPACITY 4.9, evidence E16).

The LaunchAgent says ``KeepAlive {SuccessfulExit: false}``: launchd brings the
panel back only after an exit it counts as a failure. The normal quit path
(``shutdown`` -> ``rumps.quit_application`` -> ``NSApplication terminate``)
ends in status 0, which launchd reads as "the user quit it" and leaves down.
So a panel that has grown past ``capacity_self_cap_mb`` runs the same flush as
a Quit and then leaves with this status instead. 75 is ``EX_TEMPFAIL`` in
``sysexits.h``: "try again later", which is what it means here. ``__main__``
reads launchd's ``last exit code`` for this value at start; seeing it there is
how the next process knows a restart has just been spent on this, and holds
its own until it has been up for :data:`SELF_RESTART_MIN_UPTIME_SECONDS`."""

SELF_RESTART_MIN_UPTIME_SECONDS = 6 * 3600.0
"""The loop guard of SPEC-CAPACITY 4.9: the panel restarts itself for its
memory cap at most once in this much uptime.

A process whose predecessor did NOT exit with :data:`SELF_RESTART_EXIT_STATUS`
restarts at its first trip. One whose predecessor did waits until it has been
up this long: a slow leak (hours to the cap) is then recycled every time
with nobody involved, and a fast one - over the cap again within minutes, which
a restart does not cure - is held to four restarts a day and shows a standing
problem line in between. The first design refused every trip after a 75 for the
life of the process; with a leak of tens of megabytes an hour that left every
second trip waiting for a person while the panel went on growing, which is the
failure the self check exists to stop."""

CAPACITY_FIGURES_MAX_AGE_SECONDS = 300.0
"""How long capacity figures may wait for somebody else's repaint.

Every publish rebuilds the whole menu (SPEC-CAPACITY trap 2.8), and on a
working Mac some capacity figure moves on nearly every ten-second pass: in a
five-minute sample on the 48 GB development Mac with about nine sessions open
(4 Dec 2026), 29 of 30 passes changed a rounded figure and one changed the
state. So a pass that changed only figures publishes nothing: it stores them, and they are drawn by the next
publish any job makes. A change of state, an alarm or a lost reading goes out
at once. This is the ceiling for the rest: figures nobody has drawn for this
long are published, so a panel with nothing else to say cannot show an old Mac."""

CAPACITY_SELF_CAP_MARKER = "over its memory cap"
"""Substring every self-check problem line carries, so a test (and a later
rescan) can find the line without matching its figures."""

CAPACITY_STOP_FOLLOW_UP_MARGIN_SECONDS = 0.5
"""How long after ``capacity.STOP_GRACE_SECONDS`` the worker draws again after a
Stop (SPEC-CAPACITY 12.4). The engine calls a stopped process "still running"
once the grace has passed by ITS clock, measured from ``note_stop``; this
second pass is scheduled after the last ``note_stop`` of the command, so the
margin only has to cover the pass itself. Without the second pass the row
would read "stopping…" until the regular interval came round."""

CAPACITY_STOP_NOTE_MARKER = "Could not stop"
"""Every line that tells a person a stop they confirmed was refused or failed
starts with this (SPEC-CAPACITY 12.4), so the next stop command replaces them
and a test can find them without matching their wording."""

CAPACITY_STOP_NOTE_SECONDS = 300.0
SESSION_FOLDER_NOTE_MARKER = "Could not show the folder of"
"""Every line that tells a person a session's folder was not shown starts with this
(SPEC-CAPACITY 18.1): the next Open folder replaces it, and it goes after
:data:`CAPACITY_STOP_NOTE_SECONDS` as a refused Stop's line does."""
"""How long a "Could not stop" line stays in the menu's problem lines. It is
told once and goes: a line about a click from an hour ago is noise."""


def _capacity_identity(item: Any) -> tuple[int, int] | None:
    """``(pid, start_us)`` as two positive ints, or ``None``. A bool is not a pid,
    and a pid alone is not an identity (trap 2.2)."""
    if not isinstance(item, tuple) or len(item) != 2:
        return None
    pid, start_us = item
    if type(pid) is not int or type(start_us) is not int or pid <= 0 or start_us <= 0:
        return None
    return pid, start_us


def _capacity_stop_identities(name: str, payload: Any) -> tuple[tuple[int, int], ...] | None:
    """The identities a stop command carries, or ``None`` when its payload is not the
    shape :data:`_CMD_CAPACITY_STOP` (a non-empty tuple of identities) or
    :data:`_CMD_CAPACITY_FORCE_STOP` (one identity) promises. A repeated identity is
    acted on once: a second SIGTERM to the same root is not a second person's yes."""
    if name == _CMD_CAPACITY_FORCE_STOP:
        one = _capacity_identity(payload)
        return None if one is None else (one,)
    if not isinstance(payload, tuple) or not payload:
        return None
    out: list[tuple[int, int]] = []
    for item in payload:
        ident = _capacity_identity(item)
        if ident is None:
            return None
        if ident not in out:
            out.append(ident)
    return tuple(out)


def _session_end_identity(payload: Any) -> tuple[int, int] | None:
    """The one identity :data:`_CMD_SESSION_END` carries, or ``None``: exactly a pair of
    plain positive ints (a bool is not a pid, a pid alone is not an identity, and a list or
    several pairs are not one session: ending is one session at a time, SPEC-CAPACITY 15.9)."""
    return _capacity_identity(payload)


def _session_open_identity(payload: Any) -> tuple[int, int, str] | None:
    """The one identity :data:`_CMD_SESSION_OPEN_FOLDER` carries, or ``None``: exactly
    ``(pid, start_us, session_id)``, the pair as :func:`_session_end_identity` takes it plus
    the drawn row's session id, a non-empty string. A process start agrees to within two
    seconds, so pid and start alone can match another session's fresh registry row; the id
    ties the click to the one session drawn (review O1). A path, a list, a pid alone, a row
    with no session id or several rows are not one session row."""
    if not isinstance(payload, tuple) or len(payload) != 3:
        return None
    pair = _capacity_identity(payload[:2])
    session_id = payload[2]
    if pair is None or not isinstance(session_id, str) or not session_id.strip():
        return None
    return pair[0], pair[1], session_id


_APPS_HOSTS_DRAW_SECONDS = 60.0
"""How long the session hosts read for drawing the offers are kept (review SHOULD 3): a read
walks every process and often forks ``ps``, and a Capacity pass comes every 10 s."""


def _app_identity(payload: Any) -> tuple[str, int, float] | None:
    """The one identity :data:`_CMD_APP_QUIT` and :data:`_CMD_APP_RESTART` carry, or ``None``:
    exactly ``(bundle_id, pid, launched_at)`` with a bundle id of the shape bundle ids have, a
    plain int pid above 1 and a positive, finite launch time. A pid alone, a bool, a list or
    several apps are not one app: Quit and Restart are one app at a time (SPEC-CAPACITY 16.4).
    The engine's own parse (:func:`apps.as_identity`), so the worker, the engine and the
    opener hold one rule and cannot drift apart."""
    from . import apps

    return apps.as_identity(payload)


def _import_optional(name: str) -> Any:
    """The wave-7 module *name* of this package (``mcp``, ``tuning``, ``containers``,
    ``codex_sessions``, ``codex_accounts``), or ``None`` when it is not installed: a missing module
    is a missing feature, and the worker publishes nothing for it (SPEC-CAPACITY 19.8)."""
    # One literal import per name, so the import scan of tests/test_ops.py reads each of them.
    try:
        if name == "mcp":
            from . import mcp as module
        elif name == "tuning":
            from . import tuning as module
        elif name == "containers":
            from . import containers as module
        elif name == "codex_sessions":
            from . import codex_sessions as module
        elif name == "codex_accounts":
            from . import codex_accounts as module
        else:
            return None
    except ImportError:
        return None
    return module


def _containers_payload_ok(payload: Any) -> bool:
    """:data:`_CMD_CONTAINERS_READ` carries nothing: any payload is a malformed command."""
    return payload is None


def _app_open_bundle(payload: Any) -> str | None:
    """The bundle id :data:`_CMD_APP_OPEN` carries, or ``None``: exactly one ``str`` of the shape
    bundle ids have (:func:`apps.valid_bundle_id`), never a path, a pid or a tuple."""
    from . import apps

    if type(payload) is not str or not apps.valid_bundle_id(payload):
        return None
    return payload


def _mcp_key(cost: Any) -> tuple[Any, ...] | None:
    """What the Memory page draws of the MCP cost that is not a memory figure: the sentence's
    counts, and per kind its label, sessions, processes and calls. A footprint moves a few MB
    on most passes and rides with the next publish, as Capacity's own figures do (trap 2.8)."""
    if cost is None:
        return None
    return (
        getattr(cost, "sessions", None),
        tuple(
            (str(getattr(k, "label", "")), getattr(k, "sessions", None), getattr(k, "procs", None),
             getattr(k, "called_sessions", None), getattr(k, "calls", None), str(getattr(k, "tip", "")))
            for k in tuple(getattr(cost, "kinds", ()) or ())
        ),
    )


def _tuning_key(report: Any) -> tuple[Any, ...] | None:
    """What a surface draws of the tuning report: its findings, word for word, and how many
    days it rests on. The day counters move on every pass and ride with the next publish."""
    if report is None:
        return None
    return (
        len(tuple(getattr(report, "days", ()) or ())),
        tuple((str(getattr(f, "key", "")), str(getattr(f, "text", "")), str(getattr(f, "tip", "")))
              for f in tuple(getattr(report, "findings", ()) or ())),
    )


def _apps_key(offers: Iterable[Any]) -> tuple[Any, ...]:
    """What the Memory page shows of the offers that is not a figure: which row, which app,
    whether Quit and Restart are offered and why not. The footprint and the six-hour line are
    left out: they move every minute and ride with the next publish (trap 2.8)."""
    return tuple(
        (getattr(o, "key", ""), getattr(o, "title", ""), getattr(o, "pid", 0), bool(getattr(o, "can_quit", False)),
         bool(getattr(o, "can_restart", False)), getattr(o, "note", ""))
        for o in offers
    )


def _vendor_texts(lines: Any) -> tuple[Any, ...]:
    """What the vendor lines draw: each line's text and tip, and the text and tip of each proven
    Codex session under it (SPEC-CAPACITY 19.4), so a line whose rows changed is not kept."""
    return tuple(
        (str(getattr(line, "text", "")), str(getattr(line, "tip", "")),
         tuple((str(getattr(row, "text", "")), str(getattr(row, "tip", "")))
               for row in tuple(getattr(line, "rows", ()) or ())))
        for line in tuple(lines or ())
    )


def _capacity_key(snap: Any, name: str) -> Any:
    """``snap.urgent_key()`` or ``snap.display_key()``; ``None`` for no snapshot.
    An object that has no such key compares by identity, so every change of
    it counts: a stand-in can only make the worker publish more, never less."""
    if snap is None:
        return None
    key = getattr(snap, name, None)
    return key() if callable(key) else id(snap)


def _log(message: str) -> None:
    """Timestamped stderr line. The widget runs in the foreground for v1, so
    stderr is the log."""
    sys.stderr.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] cc-usage-widget: {message}\n")
    sys.stderr.flush()


_NO_REVEAL_ENV = "CC_USAGE_WIDGET_NO_REVEAL"
"""Set (to anything) to make every Finder reveal a no-op. The test modules set
it at import: the claude-swap venv HAS PyObjC, so a "test runner has no AppKit"
assumption was false and export tests opened real Finder windows on the
desktop (peer report, 2026-09-10 12:20)."""


def _reveal_label(path: Any) -> str:
    """What a reveal's log line calls *path* when its caller gave no label: the item's own
    short name (:func:`capacity.place_for`), never the path above it."""
    from .capacity import place_for

    try:
        return place_for(str(path)) if path else "an item"
    except Exception:
        return "an item"


def _reveal_in_finder(path: Any, label: str = "") -> bool:
    """Ask Finder to select *path*. Best effort, never fatal, never raises.

    The log lines name *label* (a session's row name, a file's own name), never *path*: a
    folder's path can carry a client's or a person's name (SPEC-CAPACITY 18.1). With no
    label the item's own short name is used (:func:`_reveal_label`).

    **AppKit thread only.** ``NSWorkspace`` is AppKit and AppKit is documented
    main-thread-only; that ``selectFile:`` happens to return without crashing
    from a background thread is today's luck, not a contract, and it is exactly
    what the first version of the export did. A worker that wants a reveal
    parks it with :meth:`BackgroundWorker._ask_desktop` and the repaint tick
    calls this (see :data:`_DESKTOP_REVEAL`); the only other callers are the
    Settings menu callbacks, which are already on that thread.

    Returns True only when the hand-off was made; False when suppressed
    (:data:`_NO_REVEAL_ENV`) or when AppKit is absent or refused, which is
    logged and otherwise ignored.
    """
    name = " ".join(str(label or "").split())[:80] or _reveal_label(path)
    if os.environ.get(_NO_REVEAL_ENV):
        _log(f"reveal suppressed ({_NO_REVEAL_ENV}): {name}")
        return False
    try:
        import AppKit

        AppKit.NSWorkspace.sharedWorkspace().selectFile_inFileViewerRootedAtPath_(
            str(path), str(getattr(path, "parent", path))
        )
        _log(f"revealed {name}")
        return True
    except Exception as exc:
        # The type alone: an AppKit error's text can carry the path.
        _log(f"could not reveal {name}: {type(exc).__name__}")
        return False


def _pick_folder() -> str | None:
    """The system's folder picker (``NSOpenPanel``, folders only, one), run modally.
    **AppKit thread only.** The chosen folder's path, or ``None`` when the person cancels,
    when AppKit is absent or refuses, and always under :data:`_NO_REVEAL_ENV`: a test run
    never opens a panel on the desktop. Never raises; its log lines carry no path."""
    if os.environ.get(_NO_REVEAL_ENV):
        _log(f"folder picker suppressed ({_NO_REVEAL_ENV})")
        return None
    try:
        import AppKit

        panel = AppKit.NSOpenPanel.openPanel()
        panel.setCanChooseFiles_(False)
        panel.setCanChooseDirectories_(True)
        panel.setAllowsMultipleSelection_(False)
        panel.setPrompt_("Choose")
        panel.setMessage_("Choose the folder the worktree search starts from")
        if int(panel.runModal()) != int(AppKit.NSModalResponseOK):
            return None
        urls = panel.URLs()
        if not urls:
            return None
        return str(urls[0].path())
    except Exception as exc:
        _log(f"folder picker failed: {type(exc).__name__}")
        return None


def _open_in_browser(path: Any) -> bool:
    """Ask the default handler to open *path*. Best effort, never raises.

    The sibling of :func:`_reveal_in_finder`, deliberately built to the same
    shape and behind the SAME :data:`_NO_REVEAL_ENV` guard: both hand a local
    file to the desktop, and a test run must open neither a Finder window nor a
    browser tab. One env var covers both because "do not touch this desktop" is
    one intention, and a second switch is a second thing to forget (the export
    tests opened real Finder windows on 2026-09-10 for exactly that reason).

    **AppKit thread only**, for the same reason and with the same seam:
    ``openURL:`` is an ``NSWorkspace`` message, so the worker that rendered the
    page parks ``(open, path)`` with :meth:`BackgroundWorker._ask_desktop` and
    the repaint tick performs it (:data:`_DESKTOP_OPEN`). Calling it from the
    worker looks identical to working - a browser tab does open - which is why
    the rule is written down here rather than left to the crash that never
    comes. Returns True only when the hand-off was accepted.
    """
    if os.environ.get(_NO_REVEAL_ENV):
        _log(f"open suppressed ({_NO_REVEAL_ENV}): {path}")
        return False
    try:
        import AppKit

        url = AppKit.NSURL.fileURLWithPath_(str(path))
        opened = bool(AppKit.NSWorkspace.sharedWorkspace().openURL_(url))
    except Exception as exc:
        _log(f"could not open {path}: {exc!r}")
        return False
    if not opened:
        _log(f"could not open {path}: no handler accepted it")
    return opened


def _open_web_url(url: str) -> bool:
    """Open an ``http(s)`` URL in the default browser (a theme's link action).

    **AppKit thread only**, behind the same :data:`_NO_REVEAL_ENV` guard as
    :func:`_open_in_browser`; any other scheme is refused, so a theme cannot
    turn a string into a file or app launch. Returns True when handed off.
    """
    text = str(url or "")
    if not re.match(r"^https?://[^\s]+$", text):
        _log(f"open refused: not an http(s) URL: {text[:80]!r}")
        return False
    if os.environ.get(_NO_REVEAL_ENV):
        _log(f"open suppressed ({_NO_REVEAL_ENV}): {text}")
        return False
    try:
        import AppKit

        return bool(AppKit.NSWorkspace.sharedWorkspace().openURL_(AppKit.NSURL.URLWithString_(text)))
    except Exception as exc:
        _log(f"could not open {text}: {exc!r}")
        return False


def copy_text(text: str) -> bool:
    """Copy *text* to the macOS clipboard on an explicit user click.

    Guarded by :data:`_NO_REVEAL_ENV` so tests never touch the macOS clipboard.
    Never logs *text* and never raises. Returns True only when placed on the
    clipboard.
    """
    payload = str(text or "")
    if not payload:
        return False
    if os.environ.get(_NO_REVEAL_ENV):
        _log(f"clipboard copy suppressed ({_NO_REVEAL_ENV})")
        return False
    try:
        if subprocess.run is not _ORIG_SUBPROCESS_RUN:
            proc = subprocess.run(
                ["pbcopy"],
                input=payload.encode("utf-8"),
                capture_output=True,
                timeout=2.0,
                check=False,
            )
        else:
            proc = spawn_run(
                ["pbcopy"],
                input_bytes=payload.encode("utf-8"),
                timeout=2.0,
                check=False,
            )
        if proc.returncode == 0:
            return True
    except Exception as exc:
        _log(f"pbcopy failed: {type(exc).__name__}")
    try:
        import AppKit

        pb = AppKit.NSPasteboard.generalPasteboard()
        pb.clearContents()
        return bool(pb.setString_forType_(payload, AppKit.NSPasteboardTypeString))
    except Exception as exc:
        _log(f"clipboard copy failed: {type(exc).__name__}")
        return False


def _open_antigravity_app() -> bool:
    """Open the Antigravity desktop app via fork-free ``open``.

    Guarded by :data:`_NO_REVEAL_ENV` so tests never launch desktop apps.
    Tries ``/Applications/Antigravity.app`` first and falls back to
    ``open -a Antigravity``. Never raises.
    """
    if os.environ.get(_NO_REVEAL_ENV):
        _log(f"open Antigravity suppressed ({_NO_REVEAL_ENV})")
        return False
    app_bundle = Path("/Applications/Antigravity.app")
    cmds: list[list[str]] = []
    if app_bundle.exists():
        cmds.append(["open", str(app_bundle)])
    cmds.append(["open", "-a", "Antigravity"])
    for cmd in cmds:
        try:
            proc = spawn_run(cmd, timeout=3.0, check=False)
            if proc.returncode == 0:
                return True
        except Exception as exc:
            _log(f"open Antigravity failed: {type(exc).__name__}")
    return False


def _open_activity_monitor() -> bool:
    """Open Activity Monitor (Capacity's "who holds the memory" link).

    Built to :func:`_open_antigravity_app`'s shape and behind the same
    :data:`_NO_REVEAL_ENV` guard, so a test run never launches an app. Opened
    by bundle id through fork-free ``open``: the app has lived in
    ``/System/Applications/Utilities`` since macOS 10.15 and in
    ``/Applications/Utilities`` before, and the id is the same in both. Never
    raises.
    """
    if os.environ.get(_NO_REVEAL_ENV):
        _log(f"open Activity Monitor suppressed ({_NO_REVEAL_ENV})")
        return False
    try:
        proc = spawn_run(["open", "-b", "com.apple.ActivityMonitor"], timeout=3.0, check=False)
        return proc.returncode == 0
    except Exception as exc:
        _log(f"open Activity Monitor failed: {type(exc).__name__}")
        return False


def _open_activity_monitor_async() -> None:
    """:func:`_open_activity_monitor` off the AppKit thread (``open`` can take a
    second), inline under :data:`_NO_REVEAL_ENV` so tests see the call return."""
    if os.environ.get(_NO_REVEAL_ENV):
        _open_activity_monitor()
        return
    threading.Thread(target=_open_activity_monitor, name="cc-usage-open-activity", daemon=True).start()


def _resolve_bswap_update_cmd() -> list[str]:
    """Return the argv to run ``bswap update`` with clean fallbacks."""
    bswap_bin = Path.home() / ".local" / "bin" / "bswap"
    if bswap_bin.is_file():
        return [str(bswap_bin), "update"]
    which_bswap = shutil.which("bswap")
    if which_bswap:
        return [which_bswap, "update"]
    return [sys.executable, "-m", "cc_usage_widget.bswap_cli", "update"]


def _extended_launchd_path(base_path: str | None = None) -> str:
    """Return a PATH containing user/Homebrew tool directories for launchd subprocesses."""
    raw = os.environ.get("PATH", "") if base_path is None else base_path
    parts = [p for p in raw.split(os.pathsep) if p]
    home = Path.home()
    extras = (
        str(home / ".local" / "bin"),
        "/opt/homebrew/bin",
        "/usr/local/bin",
        str(home / ".cargo" / "bin"),
    )
    for entry in extras:
        if entry not in parts:
            parts.append(entry)
    return os.pathsep.join(parts)


def _update_log_path() -> Path:
    """Return the widget log file path under ``contracts.WIDGET_HOME``."""
    return Path(_contracts_mod.WIDGET_HOME) / "logs" / "widget.log"


def _launch_update_app() -> bool:
    """Spawn ``bswap update`` with launchd-safe PATH and output logged to ``logs/widget.log``."""
    if os.environ.get(_NO_REVEAL_ENV):
        _log(f"update_app suppressed ({_NO_REVEAL_ENV})")
        return False
    cmd = _resolve_bswap_update_cmd()
    env = dict(os.environ)
    env["PATH"] = _extended_launchd_path(env.get("PATH", ""))
    log_handle: Any = None
    try:
        try:
            log_path = _update_log_path()
            log_path.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(log_path.parent, 0o700)
            except OSError:
                pass
            fd = os.open(
                str(log_path),
                os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0),
                0o600,
            )
            log_handle = os.fdopen(fd, "ab")
            stamp = time.strftime("%Y-%m-%d %H:%M:%S")
            log_handle.write(f"[{stamp}] cc-usage-widget: update_app spawning {' '.join(cmd)}\n".encode("utf-8"))
            log_handle.flush()
        except OSError:
            log_handle = None
        out_stream = log_handle if log_handle is not None else subprocess.DEVNULL
        subprocess.Popen(
            cmd,
            stdout=out_stream,
            stderr=out_stream,
            env=env,
            start_new_session=True,
        )
        return True
    except OSError as exc:
        _log(f"update_app failed: {exc!r}")
        return False
    finally:
        if log_handle is not None:
            try:
                log_handle.close()
            except OSError:
                pass


def _has_claude_swap_signin() -> bool:
    """Return True when ``claude_swap.signin`` (claude-swap >= 1.3) is available."""
    if "claude_swap.signin" in sys.modules:
        return sys.modules["claude_swap.signin"] is not None
    if "claude_swap" in sys.modules and sys.modules["claude_swap"] is None:
        return False
    try:
        return importlib.util.find_spec("claude_swap.signin") is not None
    except Exception:
        return False


def _build_claude_relogin_script(
    *,
    slot: int | str | None = None,
    has_signin: bool | None = None,
) -> str:
    """Build the zsh ``.command`` script for ``ThemeActions.claude_relogin``.

    Prefers non-disruptive scratch sign-in ``bswap login [slot]`` when
    ``claude_swap.signin`` is available (``claude-swap >= 1.3``), preserving
    the ``claude login`` + ``bswap add`` fallback on ``< 1.3``.

    Picks ONE CLI binary via ``if [ -x ... ]`` (never chaining retries on cancel),
    notifies the live panel via :func:`cc_usage_widget.wake.notify_widget_wake`,
    and self-deletes (``rm -f -- "$0"``) on clean finish.
    """
    use_signin = _has_claude_swap_signin() if has_signin is None else bool(has_signin)
    slot_arg = ""
    if slot is not None:
        raw_slot = str(slot).strip()
        if raw_slot.isdigit() and int(raw_slot) > 0:
            slot_arg = f" {int(raw_slot)}"
    py_q = shlex.quote(sys.executable)
    pkg_root = shlex.quote(str(Path(__file__).resolve().parent.parent))
    home_q = shlex.quote(str(Path(_contracts_mod.WIDGET_HOME)))
    wake_cmd = (
        f'PYTHONPATH={pkg_root} CC_USAGE_WIDGET_HOME={home_q} {py_q} -c '
        '"from cc_usage_widget.wake import notify_widget_wake; '
        'notify_widget_wake([\'accounts\'])" >/dev/null 2>&1 || true'
    )
    resolve_bin = (
        'BSWAP_BIN=""\n'
        'if [ -x "$HOME/.local/bin/bswap" ]; then\n'
        '  BSWAP_BIN="$HOME/.local/bin/bswap"\n'
        'elif command -v bswap >/dev/null 2>&1; then\n'
        '  BSWAP_BIN="$(command -v bswap)"\n'
        'elif command -v cswap >/dev/null 2>&1; then\n'
        '  BSWAP_BIN="$(command -v cswap)"\n'
        'fi\n'
    )
    if use_signin:
        cmd_label = f"bswap login{slot_arg}"
        return (
            "#!/bin/zsh\n"
            "clear\n"
            f"echo '=== {APP_BRAND} · Non-Disruptive Claude Login ==='\n"
            f"echo 'Signing in via scratch profile ({cmd_label}) — active session stays intact...'\n"
            f"{resolve_bin}"
            "rc=1\n"
            'if [ -n "$BSWAP_BIN" ]; then\n'
            f'  "$BSWAP_BIN" login{slot_arg}\n'
            "  rc=$?\n"
            "else\n"
            "  echo 'Could not find bswap or cswap on PATH.'\n"
            "fi\n"
            f"{wake_cmd}\n"
            "echo ''\n"
            'if [ "$rc" -eq 0 ]; then\n'
            "  echo '✓ Done! You can close this window.'\n"
            '  rm -f -- "$0"\n'
            "else\n"
            "  echo 'Login did not complete cleanly (exit code '\"$rc\"').'\n"
            "fi\n"
        )
    return (
        "#!/bin/zsh\n"
        "clear\n"
        f"echo '=== {APP_BRAND} · Claude Account Login & Pool Sync ==='\n"
        "echo '1. Signing in with Claude Code (claude login)...'\n"
        "claude login\n"
        "rc=$?\n"
        "echo ''\n"
        'if [ "$rc" -eq 0 ]; then\n'
        f"  echo '2. Adding / refreshing slot in {APP_BRAND} (bswap add)...'\n"
        f"{resolve_bin}"
        '  if [ -n "$BSWAP_BIN" ]; then\n'
        '    "$BSWAP_BIN" add\n'
        "    rc=$?\n"
        "  else\n"
        "    echo 'Could not find bswap or cswap on PATH.'\n"
        "    rc=1\n"
        "  fi\n"
        "fi\n"
        f"{wake_cmd}\n"
        "echo ''\n"
        'if [ "$rc" -eq 0 ]; then\n'
        "  echo '✓ Done! You can close this window.'\n"
        '  rm -f -- "$0"\n'
        "else\n"
        "  echo 'Login did not complete cleanly (exit code '\"$rc\"').'\n"
        "fi\n"
    )


def _write_claude_relogin_command(
    script: str,
    *,
    widget_home: Path | None = None,
) -> Path:
    """Create ``belkins_claude_relogin.command`` safely under ``WIDGET_HOME`` at mode ``0o700``.

    Uses ``O_WRONLY | O_CREAT | O_EXCL`` (with ``O_NOFOLLOW`` when available) so
    a pre-planted symlink or world-readable file can never be followed or reused.
    """
    cmd_dir = Path(widget_home) if widget_home is not None else Path(_contracts_mod.WIDGET_HOME)
    cmd_dir.mkdir(parents=True, exist_ok=True)
    primary = cmd_dir / "belkins_claude_relogin.command"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        os.unlink(primary)
    except FileNotFoundError:
        pass
    except OSError:
        pass
    target = primary
    try:
        fd = os.open(str(target), flags, 0o700)
    except FileExistsError:
        target = cmd_dir / f"belkins_claude_relogin_{os.getpid()}_{time.time_ns()}.command"
        fd = os.open(str(target), flags, 0o700)
    try:
        try:
            os.fchmod(fd, 0o700)
        except OSError:
            pass
        with os.fdopen(fd, "wb") as handle:
            fd = -1
            handle.write(script.encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
    finally:
        if fd >= 0:
            os.close(fd)
    try:
        os.chmod(target, 0o700)
    except OSError:
        pass
    return target


def _confirm(title: str, message: str, ok: str = "OK") -> bool:
    """Modal yes/no in front of a destructive action. ``False`` = do nothing.

    Suppressed - and answered "no" - under :data:`_NO_REVEAL_ENV`, for exactly
    the reason Finder is: the claude-swap venv HAS AppKit, so a test that
    reached this would put a real modal on the user's screen and block the run
    until somebody clicked it. "No" is the only safe answer to a question
    nobody was shown, and the seam a test should use is
    ``CCUsageWidgetApp(confirm=...)`` rather than this fallback.
    """
    if os.environ.get(_NO_REVEAL_ENV):
        _log(f"confirmation suppressed ({_NO_REVEAL_ENV}): {title}")
        return False
    try:
        return bool(rumps.alert(title=title, message=message, ok=ok, cancel="Cancel"))
    except Exception as exc:
        _log(f"confirmation failed: {exc!r}")
        return False


_SEEN_FAILURES: dict[tuple[str, str, str], int] = {}
"""How many times each failure signature has been described, keyed by
``(scope, exception type, message)``. At most :data:`_SEEN_FAILURES_MAX` entries, the
oldest dropped first (SPEC-CAPACITY 19.5): a message that carries a changing figure is a
new key each time, and a panel that runs for weeks must not keep every one of them."""

_SEEN_FAILURES_MAX = 256

_SEEN_FAILURES_LOCK = threading.Lock()


def _short_failure(exc: BaseException) -> str:
    """``KeyError at capacity.py:412``: the type and the innermost frame, nothing else.

    For jobs that read other people's processes (Capacity). :func:`_describe`
    logs the message and the full traceback, and an exception raised while an
    argv or a working directory was in hand can carry either in its message;
    SPEC-CAPACITY trap 2.9 says neither may reach a log line. The file name and
    line are enough to find the bug.
    """
    tb = exc.__traceback__
    while tb is not None and tb.tb_next is not None:
        tb = tb.tb_next
    where = f" at {os.path.basename(tb.tb_frame.f_code.co_filename)}:{tb.tb_lineno}" if tb is not None else ""
    return f"{type(exc).__name__}{where}"


def _dispatch_to_main(work: Callable[[], None]) -> None:
    """Run *work* on the AppKit main thread's queue (the fast-repaint route).

    :meth:`CCUsageWidgetApp.shutdown` creates a ``rumps.Timer`` and stops the
    sync timer: both must happen on the thread that owns the run loop, and the
    Capacity self-restart is asked for from the worker."""
    from Foundation import NSOperationQueue

    NSOperationQueue.mainQueue().addOperationWithBlock_(work)


def _describe(exc: BaseException, scope: str = "") -> str:
    """One-line description of *exc* for a menu row; full traceback to stderr.

    The traceback is written **once per distinct failure**, and the one-line
    recurrence notice only at 2, 4, 8, 16... A persistent cause - ``claude_swap``
    raising on every 60 s refresh, an unreadable transcript root on every 300 s
    scan - would otherwise emit ~1,700 identical multi-line tracebacks a day,
    which buries every other line in the foreground and is unbounded, unrotated
    file growth under the LaunchAgent this widget is headed for (SPEC 5), from a
    widget whose whole premise is a <0.3% idle footprint.

    *scope* names the job, so :func:`_forget_failures` can clear one job's
    signatures when *that* job next succeeds and a failure recurring after a
    recovery is loud again - without one job's success un-muting another's
    still-broken cause.
    """
    text = f"{type(exc).__name__}: {exc}".replace("\n", " ")
    key = (scope, type(exc).__name__, str(exc))
    with _SEEN_FAILURES_LOCK:
        count = _SEEN_FAILURES.get(key, 0) + 1
        _SEEN_FAILURES[key] = count
        while len(_SEEN_FAILURES) > _SEEN_FAILURES_MAX:
            # Dicts keep insertion order: the first key is the oldest signature.
            del _SEEN_FAILURES[next(iter(_SEEN_FAILURES))]
    if count == 1:
        _log("".join(traceback.format_exception(exc)).rstrip())
    elif count & (count - 1) == 0:  # 2, 4, 8, 16, ...
        _log(f"{text}  (repeated {count}x; traceback logged once)")
    return text if len(text) <= MAX_ERROR_CHARS else text[: MAX_ERROR_CHARS - 1] + "…"


def _forget_failures(scope: str | None = None) -> None:
    """Forget remembered signatures for *scope* (all of them when ``None``)."""
    with _SEEN_FAILURES_LOCK:
        if scope is None:
            _SEEN_FAILURES.clear()
            return
        for key in [key for key in _SEEN_FAILURES if key[0] == scope]:
            del _SEEN_FAILURES[key]


# ---------------------------------------------------------------------------
# The published snapshot
# ---------------------------------------------------------------------------


def _slot_strings_of(source: Any, method: str) -> dict[int, str]:
    """``{slot: text}`` from an optional ``source.<method>()`` accessor.

    Used for ``sentinels()`` (claude-swap's derived-usage prose) and
    ``sentinel_kinds()`` (the stable key behind it). A test double may not
    offer the method, and an adapter failure must never take the menu down, so
    both degrade to "nothing to show".
    """
    getter = getattr(source, method, None)
    if not callable(getter):
        return {}
    try:
        values = getter()
    except Exception:
        return {}
    out: dict[int, str] = {}
    if isinstance(values, dict):
        for slot, text in values.items():
            try:
                if text:
                    out[int(slot)] = str(text)
            except (TypeError, ValueError):
                continue
    return out


def _account_notes_of(source: Any) -> dict[int, str]:
    """``{slot: note}`` derived-usage prose from the accounts adapter."""
    return _slot_strings_of(source, "sentinels")


def _account_note_kinds_of(source: Any) -> dict[int, str]:
    """``{slot: kind}`` — the stable sentinel key behind each note."""
    return _slot_strings_of(source, "sentinel_kinds")


def _recent_events_of(source: Any) -> tuple[str, ...]:
    """The adapter's recent autoswitch/switch lines, newest last."""
    getter = getattr(source, "recent_events", None)
    if not callable(getter):
        return ()
    try:
        lines = getter()
    except Exception:
        return ()
    try:
        return tuple(str(line) for line in lines if line)
    except TypeError:
        return ()


def _switch_note_of(source: Any) -> str | None:
    """The adapter's ``last switch …`` line, if the state file carries one."""
    getter = getattr(source, "switch_note", None)
    if not callable(getter):
        return None
    try:
        note = getter()
    except Exception:
        return None
    return str(note) if note else None


def _account_choice_of(source: Any) -> Any | None:
    """The adapter's structured account-choice verdict (``slot``, ``count``,
    ``episode``), or ``None`` when it has none or offers no such method."""
    getter = getattr(source, "account_choice_state", None)
    if not callable(getter):
        return None
    try:
        choice = getter()
    except Exception:
        return None
    count = getattr(choice, "count", None)
    episode = getattr(choice, "episode", None)
    if (
        isinstance(count, int)
        and not isinstance(count, bool)
        and count > 0
        and isinstance(episode, int)
        and not isinstance(episode, bool)
    ):
        return choice
    return None


def _alert_of(source: Any) -> tuple[str, str] | None:
    """The adapter's standing autoswitch verdict as ``(kind, line)``, if any."""
    getter = getattr(source, "current_alert", None)
    if not callable(getter):
        return None
    try:
        alert = getter()
    except Exception:
        return None
    if isinstance(alert, tuple) and len(alert) == 2:
        kind = str(alert[0])
        if kind == ALERT_ACCOUNT_CHOICE:
            choice = _account_choice_of(source)
            if choice is not None and _account_choice_sentence is not None:
                # Structured verdict: formatted once from (count, slot), never
                # parsed back out of a sentence (SHOULD 7, 5 Dec 2026).
                return (kind, _account_choice_sentence(choice.count, choice.slot))
            # An adapter without the structured verdict: its text is sanitised
            # (count and a #N only), never echoed.
            slot_fn = getattr(source, "account_choice_slot", None)
            slot: int | None = None
            if callable(slot_fn):
                try:
                    raw_slot = slot_fn()
                    if isinstance(raw_slot, int) and not isinstance(raw_slot, bool) and raw_slot > 0:
                        slot = raw_slot
                except Exception:
                    slot = None
            # Rewritten here, once, so no email or path can reach any surface while
            # keeping consecutive switch episodes distinct for notification dedup.
            return (kind, _account_choice_text(alert[1], slot=slot))
        return (kind, str(alert[1]))
    return None


def _unmanaged_login_of(source: Any) -> str | None:
    """The adapter's signed-in-but-not-pooled login label, if any."""
    getter = getattr(source, "unmanaged_login", None)
    if not callable(getter):
        return None
    try:
        login = getter()
    except Exception:
        return None
    return str(login) if login else None


def _autoswitch_threshold_of(source: Any) -> float | None:  # W4
    """The adapter's CACHED ``autoswitch.threshold``, or ``None``.

    Deliberately the cached reading and not ``source.autoswitch_threshold()``:
    that call does an ungated ``load_policy`` (a JSON read of the backup dir)
    every time, and this runs on every accounts tick — SPEC 2.1 allows no
    per-tick unconditional file read. The cache is filled from the same policy
    object the engine is constructed from, behind the same mtime gate, so it
    cannot disagree with the engine it is meant to agree with.
    """
    getter = getattr(source, "cached_autoswitch_threshold", None)
    if not callable(getter):
        return None
    try:
        value = getter()
    except Exception:
        return None
    return float(value) if isinstance(value, (int, float)) else None


def _autoswitch_models_of(source: Any) -> tuple[str, ...]:  # UX-1b
    """The adapter's CACHED ``autoswitch.models``, or ``()``.

    Sibling of :func:`_autoswitch_threshold_of` and cached for the same reason
    (no per-tick policy read, SPEC 2.1). ``()`` — an adapter without the
    accessor, a policy not read yet, a policy naming no models — means the
    engine binds on max(5h, 7d), which is exactly what
    :func:`_binding_window` does with an empty tuple.
    """
    getter = getattr(source, "cached_autoswitch_models", None)
    if not callable(getter):
        return ()
    try:
        value = getter()
    except Exception:
        return ()
    if not isinstance(value, (tuple, list)):
        return ()
    return tuple(str(name) for name in value if isinstance(name, str) and name)


def _scoped_fallback_models_of(source: Any) -> tuple[str, ...]:  # ownership UI
    """The adapter's ``scoped_fallback_models()`` (models bypassed fleet-wide), or ``()``.

    Worker thread only; an in-memory, lock-guarded read on
    ``SwapAccountSource`` — no file, no network. Fail-soft like its siblings.
    """
    getter = getattr(source, "scoped_fallback_models", None)
    if not callable(getter):
        return ()
    try:
        value = getter()
    except Exception:
        return ()
    if not isinstance(value, (tuple, list)):
        return ()
    return tuple(str(name) for name in value if isinstance(name, str) and name)


def _ownership_reread_count_of(source: Any) -> int | None:  # ownership UI
    """Ownership/crossing re-read counter from the adapter, if it exposes one."""
    for name in ("ownership_reread_count", "crossing_reread_count"):
        getter = getattr(source, name, None)
        if not callable(getter):
            continue
        try:
            value = getter()
        except Exception:
            continue
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            continue
        return int(value)
    return None


OWNERSHIP_ENV_REFRESH_SECONDS: Final[float] = 300.0
"""How often the worker re-probes shim / hooks (stat + small reads)."""

CLAUDE_VERSION_PROBE_TTL_SECONDS: Final[float] = 6 * 3600.0
"""How long one Claude Code version reading is trusted before re-probing."""

def _parse_version(text: Any) -> tuple[int, int, int] | None:
    """First ``X.Y.Z`` in *text* as ints, or ``None`` - the accounts parser, so the
    panel reads a version exactly as the gate does."""
    try:
        return _claude_code_version_tuple(text)
    except Exception:
        return None


ACCOUNT_DIALOG_OFF_MIN_VERSION: Final[tuple[int, int, int] | None] = _account_dialog_off_min_version()
"""First Claude Code that honours ``CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG`` (E8), read
from :data:`accounts.MIN_CLAUDE_CODE_VERSION_ACCOUNT_DIALOG_OFF`; ``None`` when
accounts.py did not import, and then the gate refuses."""

_OWNERSHIP_ENV_READ_CAP = 256 * 1024
"""Byte cap for every file the ownership probe reads (rc files, settings)."""

_SHELL_RC_NAMES: Final[tuple[str, ...]] = (
    ".zshrc",
    ".zprofile",
    ".zshenv",
    ".bash_profile",
    ".bashrc",
    ".profile",
)

_HOOK_MARKERS: Final[tuple[str, ...]] = ("cc_usage_widget", "bswap", "belkins")
"""Substrings that identify one of OUR hook commands in ``settings.json``."""


def _shims_dir() -> Path:
    """``<install>/shims`` — mirror of ``bswap_cli.SHIMS_DIR`` without importing it."""
    return Path(__file__).resolve().parents[1] / "shims"


def _read_capped(path: Path) -> str:
    """At most :data:`_OWNERSHIP_ENV_READ_CAP` bytes of *path* as text, ``""`` on any failure."""
    try:
        with open(path, "rb") as handle:
            return handle.read(_OWNERSHIP_ENV_READ_CAP).decode("utf-8", "replace")
    except (OSError, ValueError):
        return ""


def _probe_shim_active(
    *,
    environ: Mapping[str, str] | None = None,
    home: Path | None = None,
    shims_dir: Path | None = None,
) -> bool:
    """Whether the ``claude`` shim exists and its directory is put on PATH.

    The panel runs under launchd, whose PATH is not the user's shell PATH, so a
    non-comment ``export PATH=`` line naming the shim dir in a shell rc file
    counts too. Worker thread only; fail-soft ``False``.
    """
    try:
        sdir = shims_dir if shims_dir is not None else _shims_dir()
        shim = sdir / "claude"
        if not (shim.is_file() and os.access(shim, os.X_OK)):
            return False
        env = os.environ if environ is None else environ
        wanted = str(sdir).rstrip("/")
        if any(part.rstrip("/") == wanted for part in (env.get("PATH") or "").split(":")):
            return True
        root = home if home is not None else Path.home()
        for name in _SHELL_RC_NAMES:
            for raw in _read_capped(root / name).splitlines():
                line = raw.strip()
                if line.startswith("#") or "PATH" not in line:
                    continue
                if wanted in line:
                    return True
    except Exception:
        return False
    return False


def _settings_has_belkins_hook(text: str) -> bool:
    """Whether Claude Code ``settings.json`` *text* registers one of our hooks."""
    try:
        data = json.loads(text) if text else None
    except (ValueError, TypeError):
        return False
    hooks = data.get("hooks") if isinstance(data, dict) else None
    if not isinstance(hooks, dict) or not hooks:
        return False
    try:
        blob = json.dumps(hooks).lower()
    except (TypeError, ValueError):
        return False
    return any(marker in blob for marker in _HOOK_MARKERS)


def _probe_hooks_installed(
    *, home: Path | None = None, widget_home: Path | None = None
) -> bool:
    """Whether a Belkins Claude Code hook is installed. Worker only; fail-soft.

    Prefers the ``hooks`` module's own ``hooks_status()`` when it exists; else
    looks for one of our commands in ``~/.claude/settings.json``, else for the
    marker file our compact hook appends to (``WIDGET_HOME/.compact_marks.jsonl``).
    """
    try:
        from . import hooks as hooks_mod  # type: ignore[attr-defined]

        status_fn = getattr(hooks_mod, "hooks_status", None)
        if callable(status_fn):
            s_path = (home / ".claude" / "settings.json") if home is not None else None
            try:
                sig = inspect.signature(status_fn)
            except (TypeError, ValueError):
                sig = None
            if sig is not None and not sig.parameters:
                status = status_fn()
            else:
                status = status_fn(settings_path=s_path, widget_home=widget_home)
            if isinstance(status, Mapping):
                for key in ("installed", "hooks_installed", "ok"):
                    if key in status:
                        return bool(status[key])
            elif isinstance(status, bool):
                return status
    except Exception:
        pass
    try:
        root = home if home is not None else Path.home()
        if _settings_has_belkins_hook(_read_capped(root / ".claude" / "settings.json")):
            return True
        base = widget_home if widget_home is not None else Path(
            getattr(_contracts_mod, "WIDGET_HOME", Path(__file__).resolve().parents[1])
        )
        return (base / ".compact_marks.jsonl").is_file()
    except Exception:
        return False


def _settings_has_memory_gate(text: str) -> bool:
    """Whether Claude Code ``settings.json`` *text* registers ``agent_memory_gate``."""
    try:
        data = json.loads(text) if text else None
    except (ValueError, TypeError):
        return False
    hooks = data.get("hooks") if isinstance(data, dict) else None
    if not isinstance(hooks, dict) or not hooks:
        return False
    groups = hooks.get("PreToolUse")
    if not isinstance(groups, list) or not groups:
        return False
    try:
        blob = json.dumps(groups).lower()
    except (TypeError, ValueError):
        return False
    return "agent_memory_gate" in blob


def _probe_memory_gate_installed(
    *, home: Path | None = None, widget_home: Path | None = None
) -> bool:
    """Whether Belkins ``agent_memory_gate`` PreToolUse hook is installed. Worker only; fail-soft.

    Prefers ``hooks.memory_gate_status()`` (or ``hooks.setup_readiness()``) when available and
    sandbox-safe; otherwise reads ``~/.claude/settings.json`` directly (zero subprocesses).
    """
    s_path = (home / ".claude" / "settings.json") if home is not None else None
    try:
        from . import hooks as hooks_mod  # type: ignore[attr-defined]

        status_fn = getattr(hooks_mod, "memory_gate_status", None)
        if callable(status_fn):
            try:
                sig = inspect.signature(status_fn)
            except (TypeError, ValueError):
                sig = None
            params = sig.parameters if sig is not None else {}
            has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
            kw: dict[str, Any] = {}
            if "settings_path" in params or has_varkw:
                kw["settings_path"] = s_path
            if "home" in params:
                kw["home"] = home
            if "widget_home" in params:
                kw["widget_home"] = widget_home
            can_call = bool(kw) or (home is None and not params)
            if can_call:
                status = status_fn(**kw) if kw else status_fn()
                if isinstance(status, Mapping):
                    for key in ("installed", "memory_gate_installed", "claude_installed", "active", "ok"):
                        if key in status:
                            return bool(status[key])
                elif isinstance(status, bool):
                    return status

        readiness_fn = getattr(hooks_mod, "setup_readiness", None)
        if callable(readiness_fn):
            try:
                sig = inspect.signature(readiness_fn)
            except (TypeError, ValueError):
                sig = None
            params = sig.parameters if sig is not None else {}
            has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
            kw_r: dict[str, Any] = {}
            if "settings_path" in params or has_varkw:
                kw_r["settings_path"] = s_path
            if "home" in params:
                kw_r["home"] = home
            if "widget_home" in params:
                kw_r["widget_home"] = widget_home
            if bool(kw_r) or (home is None and not params):
                readiness = readiness_fn(**kw_r) if kw_r else readiness_fn()
                if isinstance(readiness, Mapping):
                    items_map = readiness.get("items")
                    if isinstance(items_map, Mapping) and "memory_gate" in items_map:
                        return bool(items_map["memory_gate"])
                    for key in ("memory_gate_installed", "memory_gate"):
                        if key in readiness:
                            val = readiness[key]
                            if isinstance(val, Mapping):
                                if "installed" in val:
                                    return bool(val["installed"])
                            else:
                                return bool(val)
    except Exception:
        pass
    try:
        root = home if home is not None else Path.home()
        return _settings_has_memory_gate(_read_capped(root / ".claude" / "settings.json"))
    except Exception:
        return False


def _account_dialog_off_supported(version: str) -> bool:
    """``True`` only for a KNOWN version the ONE gate accepts
    (:func:`accounts.account_dialog_off_supported`); refuses on any failure."""
    try:
        return bool(_accounts_dialog_off_supported(version))
    except Exception:
        return False


def _registry_claude_version(home: Path | None = None, *, limit: int = 64) -> str:
    """Highest ``version`` across Claude Code's live session registry, or ``""``.

    Zero-subprocess: ``~/.claude/sessions/<pid>.json`` already records the
    running binary's version (ownership E1). Bounded to *limit* files.
    """
    try:
        root = (home if home is not None else Path.home()) / ".claude" / "sessions"
        best: tuple[int, int, int] | None = None
        for index, path in enumerate(sorted(root.glob("*.json"))):
            if index >= limit:
                break
            try:
                data = json.loads(_read_capped(path) or "null")
            except (ValueError, TypeError):
                continue
            parsed = _parse_version(data.get("version")) if isinstance(data, dict) else None
            if parsed is not None and (best is None or parsed > best):
                best = parsed
        return "" if best is None else ".".join(str(part) for part in best)
    except Exception:
        return ""


def _claude_binary_candidates(home: Path | None = None) -> list[str]:
    """Where a ``claude`` binary may live; the shim dir is skipped (it forwards anyway)."""
    root = home if home is not None else Path.home()
    out: list[str] = []
    shim_dir = str(_shims_dir())
    found = shutil.which("claude")
    if found and not found.startswith(shim_dir):
        out.append(found)
    for cand in (
        root / ".local" / "bin" / "claude",
        root / ".claude" / "local" / "claude",
        Path("/opt/homebrew/bin/claude"),
        Path("/usr/local/bin/claude"),
    ):
        text = str(cand)
        if text not in out and cand.is_file() and os.access(cand, os.X_OK):
            out.append(text)
    return out


def _subprocess_claude_version(home: Path | None = None) -> str:
    """``claude --version`` (5 s timeout) on the first binary found, or ``""``. Worker only."""
    try:
        for binary in _claude_binary_candidates(home)[:2]:
            try:
                proc = spawn_run([binary, "--version"], timeout=5.0, check=False, text=True)
            except Exception:
                continue
            parsed = _parse_version(getattr(proc, "stdout", "") or "")
            if parsed is not None:
                return ".".join(str(part) for part in parsed)
    except Exception:
        return ""
    return ""


class OwnershipEnvProbe:
    """Callable returning the ownership-environment snapshot fields. Worker only.

    Attached by :meth:`CCUsageWidgetApp.run` (never in tests, which must touch
    no file of the user's). The version reading is cached for
    :data:`CLAUDE_VERSION_PROBE_TTL_SECONDS`; the registry is read first so the
    subprocess runs only when no live session names a version.
    """

    def __init__(
        self,
        *,
        home: Path | None = None,
        widget_home: Path | None = None,
        clock: Callable[[], float] = time.monotonic,
        version_probe: Callable[[], str] | None = None,
        allow_subprocess: bool = True,
        backup_dir: Callable[[], Path | None] | None = None,
    ) -> None:
        self._home = home
        self._widget_home = widget_home
        self._backup_dir = backup_dir
        self._clock = clock
        self._version_probe = version_probe
        self._allow_subprocess = allow_subprocess
        self._version = ""
        self._version_at: float | None = None

    def _claude_version(self) -> str:
        now = self._clock()
        if self._version_at is not None and now - self._version_at < CLAUDE_VERSION_PROBE_TTL_SECONDS:
            return self._version
        version = ""
        try:
            if self._version_probe is not None:
                version = str(self._version_probe() or "")
            else:
                version = _registry_claude_version(self._home)
                if not version and self._allow_subprocess:
                    version = _subprocess_claude_version(self._home)
        except Exception:
            version = ""
        parsed = _parse_version(version)
        # Keep the last good reading when a later probe finds nothing.
        if parsed is not None:
            self._version = ".".join(str(part) for part in parsed)
        self._version_at = now
        return self._version

    def __call__(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        try:
            out["shim_active"] = _probe_shim_active(home=self._home)
        except Exception:
            out["shim_active"] = False
        try:
            wh = self._widget_home if self._widget_home is not None else self._home
            out["hooks_installed"] = _probe_hooks_installed(home=self._home, widget_home=wh)
        except Exception:
            out["hooks_installed"] = False
        try:
            wh = self._widget_home if self._widget_home is not None else self._home
            out["memory_gate_installed"] = _probe_memory_gate_installed(home=self._home, widget_home=wh)
        except Exception:
            out["memory_gate_installed"] = False
        try:
            version = self._claude_version()
        except Exception:
            version = ""
        out["claude_code_version"] = version
        out["account_dialog_off_supported"] = _account_dialog_off_supported(version)
        try:
            # The one readiness score `bswap doctor` and `bswap setup` print (file reads only).
            from . import hooks as hooks_mod  # type: ignore[attr-defined]

            readiness = hooks_mod.setup_readiness(
                home=self._home,
                widget_home=self._widget_home,
                claude_version=version,
                shims_dir=_shims_dir(),
                backup_dir=self._backup_dir() if self._backup_dir is not None else None,
            )
            out["setup_readiness_score"] = int(readiness["score"])
            out["setup_readiness_total"] = int(readiness["total"])
        except Exception:
            pass
        return out


_OWNERSHIP_ENV_FIELDS: Final[tuple[str, ...]] = (
    "shim_active",
    "hooks_installed",
    "memory_gate_installed",
    "account_dialog_off_supported",
    "claude_code_version",
    "setup_readiness_score",
    "setup_readiness_total",
)


def _active_stale_held_followers_of(source: Any) -> int:
    """Count of live followers currently held safe during Usage API 429 / stale readings.

    Worker thread only; fail-soft ``0`` when *source* does not expose
    ``active_stale_held_followers`` or raises.
    """
    if source is None:
        return 0
    getter = getattr(source, "active_stale_held_followers", None)
    try:
        raw = getter() if callable(getter) else getter
    except Exception:
        return 0
    if isinstance(raw, bool) or not isinstance(raw, int):
        return 0
    return max(0, raw)


def _cached_nonneg_float_of(source: Any, method: str) -> float | None:
    """Read an optional cached non-negative finite float metric from *source*.

    Runs on the worker thread only; returns ``None`` when the adapter does not
    expose *method*, returns ``None`` / non-finite / negative, or raises.
    """
    getter = getattr(source, method, None)
    if not callable(getter):
        return None
    try:
        value = getter()
    except Exception:
        return None
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num) or num < 0.0:
        return None
    return num


def _fable_burn_eta_minutes_of(source: Any) -> float | None:
    """Cached estimated minutes until the active Fable bucket hits 100%."""
    return _cached_nonneg_float_of(source, "fable_burn_eta_minutes")


def _fable_burn_rate_pct_per_min_of(source: Any) -> float | None:
    """Cached EWMA Fable burn velocity in percentage points per minute."""
    return _cached_nonneg_float_of(source, "fable_burn_rate_pct_per_min")


def _session_limit_key(session: Any, active_slot: int | None = None) -> tuple[int, str, int | None]:
    """Stable in-memory dedup key ``(pid, session_id, active_slot)`` for reactive limit wakeups."""
    try:
        pid = int(getattr(session, "pid", 0) or 0)
    except (TypeError, ValueError):
        pid = 0
    sid = str(getattr(session, "session_id", "") or "").strip()
    return (pid, sid, active_slot)


def _title_note(note: str, kind: str = "") -> str:
    """Menu-bar form of a derived-usage state: short, unmistakably not a pct.

    Classifies on *kind* — claude-swap's own stable sentinel key — and falls
    back to the prose only when no kind is available. The prose is upstream's
    long human sentence; matching it meant a wording change there silently
    demoted a re-login warning to a generic bucket (2026-08-26).
    """
    if kind == "fetch-failing":  # accounts.FETCH_FAILING_KIND (swap-1)
        # The HTTP status IS the short form ("⚠ 403"); the note carries it.
        code = re.search(r"HTTP (\d{3})", note)
        return f"⚠ {code.group(1)}" if code else "⚠ fetch"
    low = (kind or note).lower()
    if "re-login" in low or "relogin" in low:
        return "⚠ relogin"
    if "expired" in low:
        return "⚠ expired"
    if "api key" in low:
        return "api key"
    if "another account" in low or "foreign" in low:
        return "⚠ foreign"
    if "keychain" in low:
        return "⚠ keychain"
    return "⚠ " + (kind or note).split(" — ")[0][:12]


def _title_alert(kind: str) -> str:
    """Menu-bar form of the engine's standing verdict."""
    if kind == ALERT_ALL_EXHAUSTED:
        return "⛔ exhausted"
    if kind == ALERT_ACCOUNT_QUARANTINED:
        return "⚠ quarantine"
    if kind == ALERT_EXTERNAL_SWITCH:
        return "⚠ ext"
    if kind == ALERT_GHOST_FLIP:
        return "⚠ ghost"
    if kind == ALERT_NO_TARGET:
        return "⚠ no target"
    if kind == ALERT_UNMANAGED_LOGIN:
        return "⚠ not in pool"
    if kind == ALERT_ACCOUNT_CHOICE:
        return "⚠ asking"
    return "⚠ autoswitch"


_ACCOUNT_CHOICE_TARGET_RE: Final[re.Pattern[str]] = re.compile(
    r"\(switched to (#\d{1,3}|[A-Za-z0-9][A-Za-z0-9._-]{0,23})\)"
)
_ACCOUNT_CHOICE_SLOT_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:\b[Ss]witched to\s+(?:slot\s+|account[- ]?)?#?(\d{1,3})\b|(?<!\w)#(\d{1,3})\b)"
)
def _extract_account_choice_target(text: str, slot: int | None) -> str | None:
    """Switch target token ``#N``, or ``None``. Never an alias: an alias is a
    person's name on a screen someone may be sharing (SHOULD 7, 5 Dec 2026)."""
    if isinstance(slot, int) and not isinstance(slot, bool) and slot > 0:
        return f"#{slot}"
    existing = _ACCOUNT_CHOICE_TARGET_RE.search(text)
    if existing is not None and existing.group(1).startswith("#"):
        return existing.group(1)
    slot_match = _ACCOUNT_CHOICE_SLOT_RE.search(text)
    if slot_match is not None:
        raw_num = slot_match.group(1) or slot_match.group(2)
        if raw_num and int(raw_num) > 0:
            return f"#{int(raw_num)}"
    return None


def _account_choice_text(line: Any, *, slot: int | None = None) -> str:
    """PII-free sentence (no glyph) for :data:`ALERT_ACCOUNT_CHOICE`.

    Only for an adapter WITHOUT the structured verdict (``account_choice_state``)
    and for the menu's re-read of a sentence already built: lifts the session
    COUNT and an optional ``#N`` target, never an alias, email or path.
    Idempotent on its own output and on :func:`accounts.account_choice_sentence`.
    """
    text = str(line or "")
    match = re.search(r"\b(\d{1,3})\s+sessions?\b", text)
    count = int(match.group(1)) if match else 0
    target = _extract_account_choice_target(text, slot)
    suffix = f" (switched to {target})" if target else ""
    if count > 1:
        return f"{count} sessions are asking which account to use{suffix} — send each a message to choose"
    if target:
        return f"A session is asking which account to use{suffix} — send it a message to choose"
    return ACCOUNT_CHOICE_LINE


def _account_choice_menu_line(line: Any) -> str:
    """Menu form of :func:`_account_choice_text`: warn glyph first."""
    return "⚠ " + _account_choice_text(line)


_ISO_INSTANT_RE: Final[re.Pattern[str]] = re.compile(
    r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z"
)
"""An ISO-8601 UTC instant as claude-swap writes it into its human lines."""


def _localize_instants(text: str) -> str:
    """Rewrite ISO-UTC instants in *text* as the viewer's local ``HH:MM``.

    Upstream's all-exhausted line ends ``earliest reset 2026-08-27T21:00:00Z``,
    which is the one number the operator acts on and the one they cannot read
    at a glance — tonight it was seven hours off the wall clock. Local time is
    a RE-EXPRESSION of the value upstream gave us, not a new fact; anything the
    parser rejects is left verbatim rather than guessed at (SPEC 4.3).
    """

    def _swap(match: re.Match[str]) -> str:
        raw = match.group(0)
        try:
            when = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return raw
        try:
            return when.astimezone().strftime("%H:%M")
        except (OSError, OverflowError, ValueError):  # pragma: no cover
            return raw

    return _ISO_INSTANT_RE.sub(_swap, text)


@dataclass(frozen=True, slots=True, eq=False)
class UiSnapshot:
    """Everything the main thread needs to paint, and nothing it must compute.

    Immutable and swapped wholesale, which is what makes the hand-off to the
    AppKit thread safe (SPEC 2.3). ``eq=False`` keeps identity semantics - the
    snapshot is a message, not a value to compare.
    """

    accounts: tuple[AccountRow, ...] = ()
    quota_rows: tuple[AccountRow, ...] = ()
    """Read-only pseudo-accounts from the non-Claude sources (SPEC-CODEX 4).

    Kept in a **separate** field from ``accounts`` rather than appended to it,
    which is what structurally guarantees requirement "no click-to-switch":
    every switch path in this module - the account block's callback, the
    ``Switch account`` submenu, ``_CMD_SWITCH_TO`` - reads ``accounts``, so a
    pseudo-account cannot reach one by accident. Empty on a machine with no
    Codex corpus, which is what renders no Codex section at all (SPEC-CODEX
    5.5).
    """
    active: AccountRow | None = None
    autoswitch_enabled: bool = False
    cost: CostBreakdown | None = None
    progress: IndexProgress = IndexProgress()
    settings: dict[str, Any] = field(default_factory=lambda: dict(SETTINGS_DEFAULTS))
    accounts_error: str | None = None
    cost_error: str | None = None
    audit_note: str | None = None
    """The daily self-audit's verdict, or ``None`` (roadmap item 2).

    Set only when the audit found drift the store had to be repaired for, or
    when it could not complete. A clean audit says nothing: a `!` line that is
    always on is a `!` line nobody reads. Rendered in the Cost section, because
    what drifted is money.
    """
    wiring_errors: tuple[str, ...] = ()
    scan_note: str | None = None
    accounts_at: float = 0.0
    cost_at: float = 0.0
    account_notes: dict[int, str] = field(default_factory=dict)
    """Per-slot derived usage states (``re-login needed …``), keyed by slot.

    A note REPLACES that slot's figures in the title: the stored pct is a
    last-good value that can be days old and reads as healthy (2026-08-25: a
    quarantined active account showed ``vlad 0%`` for 39 hours).
    """
    account_note_kinds: dict[int, str] = field(default_factory=dict)
    """The stable sentinel key behind each entry of :attr:`account_notes`.

    The menu classifies on this, never on the prose — see :func:`_title_note`.
    """
    alert: tuple[str, str] | None = None
    """The autoswitch engine's standing verdict as ``(kind, human line)``."""
    account_choice: Any = None  # ownership UI
    """The structured :data:`ALERT_ACCOUNT_CHOICE` verdict behind ``alert``
    (:class:`accounts.AccountChoice`: ``slot``, ``count``, ``episode``), or
    ``None``. notify keys its one-per-episode notification on ``episode``."""
    unmanaged_login: str | None = None
    """``pat@example.com (Acme)`` while Claude Code is signed in to an account
    no claude-swap slot holds, else ``None``. Drives the one-click ``Add … to
    the pool`` item; the matching alert is :data:`ALERT_UNMANAGED_LOGIN`."""
    recent_events: tuple[str, ...] = ()  # forensics (W1)
    """Recent switch/verdict lines from the adapter, oldest first.

    Each already carries a local ``HH:MM`` prefix; the menu renders the last few
    newest-first. Before 2026-09-01 the adapter kept this deque and nothing read
    it, so a switch left no trace anywhere the operator looks.
    """
    switch_note: str | None = None  # forensics (W1)
    """``last switch HH:MM (trigger) · cooldown Nm left``, or ``None``.

    Read from claude-swap's shared ``autoswitch_state.json``, so it describes a
    switch made by ``cswap`` or the TUI too. ``None`` whenever the file does not
    carry the keys — never a guess.
    """
    autoswitch_threshold: float | None = None  # W4
    """claude-swap's ``autoswitch.threshold`` (0-100), or ``None`` if unread.

    Populated from the very policy object the adapter builds its engine from
    (``SwapAccountSource.cached_autoswitch_threshold``), so the title's "1/4
    room" buckets on the same number autoswitch will act on. It is ``None``
    until the engine has been built once — with autoswitch off, that is
    forever — and then :data:`_TITLE_FLEET_THRESHOLD_DEFAULT` applies, which
    is claude-swap's own documented default rather than a number of ours. The
    fallback decides only how a count is bucketed, never what a percentage
    says; when it is in force the count may bucket differently from a policy
    the widget has not read.
    """
    autoswitch_models: tuple[str, ...] = ()  # UX-1b
    """claude-swap's ``autoswitch.models`` (scoped windows the engine binds on).

    From ``SwapAccountSource.cached_autoswitch_models`` — the same cached
    policy the threshold comes from. ``()`` means the engine binds on
    max(5h, 7d); see :func:`_binding_window`.
    """
    sessions: tuple[fleet.SessionRow, ...] = ()  # W3
    """Live Claude Code instances and the account each one is spending.

    The fleet, not the roster: four sessions on one login burn one
    account's window four times as fast, and until this field existed the
    widget could not show that at all.
    """
    mappings: tuple[fleet.MappingRow, ...] = ()  # W3
    """Directory -> account pins as they are on disk (``cswap map``).

    A pin governs the NEXT ``cswap run`` in that directory; it never moves
    a running session, and the menu says so.
    """
    fleet_notes: tuple[str, ...] = ()  # W3
    """Fleet facts that are not rows: records we could not read, a scan we
    could not run. Shown verbatim so "no sessions" is never confused with
    "no readable records"."""
    fleet_scanned: bool = False  # W3
    """Whether the pinned-profile scan ran; the heading claims a pinned count
    only when it did."""
    fable_burn_eta_minutes: float | None = None
    """Cached estimated minutes until the active Fable weekly bucket reaches
    100%, or ``None`` when unavailable or not burning."""
    fable_burn_rate_pct_per_min: float | None = None
    """Cached EWMA Fable burn velocity in percentage points per minute, or
    ``None`` when unavailable."""
    antigravity: Any = None
    """Latest sanitized :class:`~cc_usage_widget.antigravity.AntigravitySnapshot`,
    or ``None`` when disabled or not yet collected."""
    capacity: Any = None
    """Latest :class:`~cc_usage_widget.capacity.CapacitySnapshot` (machine headroom,
    session weights, AI tools by footprint), or ``None`` when Capacity is off or
    has not sampled yet. Labels and folder names only: no argv, no paths."""
    autoswitch_strategy: str = "best"
    """Active claude-swap autoswitch strategy (``best``, ``weekly-first``,
    ``consume-first``, or ``priority-consume-first``)."""
    update_info: Any = None
    """Latest :class:`~cc_usage_widget.updater.UpdateInfo`, or ``None`` when
    disabled or not yet checked."""
    scoped_fallback_models: tuple[str, ...] = ()  # ownership UI
    """Scoped model windows (e.g. ``("Fable",)``) the engine is currently
    BYPASSING because every switchable seat is 100% on them fleet-wide; it is
    rotating on 5h/7d instead. From ``SwapAccountSource.scoped_fallback_models``
    (a lock-guarded in-memory read) on the worker. ``()`` = no fallback."""
    shim_active: bool = False  # ownership UI
    """The Belkins ``claude`` wrapper shim is installed AND its directory is on
    PATH (this process's PATH or an ``export PATH=`` line in a shell rc file).
    Probed on the worker, cached (:data:`OWNERSHIP_ENV_REFRESH_SECONDS`)."""
    hooks_installed: bool = False  # ownership UI
    """A Belkins hook is registered in Claude Code's ``settings.json`` (or the
    ``hooks`` module says so). Probed on the worker, cached."""
    account_dialog_off_supported: bool = False  # ownership UI
    """The installed Claude Code honours ``CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG``
    (>= :data:`ACCOUNT_DIALOG_OFF_MIN_VERSION`, ownership E8). ``False`` when the
    version is unknown — never a guess."""
    claude_code_version: str = ""  # ownership UI
    """``"2.1.337"``-style Claude Code version, or ``""`` when not probed / not
    found. Cached on the worker; at most one ``claude --version`` per
    :data:`CLAUDE_VERSION_PROBE_TTL_SECONDS`, and only when the session registry
    did not already name a version."""
    active_stale_held_followers: int = 0
    """Live follower sessions currently held safe against unnecessary switches
    while the Usage API is returning 429 / stale readings. Worker thread only."""
    memory_gate_installed: bool = False
    """The Belkins ``agent_memory_gate.py`` PreToolUse hook is registered in
    Claude Code's ``settings.json``. Probed on the worker, cached."""
    codex_autoswitch_enabled: bool = False
    """Whether automatic Codex ``~/.codex/auth.json`` rotation is enabled."""
    setup_readiness_score: int = 0
    """Recommended protections active, from ``hooks.setup_readiness`` (the score ``bswap doctor``
    prints). Probed on the worker, cached."""
    setup_readiness_total: int = 0
    """How many protections that score counts; ``0`` while not probed."""
    control: Any = None
    """Latest :class:`~cc_usage_widget.control.ControlRoom` (SPEC-CAPACITY 13.2):
    every live session joined with its account, spend, memory and state, and the
    "start another" verdict. Built on the worker; every surface reads it and
    computes no figure of its own. ``None`` until the worker's first publish."""
    worktrees: Any = None
    """Latest :class:`~cc_usage_widget.worktrees.WorktreeSnapshot` (SPEC-CAPACITY 14), or
    ``None`` while ``worktrees_enabled`` is off or nothing was read yet. Tokens, repository
    and folder names only: no path, no branch name, no lock text."""
    queue: Any = None
    """Latest :class:`~cc_usage_widget.heavy_queue.QueueState`: the heavy-check queue, read once
    per Capacity pass on the worker (SPEC-CAPACITY 15.7's ``Heavy checks``), or ``None`` while
    Capacity is off or before the first pass. Counts and session ids only: no folder, no
    command, no label."""
    apps: tuple[Any, ...] = ()
    """The heavy groups as :class:`~cc_usage_widget.apps.AppOffer` (SPEC-CAPACITY 16.3), the
    largest first: whether each may be quit or restarted, why not, and its six-hour line. Built
    on the worker after each Capacity pass; empty while Capacity is off or nothing was read.
    App names and figures only: no bundle path."""
    needs: Any = None
    """Latest :class:`~cc_usage_widget.needs.NeedsYou` (SPEC-CAPACITY 17.1): which sessions need
    the person, in the model's own words. Built on the worker after each control room; ``None``
    with no room, or when the build raised (never a stale object)."""
    vendors: tuple[Any, ...] = ()
    """The other AI tools in the room as :class:`~cc_usage_widget.vendors.VendorLine` (SPEC-CAPACITY
    17.2): one line each for Codex and Antigravity while in use. Built with :attr:`needs`; empty
    when nothing is in use or the build raised."""
    mcp: Any = None
    """Latest ``mcp.McpCost`` (SPEC-CAPACITY 19.1): what each kind of MCP server the live sessions
    started holds, by label, and how often the transcripts of today and yesterday called it. Built on the worker
    after each Capacity pass; ``None`` while Capacity is off, before the first pass, when the
    module is missing or when the build raised (never a stale object)."""
    tuning: Any = None
    """Latest ``tuning.TuningReport`` (SPEC-CAPACITY 19.2): the day counters and the findings made
    from three days or more. Folded on the worker after each Capacity pass; ``None`` as for
    :attr:`mcp`. Counts and sums only: no name, no path."""
    containers: Any = None
    """Latest ``containers.ContainerRead`` (SPEC-CAPACITY 19.3), read only when the person asks
    (``ThemeActions.containers_read``), at most once a minute and never while Capacity is
    critical; ``None`` until then, or when the read raised. Container names are drawn in the
    submenu only, never logged."""


# ---------------------------------------------------------------------------
# Small formatters (the menu's own; shared numeric formats come from contracts)
# ---------------------------------------------------------------------------


def _email_local(email: str, limit: int = 14) -> str:
    """``"jane@example.com"`` -> ``"jane"``, truncated."""
    local = (email or "").split("@", 1)[0]
    return local if len(local) <= limit else local[: limit - 1] + "…"


def _display_name(row: AccountRow) -> str:
    """Alias if the account has one, else the email's local part."""
    return row.alias or _email_local(row.email) or f"slot {row.slot}"


def _attention(pct: float | None) -> str:
    """``" (!)"`` at or above :data:`ATTENTION_PCT`, else ``""`` (SPEC 4.2)."""
    return " (!)" if pct is not None and pct >= ATTENTION_PCT else ""


def _title_pct(pct: float | None) -> str:
    """Compact percentage for the menu-bar title: ``17%``, ``100%(!)``.

    Uses :func:`~cc_usage_widget.contracts.format_pct` for the number so the
    title and the menu can never round differently, and the same
    :data:`ATTENTION_PCT` threshold so they cannot disagree about ``(!)``.
    """
    return f"{format_pct(pct)}{_attention(pct).strip()}"


_TITLE_ALIAS_MAX = 10
"""Longest alias the menu-bar title prints whole; longer ones keep 8 characters
and an ellipsis (``backup-account`` -> ``backup-a…``, 2026-09-30: the alias was
the widest part of a 290 pt title). The menu always shows the full name."""


def _title_alias(name: str) -> str:
    return name if len(name) <= _TITLE_ALIAS_MAX else f"{name[:8]}…"


def _binding_token(row: AccountRow, binding: tuple[str, float]) -> tuple[str, str]:
    """``("7d", "96%")`` — a non-5h binding window's label and figure.

    One spelling for the title's figure and the fleet suffix's lead, so the
    suffix's "already in the title" check compares like with like."""
    label = "7d" if binding[0] == "7d" else row.scoped_abbrev(binding[0])
    return label, _title_pct(binding[1])


COMPACT_ATTENTION = "⚠"
"""What a compact-title figure becomes when a note has replaced it.

One glyph, no word: the compact title's whole premise is that it fits where
``vlad ⚠ relogin`` does not, and the menu row carries the wording."""


def _compact_pct(pct: float | None) -> str:
    """``17.4`` -> ``"17"`` — a compact-title figure, no ``%`` sign.

    Built on :func:`~cc_usage_widget.contracts.format_pct` rather than on
    ``round()`` so the compact title inherits the 99-is-not-100 rule; the sign
    is dropped because the two figures are already labelled by their initials
    and ``V·C 100%/100%`` spends four characters saying so twice.
    """
    return format_pct(pct).rstrip("%")


def _title_usd(value: float) -> str:
    """Title-width dollars: ``$12/d``, ``$0.40/d`` (SPEC 4.1).

    Deliberately *not*
    :func:`~cc_usage_widget.contracts.format_usd` - that renders ``$12.40``,
    which is right for a menu row and too wide for the menu bar. Sub-$10 days
    keep one decimal so a quiet morning does not read as ``$0/d``.
    """
    if value >= 10:
        return f"${value:,.0f}/d"
    return f"${value:.2f}/d" if value < 1 else f"${value:.1f}/d"


def _age_label(seconds: float | None) -> str:
    """``95`` -> ``"1m"``. Coarse on purpose: this is a staleness hint."""
    if seconds is None:
        return "?"
    seconds = max(0.0, float(seconds))
    if seconds < 60:
        return f"{int(seconds)}s"
    if seconds < 3600:
        return f"{int(seconds // 60)}m"
    if seconds < 86400:
        return f"{int(seconds // 3600)}h"
    return f"{int(seconds // 86400)}d"


def _duration_label(seconds: int) -> str:
    """``300`` -> ``"5m"``, ``60`` -> ``"1m"``, ``45`` -> ``"45s"``."""
    if seconds < 60:
        return f"{seconds}s"
    if seconds % 3600 == 0:
        return f"{seconds // 3600}h"
    if seconds % 60 == 0:
        return f"{seconds // 60}m"
    return f"{seconds}s"


def _primary_reset(row: AccountRow) -> str | None:
    """The reset string to print on the row, verbatim (SPEC 4.3).

    The 5-hour window is the one a user acts on, so it wins; the weekly and
    scoped strings are the fallbacks when the API did not report it. Nothing
    here parses or recomputes the value.
    """
    if row.five_hour_resets_at:
        return row.five_hour_resets_at
    if row.seven_day_resets_at:
        return row.seven_day_resets_at
    for _name, reset in row.scoped_resets_at:
        if reset:
            return reset
    return None


def _reset_note(
    row: AccountRow, window: str, style: str = "classic", now: float | None = None
) -> str:
    """The reset string for one window, verbatim, prefixed ``resets``.

    *window* is ``"five_hour"``, ``"seven_day"``, or a scoped window's reported
    name (e.g. ``"Fable"``). Empty string when the API reported no reset for it —
    the row simply omits the note rather than inventing a time (SPEC 4.3).

    *style* ``"mark"`` (the glance layout, design wave 2) re-expresses the same
    instant as :func:`_reset_mark_text` (``↺ 14:50``); ``"classic"`` is today's
    ``resets 14:50``, byte for byte.
    """
    if window == "five_hour":
        raw = row.five_hour_resets_at
    elif window == "seven_day":
        raw = row.seven_day_resets_at
    else:
        raw = next((r for name, r in row.scoped_resets_at if name == window), None)
    if style == "mark":
        return _reset_mark_text(raw, now)
    return f"resets {raw}" if raw else ""


def _reset_mark_text(raw: str | None, now: float | None = None) -> str:
    """A claude-swap reset string as the glance layout's one reset mark.

    ``"14:50"`` -> ``"↺ 14:50"``, ``"Sep 26 13:59"`` -> ``"↺ Sat 13:59"``
    (design wave 2, spec §3). The instant is upstream's, read back by
    :func:`_reset_clock_epoch` and printed by :func:`render.reset_mark` — the
    same re-expression precedent :func:`_scoped_fleet_heading` uses; only the
    spelling changes. A string the parser rejects is printed verbatim after the
    glyph (``"↺ soon"``) rather than guessed at; empty is ``""`` (SPEC 4.3).
    """
    text = (raw or "").strip()
    if not text:
        return ""
    when = time.time() if now is None else now
    epoch = _reset_clock_epoch(text, when)
    if epoch is None:
        return f"{render.TITLE_RESET_GLYPH} {text}"
    return render.reset_mark(epoch, when)


plan_label = render.plan_label
"""``pro`` -> ``Pro``, ``self_serve_business_prolite`` -> ``Business``, any
other plan verbatim (UX-9). Lives in :mod:`render` beside the other pure
display maps; re-exported here, where the menu builders use it."""


_WINDOW_KEYS: Final[dict[str, str]] = {"5h": "five_hour", "7d": "seven_day"}
"""Display label -> the key ``pace_ahead``/``expired_windows`` use. A scoped
window's key is its reported name, so it maps to itself (``.get(n, n)``)."""


def _binding_window(
    row: AccountRow | None, models: Sequence[str] = ()
) -> tuple[str, float] | None:  # UX-1b
    """``(label, pct)`` of the window the autoswitch engine binds *row* on.

    A mirror of ``claude_swap.oauth.relevant_windows`` + max — the engine's
    single canonical window source: always the 5-hour (``"5h"``) and 7-day
    (``"7d"``) windows, plus every scoped window *models* names (matched
    case-insensitively; ``"all"`` names every one). ``models == ()`` is
    max(5h, 7d). The highest reported one binds; the 5-hour window wins a tie,
    so a 5h-bound title renders exactly as it did before this existed.
    A window in ``row.expired_windows`` never binds: its reset already passed,
    so its figure describes a window that has ENDED (2026-09-25: a slot's
    Sep 12 ``5h 88%`` would otherwise hold the title at the wall and cost the
    fleet a room). ``None`` when the row reports none of them live.
    """
    if row is None:
        return None
    dead = set(getattr(row, "expired_windows", ()) or ())
    windows: list[tuple[str, float]] = []
    for label, pct in (("5h", row.five_hour_pct), ("7d", row.seven_day_pct)):
        if pct is not None and _WINDOW_KEYS[label] not in dead:
            windows.append((label, float(pct)))
    if models:
        wanted = {str(name).lower() for name in models}
        match_all = "all" in wanted
        for name, pct in row.scoped_windows:
            if pct is None or name in dead:
                continue
            if match_all or name.lower() in wanted:
                windows.append((name, float(pct)))
    if not windows:
        return None
    best = windows[0]
    for window in windows[1:]:
        if window[1] > best[1]:
            best = window
    return best


def _window_reset(row: AccountRow, label: str) -> str | None:
    """The verbatim reset string for one window, by its display label."""
    if label == "5h":
        return row.five_hour_resets_at
    if label == "7d":
        return row.seven_day_resets_at
    return next((r for name, r in row.scoped_resets_at if name == label), None)


def _window_reset_marks(row: AccountRow, now: float, *, skip: str | None = None) -> list[str]:
    """The row's OTHER reset times, ``5h 31% ↺ 18:29``: 5h, 7d, then scoped.

    *skip* is the window a row already draws beside its bar, with its reset.
    A window resetting at that same minute (a weekly Fable window beside a
    weekly 7d one) adds no new time, one with no reset (an idle 5-hour window)
    has none to add, and an ENDED one's reset is already past (swap-1): all
    three are left out, so each distinct reset time is listed once.
    """
    dead = set(row.expired_windows or ())
    resets = dict(row.scoped_resets_at)
    windows = [
        ("5h", "five_hour", row.five_hour_pct, row.five_hour_resets_at),
        ("7d", "seven_day", row.seven_day_pct, row.seven_day_resets_at),
        *((name, name, pct, resets.get(name)) for name, pct in row.scoped_windows),
    ]
    shown = _reset_mark_text(_window_reset(row, skip), now) if skip else ""
    marks: list[str] = []
    for label, key, pct, raw in windows:
        if label == skip or pct is None or key in dead:
            continue
        mark = _reset_mark_text(raw, now)
        if mark and mark != shown:
            marks.append(f"{label} {format_pct(pct)} {mark}")
    return marks


_PERSONAL_PLANS: Final = ("claude_max", "claude_pro")
_CORPORATE_PLANS: Final = ("claude_team", "claude_enterprise")


def _login_siblings(accounts: Sequence[AccountRow], row: AccountRow) -> tuple[AccountRow, ...]:
    """The OTHER Claude slots signed in with *row*'s email, in list order.

    One login can hold several subscriptions - a personal Max org and a company
    Team org under the same address - and claude-swap keeps one slot per
    (email, organisation). Emails compare case-insensitively.
    """
    email = (row.email or "").strip().lower()
    if row.vendor != VENDOR_CLAUDE or not email:
        return ()
    return tuple(
        other
        for other in accounts
        if other.slot != row.slot
        and other.vendor == VENDOR_CLAUDE
        and (other.email or "").strip().lower() == email
    )


def _subscription_kind(row: AccountRow) -> str:
    """``personal`` or ``corporate``, from a Claude row's plan; else ``""``."""
    plan = row.plan_type or ""
    if plan.startswith(_CORPORATE_PLANS):
        return "corporate"
    if plan.startswith(_PERSONAL_PLANS):
        return "personal"
    return ""


def _claude_plan_text(accounts: Sequence[AccountRow], row: AccountRow) -> str:
    """The plan beside a Claude name, ``Max 20x``; ``Max 20x · personal`` when
    the same login holds another slot, so its subscriptions read apart."""
    kind = _subscription_kind(row) if _login_siblings(accounts, row) else ""
    return " · ".join(part for part in (plan_label(row.plan_type), kind) if part)


def _same_login_note(accounts: Sequence[AccountRow], row: AccountRow) -> str:
    """``same login as team`` when *row*'s email holds another slot, else ``""``."""
    siblings = _login_siblings(accounts, row)
    if not siblings:
        return ""
    return "same login as " + ", ".join(_display_name(other) for other in siblings)


def _subscription_caption(accounts: Sequence[AccountRow], row: AccountRow) -> str:
    """``corporate · pat@`` for a slot whose login holds another one: which
    subscription this is, and whose - the same ``name@`` on two rows is what
    reads as one account. Falls back to :func:`_same_login_note` when the plan
    does not say which kind; ``""`` for a login with a single slot."""
    if not _login_siblings(accounts, row):
        return ""
    kind = _subscription_kind(row)
    if not kind:
        return _same_login_note(accounts, row)
    return f"{kind} · {_email_local(row.email, 16)}@"


def _account_status_note(row: AccountRow, note: str = "", note_kind: str = "") -> str:
    """``⚠ relogin · last seen 3d ago`` / ``disabled`` / ``""`` (UX-2, UX-4).

    The account header's short statement of why this slot is not an ordinary
    one. A derived-usage note is shown in :func:`_title_note`'s short form —
    the full remedy prose lives once, in the top alert line — followed by the
    age of the read the bars come from, in claude-swap's own ``last seen …
    ago`` wording (``switcher.last_seen_note``). A ``cswap disable``d slot
    says so. Empty for every other row, which keeps them byte-for-byte.
    """
    parts: list[str] = []
    if note:
        parts.append(_title_note(note, note_kind))
        if row.usage_age_seconds is not None:
            parts.append(f"last seen {_age_label(row.usage_age_seconds)} ago")
    if getattr(row, "disabled", False):
        parts.append("disabled")
    return " · ".join(parts)


def _money(amount: float, currency: str | None) -> str:
    """``$480.00`` for USD; any other currency is printed VERBATIM as a code
    after the figure (``10.50 EUR``) — never a ``$`` we were not given."""
    code = (currency or "").strip()
    if code.upper() == "USD":
        return f"${amount:,.2f}"
    return f"{amount:,.2f} {code}".rstrip()


def _spend_of(row: AccountRow) -> tuple[float, float, str | None] | None:
    """``(used, limit, currency)`` of the row's extra-usage spend, or ``None``.

    Read with ``getattr`` because ``AccountRow.spend_*`` is added by the
    adapter lane (F2a); a row without them, or with no limit, has no line.
    """
    used = getattr(row, "spend_used", None)
    limit = getattr(row, "spend_limit", None)
    if isinstance(used, bool) or isinstance(limit, bool):
        return None
    if not isinstance(used, (int, float)) or not isinstance(limit, (int, float)):
        return None
    currency = getattr(row, "spend_currency", None)
    return float(used), float(limit), currency if isinstance(currency, str) else None


def _spend_pct(row: AccountRow) -> float | None:
    pct = getattr(row, "spend_pct", None)
    return float(pct) if isinstance(pct, (int, float)) and not isinstance(pct, bool) else None


def _spend_reset_label(raw: Any) -> str:
    """The extra-usage reset as a local clock, or the string verbatim.

    An ISO instant is re-expressed the way claude-swap renders every other
    reset (``reset_clock_string``: ``20:39`` same-day, else ``Jul 5 08:59``);
    anything else is printed as given (SPEC 4.3)."""
    if not isinstance(raw, str) or not raw.strip():
        return ""
    text = raw.strip()
    try:
        when = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return text
    if when.tzinfo is None:
        return text
    try:
        local = when.astimezone()
        today = dt.datetime.now().astimezone().date()
    except (OSError, OverflowError, ValueError):  # pragma: no cover
        return text
    if local.date() == today:
        return local.strftime("%H:%M")
    return f"{local:%b} {local.day} {local:%H:%M}"


def _account_row_label(
    row: AccountRow,
    name_width: int = 10,
    *,
    status: str = "",
    noted: bool = False,
    reset_style: str = "classic",
    now: float | None = None,
) -> str:
    """One account line (SPEC 4.2).

    ``2 vlad       5h  19% - 7d 33% - Fable  65%  resets 14:20``

    Every scoped window the API reported is rendered, in order; nothing
    hardcodes that there is exactly one (contract note on ``scoped_windows``).

    This is the plain title VoiceOver reads, so it says what the attributed
    block draws: an expired window and every window of a *noted* slot carry
    no ``(!)`` (their bars are dim), the extra-usage spend is appended, and
    *status* (:func:`_account_status_note`) closes the line — for a noted slot
    it carries the age, so the ``(usage … old)`` suffix is not repeated.
    """
    expired = set(getattr(row, "expired_windows", ()) or ())

    def _mark(key: str, pct: float | None) -> str:
        return "" if noted or key in expired else _attention(pct)

    windows = [
        f"5h {format_pct(row.five_hour_pct):>4}{_mark('five_hour', row.five_hour_pct)}",
        f"7d {format_pct(row.seven_day_pct):>4}{_mark('seven_day', row.seven_day_pct)}",
    ]
    for name, pct in row.scoped_windows:
        windows.append(f"{name} {format_pct(pct):>4}{_mark(name, pct)}")
    label = f"{row.slot} {_display_name(row):<{name_width}} " + "  · ".join(windows)
    reset = _primary_reset(row)
    if reset:
        if reset_style == "mark":
            label = f"{label}  {_reset_mark_text(reset, now)}"
        else:
            label = f"{label}  resets {reset}"
    if row.usage_is_stale and not noted:
        label = f"{label}  (usage {_age_label(row.usage_age_seconds)} old)"
    spend = _spend_of(row)
    if spend is not None:
        used, limit, currency = spend
        pct = _spend_pct(row)
        tail = f" {format_pct(pct)}" if pct is not None else ""
        label = f"{label}  · extra {_money(used, currency)} / {_money(limit, currency)}{tail}"
    if status:
        label = f"{label}  {status}"
    return label


_VERY_STALE_SWITCH_SECONDS: Final[float] = 12.0 * 3600.0
"""Standby usage readings older than 12 hours have rolled past multiple 5h
windows without a live poll, so they rank behind fresher standby seats."""


def _switch_targets(accounts: Sequence[AccountRow]) -> tuple[AccountRow, ...]:
    """Rows the operator can switch TO, most headroom first (switch-ux).

    Filtered on ``switchable`` and not ``is_active``: ``switchable`` is the
    only thing that makes a row clickable (contract on ``AccountRow``), so a
    read-only pseudo-account can never reach the submenu.

    Ordered by :attr:`AccountRow.max_pct` ascending — the HIGHEST window the
    API reported for that account, which is the one that will refuse work
    first. Ranking on the 5-hour window alone put an account at 5h 10% /
    7d 100% at the top of the list while the Accounts section two blocks
    above marked its weekly window ``(!)``; headroom is the *minimum* across
    windows, so the ranking has to be too. The 5-hour window breaks ties
    (it is the one a user acts on), then the slot.

    Very-stale standby rows (``usage_age_seconds > 12h``) sort behind fresher
    standby rows so a days-old unpolled reading whose 5h window expired never
    outranks a live standby seat with verified headroom.

    A row whose windows the API did not report at all sorts AFTER every row
    that has numbers: "not reported" is not "empty", and guessing it is free
    headroom would send the operator onto an account nobody can vouch for.

    The reset time is *displayed* on the row, never ranked on: the strings
    are upstream's verbatim clock (``"10:59"``, or ``"Aug 24 14:50"`` when
    the reset is not today — see ``SwapAccountSource._reset_clock``), so
    comparing them as text is wrong across midnight (``"00:30"`` sorts before
    ``"23:50"`` though it resets later) and wrong across the date form. The
    countdown upstream parsed is not on the row, so there is nothing honest
    to sort by here (SPEC 4.3) — see the hand-off note about carrying
    ``five_hour_resets_in`` if the reset should ever be a ranking key.
    """
    targets = [
        row
        for row in accounts
        if not row.is_active and getattr(row, "switchable", True)
    ]

    # A `cswap disable`d slot sorts LAST (UX-2, 2026-09-25): its windows read
    # emptiest precisely because the engine never uses it, so ranking it on
    # headroom put it at the top of the list. It stays a valid explicit target.
    def _key(row: AccountRow) -> tuple[bool, bool, bool, float, bool, float, int]:
        worst = row.max_pct
        five = row.five_hour_pct
        age = getattr(row, "usage_age_seconds", None)
        very_stale = age is not None and float(age) > _VERY_STALE_SWITCH_SECONDS
        return (
            bool(getattr(row, "disabled", False)),
            worst is None,
            very_stale,
            worst if worst is not None else 0.0,
            five is None,
            five if five is not None else 0.0,
            row.slot,
        )

    return tuple(sorted(targets, key=_key))


def _switch_target_label(
    row: AccountRow,
    name_width: int = 8,
    *,
    reset_style: str = "classic",
    now: float | None = None,
) -> str:
    """``"3 podol    5h 100% (!) ↺00:00 · 7d 20% · Fable 40% (at limit)"``.

    Before switch-ux this row carried the 5-hour percentage alone, so on a
    night when all four accounts read 100% (2026-09-01) the operator had
    nothing to choose by - the staggered resets and the weekly windows were
    the whole decision and none of them were on screen.

    Reset strings are verbatim (SPEC 4.3); a window the API did not report
    renders an em dash, never ``0%``. Every window carries the same
    :func:`_attention` ``(!)`` marker :func:`_account_row_label` puts on it,
    ``(at limit)`` is :attr:`AccountRow.needs_attention` (ANY window at or
    over :data:`ATTENTION_PCT`, not just the 5-hour one), and a stale read
    carries its age exactly as the account row does — this submenu is where
    the target is chosen, so a three-hour-old read must not render as live
    data. Reusing those helpers is what keeps the two surfaces from
    disagreeing about the same account.

    The row stays clickable at any percentage: a manual switch is an
    operator override by design.
    """
    five = f"5h {format_pct(row.five_hour_pct)}{_attention(row.five_hour_pct)}"
    if row.five_hour_resets_at:
        if reset_style == "mark":
            five = f"{five} {_reset_mark_text(row.five_hour_resets_at, now)}"
        else:
            five = f"{five} ↺{row.five_hour_resets_at}"
    windows = [five, f"7d {format_pct(row.seven_day_pct)}{_attention(row.seven_day_pct)}"]
    windows.extend(
        f"{name} {format_pct(pct)}{_attention(pct)}" for name, pct in row.scoped_windows
    )
    label = f"{row.slot} {_display_name(row):<{name_width}} " + " · ".join(windows)
    if row.needs_attention:
        label = f"{label} (at limit)"
    if row.usage_is_stale:
        label = f"{label}  (usage {_age_label(row.usage_age_seconds)} old)"
    if getattr(row, "disabled", False):
        # Out of auto-rotation (`cswap disable`); still clickable by design.
        label = f"{label}  (disabled)"
    return label


# -- fleet formatters (W3) ---------------------------------------------------


def _short_path(cwd: str) -> str:
    """``/Users/me/Desktop`` -> ``~/Desktop``. Abbreviation only.

    The home prefix is the one substitution allowed here: everything else about
    the path is printed exactly as the session reported it (SPEC 4.3), and the
    submenu carries the unabbreviated string as its first line.
    """
    if not cwd:
        return "(no directory)"
    home = os.path.expanduser("~")
    if home and (cwd == home or cwd.startswith(home + os.sep)):
        return "~" + cwd[len(home) :]
    return cwd


def _slot_name(slot: int | None, names: dict[int, str]) -> str:
    """Display name for *slot*, or a slot label when there is no row for it."""
    if slot is None:
        return ""
    return names.get(slot) or f"slot {slot}"


def _fleet_heading(rows: Sequence[Any], names: dict[int, str], *, scanned: bool = True) -> str:
    """``Sessions - 4 on main (default login) . 0 pinned``.

    The count that matters is the first one: sessions sharing the default login
    share one 5-hour window, so four of them drain it four times as fast.
    """
    default_rows = [row for row in rows if not row.pinned]
    pinned = len(rows) - len(default_rows)
    slots = {row.slot for row in default_rows if row.slot is not None}
    if not default_rows:
        left = "0 on the default login"
    elif len(slots) == 1:
        left = f"{len(default_rows)} on {_slot_name(next(iter(slots)), names)} (default login)"
    else:
        # Either no active slot is known, or the pass straddled a switch. Say
        # how many there are and stop - naming one of them would be a guess.
        left = f"{len(default_rows)} on the default login"
    # "0 pinned" is a claim about directories we may not have read: only a
    # completed profile scan earns the count (SPEC 4.3).
    tail = f" · {pinned} pinned" if scanned else ""
    return f"Sessions — {left}{tail}"


def _session_row_label(row: Any, names: dict[int, str]) -> str:
    """``  ● obsidian-2d   ~/Desktop/Obsidian   busy   → main (default)``.

    Name and status are verbatim and simply absent when the registry did not
    report them. The arrow is the attribution: ``(pinned)`` cannot move on a
    switch, ``(default)`` follows every switch, and a directory pin that has
    not taken effect yet is stated as such rather than as the current login.
    """
    parts: list[str] = []
    if row.name:
        parts.append(row.name)
    parts.append(_short_path(row.cwd))
    if row.status:
        parts.append(row.status)
    who = _slot_name(row.slot, names)
    if who:
        parts.append(f"→ {who} ({'pinned' if row.pinned else 'default'})")
    if row.mapped_slot is not None or row.mapped_email:
        target = _slot_name(row.mapped_slot, names) or row.mapped_email
        parts.append(f"(mapped → {target}, next launch)")
    return "  ● " + "   ".join(parts)


def _cost_row_label(label: str, value: str, extra: str = "") -> str:
    """``"  Today                     $12.40"`` (SPEC 4.2)."""
    text = f"  {label:<11}{value:>11}"
    return f"{text}   {extra}" if extra else text


def _model_row_label(display_name: str, tokens: int, usd: float) -> str:
    """``"  Fable 5      41.2M tok    $8.90"`` (SPEC 4.2)."""
    return f"  {display_name:<13}{format_tokens(tokens) + ' tok':>11}{format_usd(usd):>10}"


MODEL_ROW_WIDTH = 36
"""Rendered width of :func:`_model_row_label` (2 + 13 + 11 + 10).

Named so the vendor group heading can right-align its subtotal on the same
edge as the model rows underneath it, instead of two constants drifting apart.
"""


def _attribution_row_label(label: str, tokens: int, usd: float) -> str:
    """``"  cc-usage-widget      41.2M tok    $8.90"`` (roadmap item 6).

    Same right edge as :func:`_model_row_label` so the Cost section stays one
    column, and a wider name field because a project or a session is named by a
    human and a model is named by a vendor. Over-long names are cut with an
    ellipsis rather than allowed to push the money off the edge - a truncated
    name is readable, a wrapped row is not.
    """
    text = label if len(label) <= _ATTRIBUTION_NAME_WIDTH else (
        label[: _ATTRIBUTION_NAME_WIDTH - 1] + "…"
    )
    return (
        f"  {text:<{_ATTRIBUTION_NAME_WIDTH}}"
        f"{format_tokens(tokens) + ' tok':>10}{format_usd(usd):>10}"
    )


_ATTRIBUTION_NAME_WIDTH = 24
"""Characters of a project or session name a row shows.

Wider than :func:`_model_row_label`'s 13 on purpose: ``5909f788 · cc-usage-widget``
is 26 characters and a session row that cut it at a model column's width would
show the id and lose the project, which is the half a person recognises.
"""

_ATTRIBUTION_ROW_WIDTH = 2 + _ATTRIBUTION_NAME_WIDTH + 10 + 10
"""Rendered width of :func:`_attribution_row_label`, so its heading can align
its subtotal on the same edge (the reason :data:`MODEL_ROW_WIDTH` exists)."""


def _attribution_group_label(name: str, usd: float) -> str:
    """``"  ── today by project ─────────         $15.44"`` (roadmap item 6)."""
    left = f"  ── {name} ".ljust(_ATTRIBUTION_ROW_WIDTH - 10, "─")
    return f"{left}{format_usd(usd):>10}"


def _vendor_group_label(name: str, usd: float) -> str:
    """``"  ── Codex ──────────────────     $3.30"`` (SPEC-CODEX 5.2).

    Replaces the single ``── by model ──`` rule when more than one vendor used
    tokens today. It costs one line per vendor and makes every model row below
    it attributable at a glance without widening the (already dense) rows
    themselves — which is why the vendor is a *heading* and not a per-row tag.
    """
    left = f"  ── {name} ".ljust(MODEL_ROW_WIDTH - 10, "─")
    return f"{left}{format_usd(usd):>10}"


def _quota_windows(
    row: AccountRow, *, reset_style: str = "classic", now: float | None = None
) -> list[tuple[str, float | None, str, bool]]:
    """``(label, pct, reset note, expired)`` for every window a quota row reports.

    ``expired`` is True when the source marked the window's reset instant as
    already passed (``AccountRow.expired_windows``): the percentage then
    belongs to a window that has ENDED and must render as stale — dimmed, no
    live ``(!)`` — instead of as a current reading (the 2026-08-17..21 Codex
    incident kept ``100% (!) resets Aug 20`` on screen a day after Aug 20).

    The label is **derived from the window's width**
    (:func:`~cc_usage_widget.render.window_minutes_label`), never hardcoded:
    Codex's ``rate_limits.primary`` is a 10,080-minute window and therefore
    reads ``weekly``, and a future window of some other width would name itself
    correctly instead of being mislabelled (SPEC-CODEX 1).

    ``window_minutes`` is read off the row when a source chose to carry it, so
    a richer row wins; otherwise the width is the one the contract fixes for
    the slot the figure arrived in — ``seven_day_pct`` is documented as the
    landing slot for the weekly primary window, and a source is forbidden from
    putting any other width there.

    A window the source did not report is **omitted**, not rendered as a bar at
    ``--``: a Codex block has no 5-hour window at all, and a placeholder row
    for it would imply a quota that does not exist.
    """
    minutes = getattr(row, "window_minutes", None)
    dead = getattr(row, "expired_windows", ()) or ()

    def _note(key: str) -> str:
        if reset_style == "mark" and key in dead:
            # The source's note for an ended window is ``overdue (<clock>)``;
            # the glance layout's one word for it is ``↺ overdue``.
            return render.RESET_MARK_OVERDUE
        return _reset_note(row, key, reset_style, now)

    windows: list[tuple[str, float | None, str, bool]] = []
    if row.five_hour_pct is not None:
        label = render.window_minutes_label(FIVE_HOUR_WINDOW_MINUTES) or "5h"
        windows.append((label, row.five_hour_pct, _note("five_hour"), "five_hour" in dead))
    if row.seven_day_pct is not None:
        width = minutes if minutes else CODEX_WINDOW_MINUTES_WEEKLY
        label = render.window_minutes_label(width) or "7d"
        windows.append((label, row.seven_day_pct, _note("seven_day"), "seven_day" in dead))
    for name, pct in row.scoped_windows:
        if pct is not None:
            windows.append((name, pct, _note(name), name in dead))
    return windows


def _quota_note(row: AccountRow) -> tuple[str, str]:
    """``(note, kind)`` for one quota row's header — at most ONE note.

    Two candidates compete and they must never both be shown (SPEC 4.3):

    * ``attention_note`` — a standing verdict (``relogin``, ``no access``,
      ``rate limited``, ``offline``, ``awaiting first reading``) that has
      already REPLACED the figures upstream, in ``codex_accounts.py``;
    * the age note — "this number is old", which is only meaningful about a
      number that is still on screen.

    The verdict outranks the age, because on a row whose credential is dead
    "``2h old``" is the less true of the two sentences: the reading is not
    merely stale, it is not coming back until the user logs in. The age is not
    lost — the verdict's own row still carries ``usage_age_seconds`` — it just
    stops being the headline.

    The kind is carried through verbatim for :data:`render.NOTE_KIND_COLORS`;
    an age note has no kind, which is exactly how it was drawn before
    SPEC-CODEX 6 (dim).
    """
    note = getattr(row, "attention_note", "") or ""
    if note:
        return note, getattr(row, "attention_kind", "") or ""
    if row.usage_is_stale:
        return f"{_age_label(row.usage_age_seconds)} old", ""
    return "", ""


_ALARM_KINDS = ("warn", "crit")
"""``attention_kind`` values that reach the menu bar (SPEC-CODEX 6).

``info`` deliberately does not: a ``relogin in 1d 4h`` countdown or an
``awaiting first reading`` is a thing to notice in the menu, not a standing
problem worth a glyph in a bar that has room for five components."""


def _quota_alarm(row: AccountRow) -> bool:
    """True when this quota row carries a standing problem, by KIND.

    Never by wording: classifying on the prose is what once demoted a re-login
    warning when upstream reworded it (2026-08-26, ``_title_note``).
    """
    if not getattr(row, "attention_note", ""):
        return False
    if getattr(row, "attention_kind", "") not in _ALARM_KINDS:
        return False
    # Kind plus structure: a warn sentinel has already REPLACED the figures
    # upstream (codex_accounts withholds the bars), so a row that still carries
    # a figure is a ``capped`` plan - the number is the point, and the title
    # keeps ``C100%`` rather than an alarm glyph that hides it.
    return not _quota_windows(row)


def _quota_row_label(
    row: AccountRow,
    *,
    reset_style: str = "classic",
    plan_style: str = "raw",
    now: float | None = None,
) -> str:
    """One-line plain fallback for a quota block.

    ``Codex (pro)   weekly  12%  resets Aug 21 14:00``
    ``belkins work (business) · active   weekly  61%  (relogin in 1d 4h)``

    This is what VoiceOver reads and what shows if attributed rendering is
    unavailable, so it must carry every figure the bar block does — including
    the ``· active`` marker and the standing note, which on a sentinel row are
    the only content there is (SPEC-CODEX 6).
    """
    head = row.alias or vendor_label(row.vendor)
    plan = plan_label(row.plan_type) if plan_style == "label" else row.plan_type
    if plan:
        head = f"{head} ({plan})"
    if row.is_active:
        # Same wording as the attributed header (`render.quota_header`), so the
        # fallback and the bar block cannot disagree about which login is live.
        head = f"{head} · active"
    parts = [
        # An expired window never carries the live "(!)": its percentage is a
        # fact about a window that has ended, and the overdue reset note (via
        # `_primary_reset` below) is what tells the user why.
        f"{label} {format_pct(pct):>4}{'' if expired else _attention(pct)}"
        for label, pct, _note, expired in _quota_windows(row)
    ]
    text = f"{head}   " + "  · ".join(parts) if parts else head
    reset = _primary_reset(row)
    if reset_style == "mark":
        mark = _quota_reset_mark(row, now)
        if mark:
            text = f"{text}  {mark}"
    elif reset:
        text = f"{text}  resets {reset}"
    note, _kind = _quota_note(row)
    if note:
        # Same single note the attributed header carries
        # (`_decorate_quota_item` via `_quota_note`), so the fallback really
        # does say everything the bar block says.
        text = f"{text}  ({note})"
    detail = _codex_login.relogin_detail(row) if _codex_login is not None else ""
    if detail:
        # CX-7b: the same dim line `_decorate_quota_item` draws (VoiceOver parity).
        text = f"{text}  · {detail}"
    for line in getattr(row, "info_notes", ()) or ():
        # The dim lines of the bar block, flattened (roadmap 10/11/12). They
        # are facts, not verdicts, so they follow the note rather than
        # competing with it - and VoiceOver reads the same sentence the
        # attributed block draws.
        text = f"{text}  · {line}"
    return text


def _quota_reset_mark(row: AccountRow, now: float | None = None) -> str:
    """The glance layout's reset mark for a quota row's plan window.

    From the row's own EPOCH (``soonest_reset_at``) when the source carried
    one — the live Codex rows — else upstream's display string read back
    (the transcript row). An ended weekly window is ``↺ overdue``.
    """
    when = time.time() if now is None else now
    if "seven_day" in (getattr(row, "expired_windows", ()) or ()):
        return render.RESET_MARK_OVERDUE
    epoch = getattr(row, "soonest_reset_at", None)
    if epoch is not None:
        return render.reset_mark(epoch, when)
    return _reset_mark_text(_primary_reset(row), when)


class _CodexFleetParts(NamedTuple):
    """The facts behind the Codex fleet line, before any wording (design wave 2).

    One source for three surfaces: the classic heading
    (:func:`_codex_fleet_heading`), the glance layout's Codex section header,
    and the Codex card's second line — so they cannot disagree.
    """

    room: int
    total: int
    next_at: float | None
    next_alias: str
    resets: str


def _codex_fleet_parts(rows: Sequence[AccountRow], *, now: float) -> _CodexFleetParts | None:
    """The counts :func:`_codex_fleet_heading` prints, or ``None`` with no live row.

    ``resets`` is ``"1 reset usable"`` / ``"2 resets banked"`` / ``""``;
    ``next_at`` is the soonest FUTURE reset among the capped rows, or ``None``
    (then ``next_alias`` is ``""``). The rules are the heading's, unchanged —
    see its docstring.
    """
    live = [row for row in rows if row.vendor != VENDOR_CLAUDE and row.slot < 0]
    if not live:
        return None
    enabled = [row for row in live if not getattr(row, "disabled", False)]
    resets = ""
    for field_name, word in (
        ("reset_credits_usable", "usable"),
        ("reset_credits_available", "banked"),
    ):
        total = sum(getattr(row, field_name, None) or 0 for row in enabled)
        if total > 0:
            resets = f"{total} reset{'' if total == 1 else 's'} {word}"
            break
    room = sum(
        1
        for row in live
        if getattr(row, "attention_kind", "") not in _ALARM_KINDS
        and row.seven_day_pct is not None
        and row.seven_day_pct < 100.0
    )
    capped = [
        row
        for row in live
        if getattr(row, "soonest_reset_at", None) is not None
        # A reset instant that has already passed is not a door about to open:
        # the source has simply not re-read that account yet, and "next Sat
        # 09:00" over a Saturday that has been and gone sends the operator to a
        # login that is still at the wall. Dropped here as well as in
        # `render.fleet_reset_label` so the choice of the SOONEST row is made
        # among rows that still have a future - otherwise a stale epoch would
        # win the `min` and silence the line for the accounts that do reopen.
        and row.soonest_reset_at > now
        and (
            getattr(row, "attention_kind", "") == "crit"
            or (row.seven_day_pct is not None and row.seven_day_pct >= 100.0)
        )
    ]
    next_at: float | None = None
    next_alias = ""
    if capped:
        soonest = min(capped, key=lambda row: row.soonest_reset_at)
        next_at = soonest.soonest_reset_at
        next_alias = soonest.alias or vendor_label(soonest.vendor)
    return _CodexFleetParts(room, len(live), next_at, next_alias, resets)


def _codex_fleet_heading(rows: Sequence[AccountRow], *, now: float) -> str:
    """``Codex 0/4 · next Sat 09:00 (vlad)`` — the Codex block's fleet line.

    The twin of the Claude title suffix (``_title_fleet``), and it answers the
    same two questions at the moment they are asked: **how many of my logins
    still have room**, and **when does the next one open**. Four accounts all
    at 100 % is exactly the state this widget was built for, and before this
    line the only way to answer either question was to read four bars.

    Nothing is derived beyond the rows' own numbers (SPEC 4.3):

    * ``N`` counts rows whose weekly percentage is **known** and below 100 and
      which carry no ``warn``/``crit`` verdict. A withheld figure (stale past
      6 h, or a sentinel) is not room: the last good number can be hours old,
      and advertising it as a free account is how an operator gets sent to a
      dead login. Such a row still counts in ``M`` — it exists, it just is not
      room;
    * ``next`` is the soonest **future** ``soonest_reset_at`` among the rows
      that are at the wall, formatted by :func:`render.fleet_reset_label` from
      the epoch the source anchored at its read. When no capped row reports a
      reset still ahead of us the half is simply absent — there is no default
      to fall back on, and a reset already in the past is not one;
    * the alias is the row's own, so the answer is actionable: ``next Sat
      09:00 (vlad)`` names the account to switch to, which a bare time does not.

    Only LIVE per-account rows (negative slots) are counted. The
    transcript-derived row (slot 0) describes whichever login wrote the logs
    and has no identity, so counting it would put a "1/1" over a machine that
    has no fleet at all — and it is what a Codex-only, live-quota-off install
    shows, which must stay byte-for-byte as it was.
    """
    parts = _codex_fleet_parts(rows, now=now)
    if parts is None:
        return ""
    # Composed from `_codex_fleet_parts` (design wave 2) so the glance
    # layout's section header and card cannot drift from this line. Reset
    # credits (display only): `` · 1 reset usable`` outranks `` · 2 resets
    # banked``; unknown (None) and 0 add nothing. A reset instant already in
    # the past is not a door about to open, so it never becomes ``next``.
    live = [row for row in rows if row.vendor != VENDOR_CLAUDE and row.slot < 0]
    heading = f"{vendor_label(live[0].vendor)} {parts.room}/{parts.total}"
    resets = f" · {parts.resets}" if parts.resets else ""
    clock = render.fleet_reset_label(parts.next_at, now) if parts.next_at is not None else ""
    if not clock:
        return heading + resets
    return f"{heading} · next {clock} ({parts.next_alias}){resets}"


def _reset_clock_epoch(text: str | None, now: float) -> float | None:
    """Epoch of a claude-swap reset clock or ISO-8601 timestamp, or ``None``.

    claude-swap renders a reset as ``"20:39"`` when it falls today, as
    ``"Jul 5 08:59"`` otherwise (``oauth.reset_clock_string``, local time),
    or as an ISO-8601 instant (``"2026-11-30T16:00:00Z"``). Bare ``HH:MM``
    stays on *now*'s local calendar day (so past-today clocks remain rolled
    for fleet-room calculations); ISO-8601, weekday, ``Tom HH:MM``, and
    calendar strings delegate to :func:`cc_usage_widget.resets.parse_reset_epoch`.
    """
    raw = (text or "").strip()
    if not raw:
        return None
    try:
        base = dt.datetime.fromtimestamp(now)
    except (OSError, OverflowError, ValueError):  # pragma: no cover
        return None
    minutes = CCUsageWidgetApp._clock_minutes(raw)
    if minutes is not None:
        when = base.replace(hour=minutes // 60, minute=minutes % 60, second=0, microsecond=0)
        return when.timestamp()
    try:
        from .resets import parse_reset_epoch

        parsed = parse_reset_epoch(raw, now=now)
        if parsed is not None:
            return parsed
    except Exception:
        pass
    # Fallback when `resets` is masked/unavailable: handle ISO-8601 and `%b %d %H:%M`.
    try:
        iso_text = raw[:-1] + "+00:00" if raw.endswith(("Z", "z")) else raw
        parsed_dt = dt.datetime.fromisoformat(iso_text)
        if parsed_dt.tzinfo is None:
            return parsed_dt.timestamp()
        return parsed_dt.timestamp()
    except ValueError:
        pass
    try:
        when = dt.datetime.strptime(f"{base.year} {raw}", "%Y %b %d %H:%M")
    except ValueError:
        return None
    if when < base - dt.timedelta(days=183):
        try:
            when = when.replace(year=base.year + 1)
        except ValueError:  # Feb 29 into a common year
            return None
    return when.timestamp()


def _scoped_fleet_heading(
    rows: Sequence[AccountRow],
    *,
    name: str,
    now: float,
    notes: Any = (),
) -> str:  # F4
    """``Fable 2/5 · next Tue 09:00`` — one scoped window's fleet line.

    The 2026-09-22 Fable run-out killed every Fable-pinned stage, and nothing
    in the menu answered "how many of my logins still have Fable, and when
    does the next one open" without reading five bars. Same two questions as
    :func:`_codex_fleet_heading`, over the claude-swap rows:

    * ``M`` counts rows that are switchable, not ``cswap disable``d, carry no
      derived-usage note (*notes*, keyed by slot — the stored figures of a
      noted slot are last-good values nobody can vouch for) and REPORT the
      *name* window. A disabled or noted slot is simply not in the fleet the
      engine can use, so it is in neither number;
    * ``N`` counts those not at :data:`ATTENTION_PCT`. A full window whose
      reset has already passed rolled over (the ``expired_windows`` mark, or
      a reset clock in the past) — the adapter's roll path
      (``menubar._rolled_weekly_window``) treats it as reset to 0, and so
      does this count, so a past-reset 100% is room, not full;
    * ``next`` is the soonest FUTURE reset among the full rows, read back from
      upstream's clock by :func:`_reset_clock_epoch` and printed by
      :func:`render.fleet_reset_label`. No readable future reset, no ``next``.

    ``""`` when no counted row reports the window (a machine without scoped
    windows, a Codex-only machine).
    """
    counted = [
        row
        for row in rows
        if row.vendor == VENDOR_CLAUDE
        and getattr(row, "switchable", True)
        and not getattr(row, "disabled", False)
        and row.slot not in notes
        and row.scoped_pct(name) is not None
    ]
    if not counted:
        return ""
    room = 0
    full_resets: list[float] = []
    for row in counted:
        pct = row.scoped_pct(name)
        epoch = _reset_clock_epoch(_window_reset(row, name), now)
        rolled = name in (getattr(row, "expired_windows", ()) or ()) or (
            epoch is not None and epoch <= now
        )
        if pct is not None and pct >= ATTENTION_PCT and not rolled:
            if epoch is not None:
                full_resets.append(epoch)
        else:
            room += 1
    heading = f"{name} {room}/{len(counted)}"
    if not full_resets:
        return heading
    clock = render.fleet_reset_label(min(full_resets), now)
    return f"{heading} · next {clock}" if clock else heading


_WINDOW_LABEL_MAX = 12
"""Widest window label that may set the shared bar column (SPEC-CODEX 6).

``weekly`` (6) and the longest claude-swap scoped name seen to date fit well
inside it, so this clamp changes nothing on today's surfaces; it exists so an
endpoint-named bucket cannot re-indent the whole menu."""


def _window_label_width(rows: Sequence[AccountRow], quota_rows: Sequence[AccountRow]) -> int:
    """Widest window label across **every** block in the menu.

    One vertical edge for the whole surface: without this the Claude bars would
    align with each other and the Codex bar with itself, two columns apart.
    Claude-only menus are unaffected — ``weekly`` only enters the maximum when
    a Codex block is actually present.

    Clamped at :data:`_WINDOW_LABEL_MAX` because with SPEC-CODEX 6 the labels
    are no longer ours: a scoped Codex window is named by the endpoint
    (``GPT-5.3-Codex-Spark``), and one 20-character bucket name would push
    every bar on the surface — Claude's included — twenty columns right. The
    long name still renders in full; it just stops buying padding for everyone
    else. Nothing is truncated, so no figure is hidden.
    """
    widths = [len(name) for row in rows for name, _pct in row.scoped_windows]
    # The clamp applies to the endpoint-named labels only: a claude-swap
    # scoped name is not ours to shorten, and a Claude-only menu must lay out
    # exactly as it did before SPEC-CODEX 6.
    widths += [
        min(len(label), _WINDOW_LABEL_MAX)
        for row in quota_rows
        for label, _pct, _note, _expired in _quota_windows(row)
    ]
    widths.append(2)  # "5h" / "7d"
    return max(widths)


def _visible_quota_rows_of(snapshot: UiSnapshot) -> tuple[AccountRow, ...]:
    """Pure body of :meth:`CCUsageWidgetApp._visible_quota_rows` (see there)."""
    if not snapshot.settings.get("codex_tracking_enabled", True):
        rows = tuple(row for row in snapshot.quota_rows if row.vendor == VENDOR_CLAUDE)
    else:
        rows = tuple(snapshot.quota_rows)
    # The RENDERED note, not the raw field: a live row whose reading aged
    # past CODEX_FETCH_EXPIRE_SECONDS has its bars withheld and no
    # sentinel, and its age note is exactly what it has to say.
    return tuple(row for row in rows if _quota_windows(row) or _quota_note(row)[0])


def _quota_alias(row: AccountRow) -> str:
    return row.alias or vendor_label(row.vendor)


def _quota_head(row: AccountRow) -> str:
    """``belkins work (Business)`` — alias and DISPLAY plan (UX-9)."""
    plan = plan_label(row.plan_type)
    return f"{_quota_alias(row)} ({plan})" if plan else _quota_alias(row)


def _plan_window(row: AccountRow) -> tuple[str, float | None, bool] | None:
    """``(label, pct, expired)`` of a quota row's plan window, or ``None``.

    The weekly ``primary`` window when reported (the figure that answers "how
    much of my subscription is gone"), else the first window the row reports.
    """
    windows = _quota_windows(row)
    if not windows:
        return None
    # `_quota_windows` lists the 5-hour window first when reported, then the
    # weekly one — so the weekly window's index is structural, not a lookup.
    index = 1 if row.seven_day_pct is not None and row.five_hour_pct is not None else 0
    label, pct, _note, expired = windows[index]
    return label, pct, expired


def _reset_badge_text(count: int, word: str = "") -> str:
    """``1 reset`` / ``3 resets`` / ``1 reset usable`` (a Codex row's badge)."""
    text = f"{count} reset{'' if count == 1 else 's'}"
    return f"{text} {word}" if word else text


_PACE_NOTE_PREFIX = "at this pace:"
"""How ``codex_accounts.pace_note`` opens every forecast it writes (our own
wording, not upstream prose), so the one-line row can rank it (spec §5.1)."""


def _codex_fact_line(row: AccountRow) -> tuple[str, str] | None:
    """At most ONE fact under a one-line Codex row, ``(text, colour kind)``.

    Priority (spec §5.1): the usable-credit note (green — the one positive
    signal), a ``crit`` verdict (``out of credits · Add credits``), the pace
    forecast, then an ``info`` verdict (a ``relogin in 1d 4h`` countdown,
    which must not vanish from the glance row), then the first other info note.
    Every candidate stays in the row's tooltip and in ``All Codex bars ▸``.
    """
    notes = tuple(getattr(row, "info_notes", ()) or ())
    if (getattr(row, "reset_credits_usable", None) or 0) > 0 and notes:
        return notes[0], "good"
    note = getattr(row, "attention_note", "") or ""
    kind = getattr(row, "attention_kind", "") or ""
    if note and kind == "crit":
        return note, "crit"
    pace = next((line for line in notes if line.startswith(_PACE_NOTE_PREFIX)), None)
    if pace is not None:
        return pace, "warn"
    if note and kind == "info" and _quota_windows(row):
        return note, "dim"
    rest = [line for line in notes if not line.startswith(_PACE_NOTE_PREFIX)]
    if rest:
        return rest[0], "dim"
    return None


def needs_attention_rows(snapshot: UiSnapshot) -> list[tuple[str, Any]]:
    """Every row the glance menu's Needs attention section lists, in order.

    ``("claude", slot)`` for each slot in :attr:`UiSnapshot.account_notes` —
    the ACTIVE slot included, since its note is the one that matters most —
    then ``("codex", row)`` for each visible quota row with a standing alarm
    (:func:`_quota_alarm`: a warn/crit verdict that REPLACED the figures). A
    capped row that still carries its figure (``gmail 100%``) is a limit, not
    a fault, and stays a live row. The length is the one N the menu uses
    everywhere: the Claude card's badge + the Codex card's badge = the
    ``⚠N`` a merged title prints (design wave 2, spec §5.1).
    """
    out: list[tuple[str, Any]] = [("claude", slot) for slot in sorted(snapshot.account_notes)]
    out.extend(("codex", row) for row in _visible_quota_rows_of(snapshot) if _quota_alarm(row))
    return out


def _scoped_fallback_low(snapshot: Any) -> frozenset[str]:
    """Lower-cased :attr:`UiSnapshot.scoped_fallback_models` (``getattr``-safe)."""
    names = getattr(snapshot, "scoped_fallback_models", ()) or ()
    return frozenset(str(name).strip().lower() for name in names if str(name).strip())


def _fable_fallback_active(snapshot: Any) -> bool:
    """Whether the engine is bypassing Fable fleet-wide (rotating on 5h/7d)."""
    return "fable" in _scoped_fallback_low(snapshot)


def _effective_autoswitch_models(snapshot: Any) -> tuple[str, ...]:
    """``autoswitch.models`` minus the windows the engine is bypassing right now.

    Mirrors ``SwapAccountSource._resolve_scoped_fallback``: a named list drops
    the bypassed names; ``"all"`` becomes every observed scoped window that is
    not bypassed. With no fallback it is :attr:`UiSnapshot.autoswitch_models`
    unchanged, so nothing renders differently outside a fallback.
    """
    models = tuple(getattr(snapshot, "autoswitch_models", ()) or ())
    excluded = _scoped_fallback_low(snapshot)
    if not excluded or not models:
        return models
    if any(str(name).lower() == "all" for name in models):
        seen: dict[str, str] = {}
        for row in getattr(snapshot, "accounts", ()) or ():
            for name, pct in getattr(row, "scoped_windows", ()) or ():
                low = str(name).strip().lower()
                if pct is not None and low and low not in excluded:
                    seen.setdefault(low, str(name).strip())
        return tuple(seen.values())
    return tuple(name for name in models if str(name).lower() not in excluded)


def _claude_room(snapshot: UiSnapshot) -> tuple[int, int] | None:
    """``(N, M)``: Claude rooms with headroom, out of the rooms the engine may use.

    Extracted from ``_title_fleet`` (design wave 2) so the title suffix, the
    Claude card and the Claude section header count the same way. ``M`` =
    switchable, not ``cswap disable``d; ``N`` = of those, no derived-usage
    note and a KNOWN binding window (:func:`_binding_window`) below the
    autoswitch threshold. ``None`` when ``M`` is 0.

    While the engine is in scoped fallback (:attr:`UiSnapshot.scoped_fallback_models`
    names Fable), bypassed windows do not bind and the Fable-only seat filter is
    off: a fleet at Fable 100% with 7d room reads ``5/10``, not ``0/10``. ``0``
    then means 5h or 7d itself is at the wall.
    """
    threshold = snapshot.autoswitch_threshold
    if threshold is None:
        threshold = _TITLE_FLEET_THRESHOLD_DEFAULT
    fable_fallback = _fable_fallback_active(snapshot)
    models = _effective_autoswitch_models(snapshot)
    rows = [
        row
        for row in snapshot.accounts
        if row.switchable and not getattr(row, "disabled", False)
    ]
    if not rows:
        return None
    notes = snapshot.account_notes
    # In 5h/7d fallback (Fable 100% fleet-wide) the engine rotates on general
    # headroom, so the room is counted the same way: every seat, by max(5h, 7d).
    if (
        not fable_fallback
        and snapshot.settings.get("belkins_fable_guard", True)
        and _fleet_has_fable_accounts(rows, sentinels=notes)
    ):
        fable_rows = [row for row in rows if not _row_lacks_fable_quota(row)]
        if fable_rows:
            rows = fable_rows

    def _room(row: AccountRow) -> bool:
        if row.slot in notes:
            return False
        window = _binding_window(row, models)
        return window is not None and window[1] < threshold

    return sum(1 for row in rows if _room(row)), len(rows)


def _soonest_full_reset(snapshot: UiSnapshot, now_minutes: int) -> str | None:
    """The soonest binding-window reset among the FULL accounts, verbatim, or ``None``.

    One loop for the title's ``· next HH:MM`` (:meth:`CCUsageWidgetApp._title_fleet`)
    and the control room's ``next HH:MM`` (``BackgroundWorker._quota_gate``), so the
    two cannot drift (review S4). A row counts when it is switchable, not ``cswap
    disable``d, carries no derived-usage note (its reset comes off the same last-good
    read as its figure) and its binding window is at or over the threshold. Ordering
    reads the reset as a clock only (:meth:`CCUsageWidgetApp._clock_minutes`): a dated
    ``"Aug 24 14:50"`` is not a candidate. *now_minutes* is minutes since local
    midnight, from the caller's own clock; the delta wraps through midnight, so a
    reset at 00:20 is ahead of one at 23:50 when it is 23:55."""
    threshold = snapshot.autoswitch_threshold
    if threshold is None:
        threshold = _TITLE_FLEET_THRESHOLD_DEFAULT
    models = _effective_autoswitch_models(snapshot)
    notes = snapshot.account_notes or {}
    soonest: tuple[int, str] | None = None
    for row in snapshot.accounts:
        if not row.switchable or getattr(row, "disabled", False) or row.slot in notes:
            continue
        window = _binding_window(row, models)
        if window is None or window[1] < threshold:
            continue
        # The binding window's own reset: for a 7d/scoped binding that is usually a
        # dated string, which `_clock_minutes` rejects.
        clock = _window_reset(row, window[0])
        minutes = CCUsageWidgetApp._clock_minutes(clock)
        if minutes is None:
            continue
        delta = (minutes - now_minutes) % (24 * 60)
        if soonest is None or delta < soonest[0]:
            soonest = (delta, str(clock))
    return None if soonest is None else soonest[1]


_REGISTRY_ATTRS = ("registry", "_registry")
"""Where a source might keep its ``codex_accounts.Registry`` (SPEC-CODEX 6).

The frozen build contract fixes the *Registry* API (``entries()``,
``set_enabled()``, ``exists()``) and the source's constructor keyword, but not
the attribute the source stores it under. Probing two names — and preferring a
source's own ``registry_entries()``/``set_account_enabled()`` when it exposes
them — keeps this seam one function wide instead of spreading a guess across
the menu code."""


def _codex_registry_present() -> bool:
    """Whether ``codex_accounts.json`` exists (SPEC-CODEX 6).

    The gate on every live-quota control in the Settings menu. One ``stat`` per
    menu build, on a path that is a module constant - cheap enough for the
    AppKit thread, and the honest question: the controls act on that file, so
    "is it there" is exactly what decides whether they can do anything. Read
    through the module global rather than captured, so a test can point it at a
    temporary directory without touching the real widget home.
    """
    try:
        return CODEX_ACCOUNTS_REGISTRY_PATH.exists()
    except OSError:  # pragma: no cover - an unreadable parent directory
        return False


def _telegram_credentials_present() -> bool:
    """Whether ``notify.json`` holds usable Telegram credentials (roadmap 7).

    The gate on the Telegram toggle, and the same bargain as
    :func:`_codex_registry_present`: one stat plus a sub-kilobyte read per menu
    build, on a path that is a module constant, answering exactly the question
    the control depends on. A file that is group- or world-readable counts as
    ABSENT here, so the toggle stays greyed rather than offering to send from a
    credential the whole machine can read - the refusal lives in
    ``notify.load_telegram_credentials`` so the menu and the sender can never
    disagree about what "configured" means.
    """
    try:
        credentials, _reason = notify_mod.load_telegram_credentials(
            notify_mod.NOTIFY_CREDENTIALS_PATH
        )
    except Exception:  # pragma: no cover - defensive; the loader never raises
        return False
    return credentials is not None


def _codex_source_context(
    sources: Sequence[Any],
) -> tuple[Path | None, dict[str, Any] | None]:
    """Extract optional ``(auth_path, fetch_states_copy)`` from a Codex quota source."""
    for source in sources:
        if getattr(source, "vendor", None) != VENDOR_CODEX:
            continue
        creds = getattr(source, "_credentials", None)
        raw_auth = getattr(creds, "auth_path", None) if creds is not None else None
        auth_path = Path(raw_auth) if isinstance(raw_auth, (str, Path)) else None
        raw_states = getattr(source, "_states", None)
        states_copy: dict[str, Any] | None = None
        if isinstance(raw_states, Mapping):
            lock = getattr(source, "_lock", None)
            try:
                if lock is not None and hasattr(lock, "__enter__"):
                    with lock:
                        states_copy = dict(raw_states)
                else:
                    states_copy = dict(raw_states)
            except Exception:
                states_copy = None
        if auth_path is not None or states_copy is not None:
            return auth_path, states_copy
    return None, None


def _codex_registry(sources: Sequence[Any]) -> Any | None:
    """The first source's account registry, or ``None`` when none is wired.

    ``None`` is the ordinary Claude-only answer, not an error: the Settings
    submenu it feeds is gated on the registry FILE existing anyway.
    """
    for source in sources:
        for name in _REGISTRY_ATTRS:
            registry = getattr(source, name, None)
            if registry is None:
                continue
            if callable(registry) and not hasattr(registry, "entries"):
                try:
                    registry = registry()
                except Exception:
                    continue
            if hasattr(registry, "entries"):
                return registry
    return None


def _codex_registry_entries(sources: Sequence[Any]) -> tuple[tuple[str, str, bool], ...]:
    """``(account_id, alias, enabled)`` per registry entry. Worker thread only.

    Read here, on the tick that already touches the source, so the Settings
    menu can be built from a plain tuple without reading a file on the AppKit
    thread (SPEC 2.3). A registry that cannot be read yields ``()`` — the
    submenu then offers no checkboxes rather than inventing account names.
    """
    for source in sources:
        getter = getattr(source, "registry_entries", None)
        if callable(getter):
            try:
                return tuple(
                    (str(a), str(b), bool(c)) for a, b, c in (getter() or ())
                )
            except Exception as exc:
                _log(f"codex registry unreadable: {_describe(exc)}")
                return ()
    registry = _codex_registry(sources)
    if registry is None:
        return ()
    try:
        entries = registry.entries() or ()
    except Exception as exc:
        _log(f"codex registry unreadable: {_describe(exc)}")
        return ()
    out: list[tuple[str, str, bool]] = []
    for entry in entries:
        account_id = str(getattr(entry, "account_id", "") or "")
        if not account_id:
            continue
        out.append(
            (account_id, str(getattr(entry, "alias", "") or ""), bool(getattr(entry, "enabled", True)))
        )
    return tuple(out)


def _progress_label(progress: IndexProgress) -> str:
    """``"indexing... 1,204/~3,200"``, or a bare ``indexing...`` before the
    file count is known. Empty once the index is complete."""
    if progress.complete:
        return ""
    return progress.label() if progress.files_total > 0 else "indexing…"


# ---------------------------------------------------------------------------
# The background worker - every byte of I/O in this module happens here
# ---------------------------------------------------------------------------


class BackgroundWorker:
    """One daemon thread owning both cadences and all I/O (SPEC 2.3, 3.5).

    It waits on a command queue rather than sleeping in a loop, so a click
    ("Refresh now", a toggle) is serviced immediately while an idle widget
    wakes only twice a minute-ish. Nothing here imports ``rumps`` or touches a
    menu; the only outbound edge is *publish*, which hands the main thread an
    immutable :class:`UiSnapshot`.

    **Several vendors, one loop** (SPEC-CODEX 4). ``indexer`` remains the
    Claude scanner it always was; ``sources`` is a list of
    :class:`~cc_usage_widget.contracts.TranscriptSource` (today: Codex), and
    every cost-side operation - scan, lookback, offset commit, reset - iterates
    over both together. Nothing in this class knows what a vendor *is*; adding
    a third means adding a source, which is the point of the protocol.
    """

    def __init__(
        self,
        *,
        publish: Callable[[UiSnapshot], None],
        snapshot: UiSnapshot,
        accounts: AccountSource | None = None,
        indexer: TranscriptIndexer | None = None,
        rollups: RollupStore | None = None,
        pricing: PricingTable | None = None,
        persist_settings: Callable[[dict[str, Any]], None] | None = None,
        sources: Sequence[TranscriptSource] | None = None,
        source_factory: Callable[[dict[str, Any], Any], Sequence[Any]] | None = None,
        notifier: Any | None = None,
        antigravity: Any | None = None,
        updater: Any | None = None,
        settings_store: Any | None = None,
        capacity: Any | None = None,
    ) -> None:
        self._publish_cb = publish
        self._ownership_env_probe: Callable[[], Mapping[str, Any]] | None = None
        """Shim/hooks/version probe (:class:`OwnershipEnvProbe`), or ``None``.

        Attached by :meth:`CCUsageWidgetApp.run` like the notifier: a worker
        that is constructed but never run must stat no file of the user's and
        spawn nothing. ``None`` leaves those snapshot fields at their defaults."""
        self._ownership_env: dict[str, Any] = {}
        self._ownership_env_at: float | None = None
        self._notifier = notifier
        """Transition notifier (roadmap 7), or ``None`` = notify nothing.

        Defaults to ``None`` and is attached by :meth:`CCUsageWidgetApp.run`,
        for the same reason the extra vendor sources are wired there: a widget
        that is constructed but never run - every test in ``tests/`` - must
        touch no file of the user's and post nothing to their Notification
        Centre."""
        self._snapshot = snapshot
        self._accounts = accounts
        self._indexer = indexer
        self._rollups = rollups
        self._pricing = pricing
        self._persist_settings = persist_settings
        self._settings_store = settings_store
        self._commands: queue.Queue[tuple[str, Any]] = queue.Queue()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._rollups_loaded = False
        self._reconciled: set[Vendor] = set()
        """Vendors already checked by ``_reconcile_lost_scan_state``. A source
        can join the tick long after the store was loaded - the Codex toggle
        flipped on, or a corpus that only became ``available()`` later - and its
        first merge is just as capable of doubling as the first one ever was."""
        self._last_rollup_save = 0.0
        self._scan_cursor = 0
        """Which corpus gets walked on the next steady tick. With more than one
        vendor the walks are alternated so no single tick pays for both trees
        (SPEC 2.1's 30 ms is a per-tick budget); the tick fires proportionally
        more often, so each vendor's own cadence is unchanged."""
        self._force_all_sources = False
        """Set when a command forces a cost job (Refresh now, a cost-touching
        settings change). Such a job answers for every vendor at once - the
        rotation is a background-cadence optimisation, not something a user's
        explicit click should be subject to."""
        self._scan_errors: dict[Vendor, tuple[str, ...]] = {}
        """Last-known unreadable-file errors per vendor. Held across ticks
        because a steady tick reads only one corpus: the other vendor's error
        is still true, it just was not re-observed this second."""
        self._lookback_applied: int | None = None
        self._audit: Any = None
        """The :class:`~cc_usage_widget.audit.SelfAudit` tick, built lazily on
        the worker thread so importing this module costs nothing and a machine
        with the feature switched off never constructs one."""
        self._audit_note: str | None = None
        """Last audit verdict, published on the NEXT cost tick rather than from
        the audit thread. A plain attribute write is atomic in CPython; a
        read-modify-write of ``self._snapshot`` from a second thread would race
        the worker's own publishes."""
        self._audit_repairs: tuple[Any, ...] = ()
        """The audit's repair PLAN, waiting for the worker to apply it.

        The audit thread computes and publishes plain data here; the store is
        mutated only by ``_apply_audit_repairs`` on this thread, at the top of
        the next cost job. Repairing from the audit's own thread - retract on
        one thread while the worker retract-then-merges on the other - could
        drop a whole tick's deltas, whose offsets are already durable and which
        are therefore gone for good."""
        self._audit_status: str | None = None
        """``Last audit: 11:40 · 0 drift``, computed on THIS thread (the audit
        sidecar is a file read) and handed to the AppKit thread as a string."""
        self._audit_thread: threading.Thread | None = None
        self._audit_lock = threading.Lock()
        """Guards the hand-over of ``_audit_repairs`` / ``_audit_note``.

        Two threads touch that pair: the audit's daemon thread publishes a plan,
        the worker takes it. ``plan, self._audit_repairs = self._audit_repairs,
        ()`` is a read followed by a write, and a plan published between the two
        is overwritten by the ``()`` - lost silently, with the audit already
        marked as done for the day, so the drift stands until tomorrow. The
        note travels with the plan under the same lock, because a note whose
        verdict describes a plan that is not the one in hand is worse than no
        note at all."""
        # Extra vendors. `sources=None` means "nobody has decided yet", which
        # is what lets `_CMD_WIRE_SOURCES` autowire Codex on *this* thread; an
        # explicit sequence (including an empty one) is a decision and is never
        # second-guessed, so a test or a caller that wants Claude only gets
        # exactly that and no ~/.codex is ever touched.
        self._sources: tuple[Any, ...] = tuple(sources) if sources is not None else ()
        self._sources_wired = sources is not None
        self._source_factory = source_factory
        self._source_errors: tuple[str, ...] = ()
        self._sources_started: set[int] = set()
        """``id()`` of every source whose ``start()`` we have already called.

        A source that owns a poller thread (``codex_accounts.CodexAccountsSource``,
        SPEC-CODEX 6) must be started exactly once however many times the worker
        is restarted by the liveness watchdog — two pollers on one credential set
        would double the request rate against someone else's endpoint."""
        self._source_diagnostics: tuple[str, ...] = ()
        """Last ``diagnostics()`` lines from the sources that offer them.

        Cached on the worker for the same reason as :attr:`available_vendors`:
        the menu is built on the AppKit thread, and a diagnostics line that
        stats a credential directory there would put I/O on the one thread SPEC
        2.3 keeps free. Refreshed once per :meth:`_collect_quota_rows`."""
        self._codex_accounts: tuple[tuple[str, str, bool], ...] = ()
        """``(account_id, alias, enabled)`` per registry entry, cached from the
        worker thread so the Settings submenu can be built without reading
        ``codex_accounts.json`` on the main thread. Empty when no live Codex
        source is wired, which is what a Claude-only machine sees."""
        self._available_vendors: tuple[Vendor, ...] = ()
        """Extra vendors whose corpus actually exists, as of the last
        ``_collect_quota_rows``. Written on the worker thread, read on the main
        one, and the reason a Claude-only machine gets the pre-Codex menu."""
        self._history: Any = None  # roadmap item 8
        """The ``history.HistoryStore`` mirror, built lazily on this thread.

        Lazily because constructing it is the first thing that would touch
        ``history.sqlite``, and a widget with ``history_enabled`` off must never
        create the file at all."""
        self._history_errors: tuple[str, ...] = ()
        """Last history failure, rendered as a ``!`` line. Held on the worker
        for the same reason as :attr:`source_diagnostics`: the menu is built on
        the AppKit thread and must not open a database there."""
        self._history_note: str | None = None
        """Where the last export landed, for the diagnostics block."""
        self._history_rows: int = 0
        """Cells the mirror holds, as of the last cost job. Counted on the
        worker for the usual reason (the AppKit thread may not open sqlite),
        and the menu's answer to "is there anything to export": with
        ``history_enabled`` off since install, or before the first cost job has
        ever run, the answer is 0 and the two Export items are not offered at
        all. Offering them wrote a header-only CSV into ``~/Downloads`` and
        revealed it - a file that says nothing, presented as a record."""
        self._desktop: queue.Queue[tuple[str, Any]] = queue.Queue()
        """Desktop hand-offs the worker has ASKED for, drained by the AppKit
        thread (:meth:`CCUsageWidgetApp._drain_desktop_handoffs`). A queue, not
        a snapshot field, because two exports in one repaint interval are two
        files and the second must not silently replace the first."""
        self._dashboard_note: str | None = None
        """Where the last dashboard was written (roadmap item 9)."""
        self._dashboard_error: str | None = None
        """Why the last dashboard failed; a ``!`` line rather than silence."""
        self._attribution: Any = None  # roadmap item 6
        """The ``attribution.AttributionStore``, built lazily on this thread.

        Lazily, and never at all while ``cost_by_project_enabled`` is off, so an
        owner who turned the feature off has no ``attribution.json`` on disk."""
        self._attribution_on: bool | None = None
        """Last value pushed into the scanners, so the setting is applied once
        rather than on every tick (the twin of ``_lookback_applied``)."""
        self._cost_project_rows: tuple[Any, ...] = ()
        """Today's top projects, computed on the worker and read by the menu -
        the same cross-thread rule as :attr:`history_errors`: the AppKit thread
        may not open a store."""
        self._cost_session_rows: tuple[Any, ...] = ()
        """Today's most expensive sessions, same rule."""
        self._spend_index: Any = None
        """Today's :class:`~cc_usage_widget.control.SpendToday` for EVERY session
        (not the top five), keyed by the full session id; ``None`` when the store
        is off, failed or was emptied, which the control room draws as spend off."""
        self._capacity_read_at: float | None = None
        """Wall time of the last capacity pass the monitor answered. The monitor
        returns the same snapshot for up to a minute while nothing visible moves,
        so ``sampled_at`` alone would call a quiet reading old (SPEC 13.8)."""
        self._control_clock: Any = None
        """What time alone changes in the published room, as it was when built:
        the loop's tick rebuilds only when a duration step or the age check moved."""
        self._control_failing = False
        self._needs_failing = False
        self._vendors_failing = False
        """One log line per failing streak of the needs-you and vendor builds (SPEC-CAPACITY 17.1)."""
        # SPEC-CAPACITY 19.1 to 19.4: what each Capacity pass also builds. The modules are other
        # lanes'; each is imported when used and a missing one publishes nothing.
        self._wave7_loader: Callable[[str], Any] | None = None
        """``name -> module or None``. ``None``: :func:`_import_optional`, and only once the worker
        wires itself (:meth:`_wire_sources`). The work that reads this Mac or writes a file (the
        tuning fold and its save, the Codex open-file read, the containers read) needs more than
        that flag: :meth:`_wave7_reads_this_mac`. A test gives stand-in modules here."""
        self._mcp_failing = False
        self._tuning_failing = False
        self._tuning_save_failing = False
        self._codex_failing = False
        """One log line per failing streak of each wave-7 build, by exception type only."""
        self._tuning_saved_at: float | None = None
        """When ``tuning.json`` was last written (``_capacity_monotonic``): at most once a minute."""
        self._containers_read_at: float | None = None
        """When the containers were last read (``_capacity_monotonic``): at most once a minute."""
        self._codex_rows: tuple[Any, ...] = ()
        """The proven Codex sessions of the last Capacity pass, handed to ``vendors.build``."""
        self._codex_aliases: tuple[float, Any, float | None] | None = None
        """``(read at, {CODEX_HOME: alias})``, kept :data:`CODEX_ALIASES_SECONDS`."""
        self._control_said: Any = None
        self._control_clock_fn: Callable[[], float] = time.time
        """The wall clock the room is built and ticked against (a test sets a fake)."""
        self._last_backup: Any = None  # roadmap item 17
        """Newest ``backup-state-*`` directory, or ``None``.

        Cached on the worker so ``Restore last backup`` can appear (or not)
        without the AppKit thread listing a directory (SPEC 2.3). Refreshed
        when the loop starts and after every backup or restore - the only two
        things that can change the answer while the widget runs."""
        self._restore_frozen: str | None = None
        """Name of the backup whose files are on disk but not in memory.

        set-by: a successful restore. cleared-by: a rebuild (a deliberate fresh
        start) or a restart, which is when the restored files are read the
        normal way. ages-out: never - a stale freeze is visible and harmless,
        an expired one would resume writing over the restore. rehydrated: no,
        deliberately: it exists only to stop THIS process overwriting files it
        did not read. producer off: n/a.

        While set, the cost job, the rollup save and the offset commit are all
        skipped. The restored ``rollups.json`` is re-read into the live store,
        but a scanner's offsets are loaded once and cached inside the indexer,
        so this process's offsets are still the post-rebuild ones: letting it
        scan would credit records the restored rollup already contains, and
        letting it save would put the rebuild's state back on top of the
        restore. Both are undercount/double-count bugs of the exact kind
        `_reconcile_lost_scan_state` exists to prevent, so the honest move is
        to stop writing and say so."""
        self._restore_note: str | None = None
        """One diagnostics line about the last restore, or ``None``."""
        self._rival_detector: Callable[[], Sequence[str]] | None = None  # W2
        """Injected process-table reader; ``None`` resolves ``__main__``'s on
        first use. A seam so the cadence can be tested without ``pgrep``."""
        self._next_rival_scan = time.monotonic() + RIVAL_RESCAN_SECONDS  # W2
        self._engine_not_before: float = 0.0  # W6
        self._last_quota_sample_at: float = 0.0
        self._last_codex_autoswitch_at: float = 0.0
        self._codex_autoswitch_state: Any = (
            CodexAutoSwitchState() if callable(CodexAutoSwitchState) else None
        )
        self._last_tg_poll_at: float = 0.0
        self._tg_poll_inflight: bool = False
        self._antigravity: Any | None = antigravity
        self._antigravity_auto_wire: bool = False
        self._next_antigravity: float = 0.0
        self._capacity: Any | None = capacity
        """The :class:`~cc_usage_widget.capacity.CapacityMonitor` (SPEC-CAPACITY 4.2).

        Injected by tests; otherwise built lazily on THIS thread by the first
        capacity job after :meth:`_wire_sources` has run. A worker that is
        constructed but never run - every test in ``tests/`` that does not
        inject one - therefore never reads the live process table."""
        self._capacity_auto_wire: bool = False
        self._next_capacity: float = 0.0
        self._capacity_killer: Callable[[int, int], None] | None = None
        # SPEC-CAPACITY 15.6: the seams of an idle session's end. ``None`` lets session_end
        # choose (it signals nothing under CC_USAGE_WIDGET_NO_REVEAL) and reads the fleet and
        # the live table; a test gives a recording killer and its own reads.
        self._session_end_killer: Callable[[int, int], None] | None = None
        self._session_end_reader: Callable[[], tuple[Any, Any]] | None = None
        self._session_folder_reader: Callable[[], Any] | None = None
        """SPEC-CAPACITY 18.1: ``() -> registry rows`` read now for Open folder. ``None``: one
        fresh :func:`fleet.collect` pass (:meth:`_session_folder_reads`); a test gives literals."""
        self._session_folder_note_until: float = 0.0
        """``None``: :mod:`capacity_stop` uses ``os.kill``, or nothing at all under
        ``CC_USAGE_WIDGET_NO_REVEAL``. A test sets a recorder here."""
        self._room_path: str | None = None
        """Where the answer for agents is written after each Capacity pass (SPEC-CAPACITY 16.1).
        ``None``: :func:`room.room_path` once :meth:`_wire_sources` has run, and nowhere before,
        so a worker a test builds never writes into a real install. A test gives a temp path."""
        self._room_failing = False
        # SPEC-CAPACITY 16.3: Quit and Restart for the big apps. Each ``None`` lets apps.py
        # choose: it lists the running apps through AppKit (nothing under
        # CC_USAGE_WIDGET_NO_REVEAL), reads the live process table for the session hosts, and
        # sends or opens nothing under that switch. A test gives recorders and literals.
        self._apps_reader: Callable[[], Any] | None = None
        """``() -> tuple[apps.RunningApp, ...] | None``: the running apps, listed now."""
        self._apps_hosts_reader: Callable[[], tuple[Any, Any]] | None = None
        """``() -> (hosts, parent_of)``: the pids that host a live session (``None`` when
        unread) and a parent reader that tells two candidate apps apart (or ``None``)."""
        self._apps_terminator: Callable[[Any], bool] | None = None
        self._apps_opener: Callable[[str], bool] | None = None
        self._apps_waiter: Callable[[Any, float], bool] | None = None
        self._apps_history: Any = None
        """The six-hour line per group key (:class:`apps.AppHistory`), in memory only."""
        self._apps_table: Any = None
        """The process table the apps are read with: a test gives a ``StaticTable``. ``None``:
        the live table, built on first use and kept (:meth:`_apps_proc_table`)."""
        self._apps_live_table: Any = None
        self._apps_hosts_last: tuple[Any, Any] | None = None
        """The last ``(hosts, parent_of)`` read for drawing the offers, and when (monotonic):
        read at most once a minute (:data:`_APPS_HOSTS_DRAW_SECONDS`). Never used to act."""
        self._apps_hosts_at: float | None = None
        self._apps_restarting: threading.Thread | None = None
        """The one restart in flight: its wait of up to a minute runs on its own thread, so the
        worker's loop never stops for it, and a second restart is refused while it runs."""
        self._queue_reader: Callable[[], Any] | None = None
        """The heavy-check queue's reader for each Capacity pass: ``None`` is
        :func:`heavy_queue.read_queue` on the real paths (read-only by construction); a test
        gives its own, pointed at a temporary folder."""
        self._capacity_follow_up_at: float | None = None
        """When the forced pass that follows a stop is due (monotonic), or
        ``None``. Part of :meth:`_capacity_due_at`, so the loop's min() wakes for it."""
        self._capacity_stop_note_until: float = 0.0
        """When the "Could not stop" lines leave the problem lines (monotonic)."""
        self._capacity_monotonic: Callable[[], float] = time.monotonic
        """The clock of the stop's two passes. A seam: a test drives the five
        seconds without waiting them."""
        self._capacity_drawn: Any | None = None
        self._capacity_drawn_at: float = 0.0
        """The capacity snapshot the last publish carried, and when (monotonic):
        what the menu can be showing. See :data:`CAPACITY_FIGURES_MAX_AGE_SECONDS`."""
        self._capacity_failing: bool = False
        """Set by a refresh that raised, cleared by the next one that did not.
        A raising monitor is logged once per failing streak, not once per pass:
        at the default 10 s pace that is 8,640 lines a day otherwise."""
        self._worktree_job: Any = None
        """The :class:`~cc_usage_widget.worktrees_job.WorktreeJob` (SPEC-CAPACITY 14.6): the
        engine's own thread, the only code that touches the engine. ``None`` while
        ``worktrees_enabled`` is off or before :meth:`_wire_sources` (a worker that is never
        run reads no repository)."""
        self._worktree_generation: int = 0
        """Numbers each job; news from a job that has been replaced is dropped."""
        self._worktree_root_running: str = ""
        """The ``worktree_root`` the running job's engine was built with."""
        self._worktrees_auto_wire: bool = False
        self._worktree_engine_factory: Callable[[str], Any] | None = None
        """A seam: ``factory(root) -> engine``. ``None`` builds the real engine over the live
        process table, and only once :meth:`_wire_sources` has run. A test sets a fake."""
        self._worktree_process_dirs: Callable[[], Iterable[str | None] | None] | None = None
        """A seam: every process's working folder, read at discovery. ``None``: the live table."""
        self._worktree_trasher: Callable[[str], str] | None = None
        self._worktree_mover: Callable[[str, str], None] | None = None
        """``None``: :mod:`worktrees_trash` uses the real Trash and rename, or nothing at all
        under ``CC_USAGE_WIDGET_NO_REVEAL``. A test sets recorders here."""
        self._worktree_note_until: float = 0.0
        """When the "Could not move" lines leave the problem lines (monotonic)."""
        self._worktree_carry: tuple[Any, ...] = ()
        """The latest job's record of where the Trash put each folder it moved
        (``WorktreeNews.carry``), given to the next job this worker starts, so Put back outlives
        a switch off and on, a new root or a dead job. It holds paths: kept here only, never in
        a snapshot, never logged."""
        self._worktree_monotonic: Callable[[], float] = time.monotonic
        """The clock of the note's expiry and of the job (a seam)."""
        self._self_restart_cb: Callable[[], None] | None = None
        """Asks the app to quit with :data:`SELF_RESTART_EXIT_STATUS`. ``None``
        (every test, ``--dry-run``) means a cap trip is logged and nothing else."""
        self._self_restart_refusal: str | None = None
        """Why this process must never restart itself (not under launchd, a
        test), or ``None`` when it may. Decided once at start by ``__main__``."""
        self._self_restart_after_restart: bool = False
        """The previous process left with :data:`SELF_RESTART_EXIT_STATUS`
        (launchd's last exit code, read once by ``__main__``): this one holds a
        trip until :data:`SELF_RESTART_MIN_UPTIME_SECONDS` of uptime."""
        self._started_at: float = time.monotonic()
        self._self_restart_uptime: Callable[[], float] = lambda: time.monotonic() - self._started_at
        """Seconds this process has been up. The worker object lives as long
        as the app does, so its own birth stands for the process's. A seam."""
        self._self_restart_requested: bool = False
        """Latched by the restart request: one per process, ever. A trip that
        is held or can never restart latches nothing; its standing line is what
        says it has been told, and goes when the panel is under its cap again."""
        self._updater: Any | None = updater
        self._updater_auto_wire: bool = False
        self._next_update_check: float = 0.0
        self._cached_strategy: str | None = None
        self._limit_hit_monotonic: Callable[[], float] = time.monotonic
        self._limit_hit_last_wake_at: float | None = None
        """Monotonic time of the last local limit-hit wake, first or repeated."""
        self._seen_rate_limit_sessions: set[tuple[int, str, int | None]] = set()
        """In-memory dedup set of ``(pid, session_id, active_slot)`` keys currently observed
        with ``hit_rate_limit=True`` so reactive local limit-hit wakeups fire
        once per episode per active slot rather than every accounts tick."""
        self._limit_hit_wall: Callable[[], float] = time.time
        self._limit_hit_slot: int | None = None
        """The active account the limit-hit block last saw; ``None`` until one is known."""
        self._limit_hit_slot_lost: bool = False
        """A pass since then found the login on no known account: the account it
        comes back to, even the same one, starts a new :attr:`_limit_hit_slot_seen_at`."""
        self._limit_hit_slot_seen_at: float = float("inf")
        """Wall time this worker saw :attr:`_limit_hit_slot` become active. A stop at a
        limit written at or after it happened on that account; an older one
        happened on the account the login was on then."""
        self._limit_hit_slot_initial: bool = True
        """True while the active account is the first one this worker saw: nothing
        tells when it became active, so an older stop still wakes the switch
        once, as before, and is never repeated."""
        """Earliest monotonic time the engine may be ticked again from the
        engine-only path. Held HERE, not in the loop-local deadline, because
        the top of every iteration is free to pull that deadline in to
        whatever the adapter reports - a guard that lived only in the
        deadline could be undercut on the very next pass (review 2026-09-01)."""
        """``__main__`` already scanned once before this object existed, so the
        first worker-side scan is one full interval away, not immediate."""

    # -- lifecycle ---------------------------------------------------------

    def start(self) -> None:
        """Spawn the worker, and any source that owns a loop of its own.

        Idempotent, including :meth:`_start_sources` — the liveness watchdog
        restarts this worker on a crash and must not leave a second Codex
        poller behind (SPEC-CODEX 6).
        """
        if self._thread is not None and self._thread.is_alive():
            self._start_sources()
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="cc-usage-worker", daemon=True)
        self._thread.start()
        self._start_sources()

    def stop(self, timeout: float = 2.0) -> bool:
        """Ask the worker to finish and wait briefly. Safe to call twice.

        Returns True when the thread is actually gone, so the caller can tell a
        clean exit from a join that merely timed out - the difference between
        "the final flush happened" and "it did not".
        """
        self._stop.set()
        self._commands.put(("__stop__", None))
        self._stop_sources(timeout)
        job, self._worktree_job = self._worktree_job, None
        if job is not None:
            # Ends after the slice in hand (a 2 s budget); a daemon thread either way.
            job.stop(timeout)
        # The audit runs on its own daemon thread and touches the store. Give it
        # a moment to finish so a caller that tears its corpus down right after
        # `stop()` is not racing a scan of it.
        audit_thread, self._audit_thread = self._audit_thread, None
        if audit_thread is not None and timeout > 0 and audit_thread.is_alive():
            audit_thread.join(timeout=timeout)
        thread, self._thread = self._thread, None
        if thread is None:
            return True
        if timeout > 0 and thread.is_alive():
            thread.join(timeout=timeout)
        return not thread.is_alive()

    def signal_stop(self) -> None:
        """Ask the worker to finish **without** waiting for it.

        The quit path uses this so the AppKit main thread is never blocked on a
        Keychain read or an HTTPS request that the worker happens to be inside
        (SPEC 2.3); liveness is then polled from the repaint tick.

        The extra sources are signalled here too, with a zero join so this stays
        the non-blocking path. That is how ``_on_quit`` (Quit item, SIGINT,
        SIGTERM — all of which route into ``shutdown``) reaches
        ``CodexAccountsSource.stop()``: a poller left running past the quit
        would keep requesting quota for a menu bar item that is already gone.
        """
        self._stop.set()
        self._commands.put(("__stop__", None))
        self._stop_sources(0.0)

    # -- extra sources that own a loop (SPEC-CODEX 6) ----------------------

    def _each_source(self, method: str) -> Iterator[tuple[Any, Any]]:
        """Yield ``(source, bound_method)`` for every source offering *method*.

        Duck-typed exactly like ``quota_rows``/``available``: a source that
        predates the lifecycle contract (the ``CodexIndexer``, which has no
        thread of its own) simply does not answer, and no branch anywhere has
        to know which source is which.
        """
        for source in self._sources:
            attr = getattr(source, method, None)
            if callable(attr):
                yield source, attr

    def _start_sources(self) -> None:
        """``start()`` each source that owns a loop, at most once each."""
        started = False
        for source, start in self._each_source("start"):
            key = id(source)
            if key in self._sources_started:
                continue
            available = getattr(source, "available", None)
            if callable(available):
                try:
                    if not available():
                        # Nothing to poll yet (no credential adopted, or the
                        # feature switched off): no thread. Re-checked on
                        # every worker tick, so the poller starts the moment
                        # the source becomes available - never at boot on a
                        # Claude-only machine.
                        continue
                except Exception as exc:
                    _log(f"source availability check failed: {_describe(exc)}")
                    continue
            self._sources_started.add(key)
            started = True
            try:
                start()
            except Exception as exc:
                # A poller that will not start must not stop the widget: the
                # Claude figures and the log-derived Codex row are unaffected.
                _log(f"source start failed: {_describe(exc)}")
        if started:
            # A newly started poller has not seen the vendor switch yet. Only
            # then: re-asserting it on every restart of an already-running
            # worker would be a redundant call the source cannot tell from a
            # user action.
            self._apply_source_pause()

    def _stop_sources(self, timeout: float = 2.0) -> None:
        """``stop()`` each source that owns a loop. Safe to call twice."""
        for source, stop in self._each_source("stop"):
            self._sources_started.discard(id(source))
            try:
                stop(timeout=timeout)
            except TypeError:  # a stop() that takes no timeout
                try:
                    stop()
                except Exception as exc:
                    _log(f"source stop failed: {_describe(exc)}")
            except Exception as exc:
                _log(f"source stop failed: {_describe(exc)}")

    def _force_sources_due(self) -> None:
        """Mark every pollable source due now — the ``Refresh now`` click.

        The click means "answer me", so it must not wait out a 300 s per-account
        period. The source still owns the request: this only moves its deadline.
        """
        for _source, force_due in self._each_source("force_due"):
            try:
                force_due()
            except Exception as exc:
                _log(f"source force_due failed: {_describe(exc)}")

    def _apply_source_pause(self) -> None:
        """Mirror ``codex_tracking_enabled`` onto every pausable source.

        Vendor tracking off must mean **no request is made**, not merely that
        the rows are hidden: leaving a poller running behind an OFF switch would
        keep hitting someone else's endpoint for a section the user has turned
        off. Paused, not stopped, so the sidecar and the standing sentinels
        survive and the switch is reversible without a restart.
        """
        codex_on = bool(self._settings().get("codex_tracking_enabled", True))
        for _source, pause in self._each_source("pause"):
            try:
                pause(not codex_on)
            except Exception as exc:
                _log(f"source pause failed: {_describe(exc)}")

    @property
    def source_diagnostics(self) -> tuple[str, ...]:
        """Diagnostics lines produced by the sources on the last quota tick."""
        return self._source_diagnostics

    @property
    def codex_accounts(self) -> tuple[tuple[str, str, bool], ...]:
        """``(account_id, alias, enabled)`` for the tracked Codex accounts."""
        return self._codex_accounts

    # -- usage history (roadmap item 8) ------------------------------------

    @property
    def history_errors(self) -> tuple[str, ...]:
        """History failures to render as ``!`` lines; ``()`` when healthy."""
        return self._history_errors

    @property
    def history_note(self) -> str | None:
        """One diagnostics line about the mirror, or ``None`` before first use."""
        return self._history_note

    @property
    def history_rows(self) -> int:
        """Cells the mirror held at the last cost job; ``0`` when it holds none.

        Read by the menu on the AppKit thread to decide whether an export has
        anything to export. Stale by at most one cost interval, which is the
        right kind of wrong: it can only ever hide an export that has just
        become possible, never offer one that would write an empty file.
        """
        return self._history_rows

    def take_desktop_requests(self) -> tuple[tuple[str, Any], ...]:
        """Drain the parked desktop hand-offs. **AppKit thread.**

        Returns ``(action, path)`` pairs in the order they were parked, and
        empties the queue: each request is performed exactly once, so a repaint
        that happens to run twice cannot open two browser tabs on one dashboard.
        """
        out: list[tuple[str, Any]] = []
        while True:
            try:
                out.append(self._desktop.get_nowait())
            except queue.Empty:
                break
        return tuple(out)

    def _ask_desktop(self, action: str, path: Any) -> None:
        """Park one hand-off for the AppKit thread. **Worker thread.**

        This is the whole of the worker's involvement with the desktop: it
        never imports AppKit, never calls ``NSWorkspace``, and cannot be made
        to by a settings flip. ``CC_USAGE_WIDGET_NO_REVEAL`` is honoured on the
        other side, where the call actually is.
        """
        self._desktop.put((action, path))

    def _adopt_pending_codex_logins(self) -> None:
        """Adopt a finished ``codex login`` the script did not (CX-5). **Worker.**

        The ``.command`` adopts on its own the moment the login returns; this
        is the fallback for a Terminal closed before that, so a relogin still
        lands within one tick. One ``listdir`` when nothing is pending, and
        nothing at all on a machine with no live Codex source.
        """
        if _codex_login is None:
            return
        try:
            registry = _codex_registry(self._sources)
            if registry is None:
                return
            accounts_dir = _codex_login.accounts_dir_for(self._sources)
            if not _codex_login.has_pending(accounts_dir):
                return
            result = _codex_login.adopt_pending(
                accounts_dir,
                registry,
                replace=True,
                min_age_seconds=_codex_login.ADOPT_SETTLE_SECONDS,
            )
            # Outcomes once; a refusal only when it changes, or an abandoned
            # new-* dir would write the same line on every tick.
            changed = result.refused != getattr(self, "_codex_login_refused", ())
            self._codex_login_refused = result.refused
            for line in result.log_lines(include_refused=changed):
                _log(line)
        except Exception as exc:  # a login helper must never break the tick
            _log(f"codex login: adopt failed: {_describe(exc)}")

    def _start_codex_login(self, account_id: str | None) -> None:
        """Write the login ``.command`` and ask the AppKit thread to open it.

        **Worker thread** (it writes a file). The script holds paths only; the
        codex binary is resolved here because the LaunchAgent's ``PATH`` does
        not include ``/usr/local/bin`` (:func:`codex_login.resolve_codex_binary`).
        """
        if _codex_login is None:
            return
        codex = _codex_login.resolve_codex_binary()
        if codex is None:
            _log("codex login: no codex binary found (PATH, /usr/local/bin, /opt/homebrew/bin, ChatGPT.app)")
            return
        registry = _codex_registry(self._sources)
        path = _codex_login.write_login_command(
            _codex_login.accounts_dir_for(self._sources),
            sys.executable,
            codex,
            account_id,
            registry_path=getattr(registry, "path", None),
        )
        _log(f"codex login: wrote {path.name}")
        self._ask_desktop(_DESKTOP_TERMINAL, path)

    def _switch_codex(self, target: str) -> None:
        """Atomically switch ``~/.codex/auth.json`` to a tracked Codex account on explicit user click."""
        query = (target or "").strip().lower()
        if not query:
            return
        try:
            registry = _codex_registry(self._sources)
            entries = list(self._codex_accounts)
            if not entries and registry is not None:
                entries = [
                    (str(getattr(e, "account_id", "")), str(getattr(e, "alias", "")), bool(getattr(e, "enabled", True)))
                    for e in (registry.entries() or ())
                ]
            if not entries and CODEX_ACCOUNTS_REGISTRY_PATH.exists():
                raw_reg = json.loads(CODEX_ACCOUNTS_REGISTRY_PATH.read_text(encoding="utf-8"))
                for item in raw_reg.get("accounts", ()):
                    if isinstance(item, dict) and item.get("account_id"):
                        entries.append(
                            (str(item["account_id"]), str(item.get("alias") or ""), bool(item.get("enabled", True)))
                        )
            matched_id: str | None = None
            for acct_id, alias, _en in entries:
                if query in (acct_id.lower(), alias.lower(), acct_id[:8].lower()):
                    matched_id = acct_id
                    break
            if matched_id is None:
                for acct_id, alias, _en in entries:
                    if acct_id.lower().startswith(query) or (alias and query in alias.lower()):
                        matched_id = acct_id
                        break
            if matched_id is None:
                _log(f"codex switch: no tracked account matching {target!r}")
                return
            accounts_dir = (
                _codex_login.accounts_dir_for(self._sources)
                if _codex_login is not None
                else CODEX_ACCOUNTS_REGISTRY_PATH.parent / "codex-accounts"
            )
            if callable(safe_switch_codex_auth):
                ok, reason = safe_switch_codex_auth(
                    matched_id,
                    accounts_dir=Path(accounts_dir),
                    registry_path=(
                        getattr(registry, "path", None)
                        if registry is not None
                        else CODEX_ACCOUNTS_REGISTRY_PATH
                    ),
                )
                if not ok:
                    _log(f"codex switch refused: {reason}")
                    return
                _log(f"codex switch: {reason}")
            else:
                src_auth = Path(accounts_dir) / matched_id / "auth.json"
                if not src_auth.is_file():
                    _log(f"codex switch: missing credential {src_auth}")
                    return
                raw_bytes = src_auth.read_bytes()
                json.loads(raw_bytes.decode("utf-8"))
                dest_auth = Path.home() / ".codex" / "auth.json"
                dest_auth.parent.mkdir(parents=True, exist_ok=True)
                tmp_auth = dest_auth.with_name(f".auth.json.tmp.{os.getpid()}")
                fd = os.open(str(tmp_auth), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                try:
                    os.write(fd, raw_bytes)
                finally:
                    os.close(fd)
                os.replace(str(tmp_auth), str(dest_auth))
                _log(f"codex switch: switched active ~/.codex/auth.json -> {target} ({matched_id[:8]})")
            self._force_sources_due()
            self._run_accounts_job(force=True)
        except Exception as exc:
            _log(f"codex switch failed: {_describe(exc)}")

    # -- cost attribution (roadmap item 6) ---------------------------------

    @property
    def cost_project_rows(self) -> tuple[Any, ...]:
        """Today's top projects, dearest first; ``()`` when off or empty."""
        return self._cost_project_rows

    @property
    def cost_session_rows(self) -> tuple[Any, ...]:
        """Today's most expensive sessions, dearest first; ``()`` when off or empty."""
        return self._cost_session_rows

    def _attribution_store(self) -> Any:
        """The attribution cache, built on first use on the worker thread.

        A missing or broken ``attribution.py`` is a missing FEATURE, not a
        broken widget: the two menu blocks disappear and every dollar figure is
        exactly what it was.
        """
        if self._attribution is not None:
            return self._attribution
        try:
            from .attribution import AttributionStore, attribution_path_for

            store = AttributionStore(
                path=attribution_path_for(getattr(self._rollups, "path", None)),
                logger=_log,
            )
            store.load()
            self._attribution = store
        except Exception as exc:
            _log(f"attribution unavailable: {_describe(exc)}")
            return None
        return self._attribution

    def _set_attribution(self, enabled: bool) -> None:
        """Push ``cost_by_project_enabled`` into every scanner, once.

        Switching off also drops the rows already published, so the menu loses
        its two blocks on the same tick the setting changed rather than keeping
        a stale copy of them until something else republishes.
        """
        if self._attribution_on == enabled:
            return
        self._attribution_on = enabled
        for _vendor, scanner in self._all_scanners():
            setter = getattr(scanner, "set_attribution", None)
            if callable(setter):
                try:
                    setter(enabled)
                except Exception as exc:
                    _log(f"set_attribution({enabled}) failed: {_describe(exc)}")
        if not enabled:
            self._cost_project_rows = ()
            self._cost_session_rows = ()
            self._spend_index = None
            # Emptied, not just forgotten - the same thing `_rebuild_index`
            # does to it, and for the same reason. The cache is a decomposition
            # of days the scanners keep indexing while the feature is off, so a
            # file left standing describes a window with a hole in it: turning
            # the feature back on would show a project split that is missing
            # everything read in between, beside day totals that are complete.
            # Re-enabling has to start from nothing and re-attribute forwards.
            store = self._attribution
            if store is None and self._attribution_path_exists():
                store = self._attribution_store()
            if store is not None:
                try:
                    store.clear()
                    store.save(force=True)
                except Exception as exc:
                    _log(f"attribution clear failed: {_describe(exc)}")
            self._attribution = None

    def _attribution_path_exists(self) -> bool:
        """Whether ``attribution.json`` is on disk. No store is constructed.

        The off switch must not CREATE the file it exists to prevent: a machine
        that has never had the feature on has nothing to clear.
        """
        try:
            from .attribution import attribution_path_for

            return attribution_path_for(getattr(self._rollups, "path", None)).exists()
        except Exception:  # pragma: no cover - defensive
            return False

    def _absorb_attribution(self, scanner: Any) -> None:
        """Apply one scan's attributed pass - retract first, then add.

        Called in the same loop iteration as ``rollups.merge`` and under the
        same rule, because the two describe the same bytes: a pass whose
        contribution went into the day totals but not into the project totals
        would make the two disagree until the next rebuild.
        """
        if not self._attribution_on:
            # The off switch has to stop the STORE being built, not only the
            # scanners attributing: constructing it is what creates
            # `attribution.json`, and off must mean off from every direction
            # (the rule `history_enabled` already lives under).
            return
        store = self._attribution_store()
        take = getattr(scanner, "take_attribution", None)
        if store is None or not callable(take):
            return
        try:
            result = take()
        except Exception as exc:
            _log(f"attribution drain failed: {_describe(exc)}")
            return
        if not getattr(result, "changed", False):
            return
        try:
            store.apply(result)
        except Exception as exc:
            _log(f"attribution merge failed: {_describe(exc)}")

    def _publish_attribution(self, today: str, keep_days: int) -> None:
        """Prune, persist, and recompute the two menu blocks. Never raises."""
        store = self._attribution
        if store is None:
            return
        try:
            store.prune(today=today, keep_days=keep_days)
            store.save()
            pricing = self._pricing
            self._cost_project_rows = store.top_projects(today, pricing)
            self._cost_session_rows = store.top_sessions(today, pricing)
            index = getattr(store, "session_index", None)
            self._spend_index = index(today, pricing) if callable(index) else None
        except Exception as exc:
            _log(f"attribution publish failed: {_describe(exc)}")
            self._cost_project_rows = ()
            self._cost_session_rows = ()
            self._spend_index = None

    def _mirror_attribution(self, keep_days: int) -> None:
        """Mirror the project decomposition into ``history.sqlite`` (item 6).

        Gated on ``history_enabled`` exactly as the aggregate mirror is, and
        run after it, so the long-term record can never hold a project row for
        a day whose totals it has not recorded.
        """
        store = self._attribution
        if store is None:
            return
        if not bool(self._settings().get("history_enabled", True)):
            return
        history = self._history_store()
        if history is None:
            return
        upsert = getattr(history, "upsert_projects", None)
        if not callable(upsert):
            return
        try:
            upsert(store.project_rollups(), self._pricing)
        except Exception as exc:
            _log(f"attribution history mirror failed: {_describe(exc)}")
            self._history_errors = (f"history: {_describe(exc)}",)

    @property
    def state_home(self) -> Any:
        """Directory the state files live in, or ``None``. No I/O.

        Read by the confirmation dialog so the path it promises is the path the
        worker will actually write - ``SCAN_STATE_PATH.parent`` is the right
        answer for the installed widget and the wrong one for any store built
        somewhere else."""
        return self._state_home()

    @property
    def last_state_backup(self) -> Any:
        """Newest state backup directory, or ``None`` (roadmap item 17)."""
        return self._last_backup

    @property
    def restore_note(self) -> str | None:
        """One diagnostics line about the last restore, or ``None``."""
        return self._restore_note

    def _state_home(self) -> Any:
        """The directory holding ``rollups.json`` and the scan states.

        Taken from the store's own ``path`` rather than from
        :data:`ROLLUPS_PATH`, for the same reason ``_backup_dir`` derives
        claude-swap's root from the adapter: a store built on a temporary
        directory (every test, and any future relocation) must back up ITS
        files, not the installed widget's. No store, no home, no backups - and
        the menu item stays absent rather than pointing somewhere wrong.
        """
        store = self._rollups
        try:
            path = getattr(store, "path", None) if store is not None else None
            if path is None:
                return None
            return os.path.dirname(os.fspath(path)) or "."
        except Exception as exc:
            # A store whose `path` is not a path is not a store this feature
            # can back up; it is not a reason for a click to fail, and the
            # menu item simply stays absent.
            _log(f"state home unavailable: {exc!r}")
            return None

    def _refresh_state_backups(self) -> None:
        """Re-read which backups exist. Worker thread only; never raises."""
        home = self._state_home()
        if home is None:
            self._last_backup = None
            return
        try:
            self._last_backup = statebackup.latest_backup(home)
        except Exception as exc:
            self._last_backup = None
            _log(f"could not list state backups: {_describe(exc)}")

    def _history_store(self) -> Any:
        """The mirror, constructed once, on this thread. ``None`` if unbuildable.

        A missing or broken ``history.py`` is a missing FEATURE, not a broken
        widget: the cost job carries on and the menu says so on a ``!`` line
        rather than losing the numbers it just computed (Rule 12).
        """
        if self._history is not None:
            return self._history
        try:
            from .history import HistoryStore, history_path_for

            # Beside the aggregate it mirrors, so a redirected cache never
            # appends to the installed widget's long-term record.
            self._history = HistoryStore(
                history_path_for(getattr(self._rollups, "path", None)), logger=_log
            )
        except Exception as exc:
            self._history_errors = (f"history unavailable: {_describe(exc)}",)
            return None
        return self._history

    def _mirror_history(self, rollups: Any, keep_days: int, today: str) -> None:
        """Mirror every day in the store's window. Never raises (item 8).

        Called at the end of a successful cost job, after the rollups are
        durable: the mirror must never be ahead of the aggregate it mirrors.
        The whole window goes every time rather than only the days that
        changed, which is what makes the first run a 30-day backfill and what
        lets a rebuild or an audit repair propagate; unchanged cells are not
        rewritten, so the steady-state cost is one SELECT.
        """
        if not bool(self._settings().get("history_enabled", True)):
            return
        store = self._history_store()
        if store is None:
            return
        try:
            days = rollups.last_n_days(keep_days, today=today)
        except Exception as exc:
            self._history_errors = (f"history: {_describe(exc)}",)
            return
        written = store.upsert_days(days, self._pricing)
        self._history_errors = store.errors
        # Refresh the menu's "is there anything to export" answer, but only
        # when it can have changed: a steady-state tick writes nothing and
        # already knows the mirror is non-empty, so this costs one COUNT on the
        # ticks that matter and nothing on the ones that do not.
        if written or not self._history_rows:
            self._history_rows = store.count()

    def _export_history(self, fmt: str) -> None:
        """Write the export and ASK for a reveal. Worker thread; never raises.

        The file I/O and the sqlite read happen here rather than in the menu
        callback (SPEC 2.3 keeps the AppKit thread free). The reveal does not:
        ``NSWorkspace`` is AppKit, so this parks the path (:meth:`_ask_desktop`)
        and the repaint tick makes the call on the thread AppKit documents.

        **Nothing is written when there is nothing to write.** The menu already
        hides the items in that state; this is the belt to that braces, because
        a command can be enqueued from a menu painted before ``history_enabled``
        was turned off, and the failure mode is not a harmless no-op: it is a
        header-only CSV in ``~/Downloads``, revealed in Finder, that reads as a
        record of a month in which nothing was spent.
        """
        if not bool(self._settings().get("history_enabled", True)):
            self._history_errors = (f"history: {_HISTORY_OFF_NOTE}",)
            _log(f"history: export skipped - {_HISTORY_OFF_NOTE}")
            return
        store = self._history_store()
        if store is None:
            return
        self._history_rows = store.count()
        if not self._history_rows:
            self._history_errors = (f"history: {_HISTORY_EMPTY_NOTE}",)
            _log(f"history: export skipped - {_HISTORY_EMPTY_NOTE}")
            return
        try:
            from .history import DEFAULT_EXPORT_DIR, export_history

            path = export_history(
                store, self._pricing, directory=DEFAULT_EXPORT_DIR, fmt=fmt
            )
        except Exception as exc:
            message = f"export failed: {_describe(exc)}"
            _log(f"history: {message}")
            self._history_errors = (f"history: {message}",)
            return
        self._history_errors = store.errors
        self._history_note = f"Exported: {path}"
        # The file's own name: the folder above it is the person's, and a log line keeps no path.
        _log(f"history: exported {os.path.basename(str(path))}")
        self._ask_desktop(_DESKTOP_REVEAL, path)

    # -- local dashboard (roadmap item 9) ----------------------------------

    @property
    def dashboard_note(self) -> str | None:
        """Where the last dashboard was written, or ``None`` before the first."""
        return self._dashboard_note

    @property
    def dashboard_error(self) -> str | None:
        """Why the last dashboard failed, or ``None`` when it did not."""
        return self._dashboard_error

    def _open_dashboard(self) -> None:
        """Render the dashboard, write it 0600, ASK for it to be opened.

        **Worker thread**, and all of the work: the sqlite read, the 90-day
        fold and the file write are real work and SPEC 2.3 keeps that off the
        AppKit thread. The open is not work - it is an AppKit call, and it is
        parked for the repaint tick exactly as ``_export_history`` parks its
        reveal.

        Never raises: a dashboard that could not be built is a ``!`` line, not
        a dead worker (Rule 12 - it says so rather than going quiet).

        **The first index gets a banner, not silence.** Opened before the first
        scan finishes, the page would otherwise draw a half-read corpus as
        finished charts while the menu beside it still says ``indexing…`` -
        SPEC 4.3's honesty rule broken in the one artifact that gets kept and
        re-read. The condition and the wording are the menu's own
        (``_cost_items``: no breakdown, or a partial one), so the two cannot
        drift apart, and the page is stamped rather than refused: half a corpus
        is a real measurement of half a corpus once it says so.
        """
        if not bool(self._settings().get("dashboard_enabled", True)):
            _log("dashboard: disabled by settings")
            return
        try:
            from .dashboard import build_dashboard, dashboard_path_for

            snapshot = self._snapshot
            cost = snapshot.cost
            indexing: str | None = None
            if bool(self._settings().get("cost_tracking_enabled", True)) and (
                cost is None or cost.is_partial
            ):
                # `cost.progress` is the breakdown's own view; `snapshot.progress`
                # is what the last tick published when there is no breakdown yet.
                progress = cost.progress if cost is not None else snapshot.progress
                indexing = _progress_label(progress) or "indexing…"
            dash_kwargs: dict[str, Any] = {
                "now": time.time(),
                "pricing": self._pricing,
                "indexing": indexing,
                # Beside the store it describes, so a redirected cache never
                # writes into the installed widget's home (history_path_for's
                # rule, for the same reason).
                "path": dashboard_path_for(getattr(self._rollups, "path", None)),
            }
            sub_usd = float(self._settings().get("monthly_subscription_usd", 0) or 0)
            try:
                sig = inspect.signature(build_dashboard)
                has_varkw = any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
                )
                if "monthly_subscription_usd" in sig.parameters or has_varkw:
                    dash_kwargs["monthly_subscription_usd"] = sub_usd
                if "antigravity" in sig.parameters or has_varkw:
                    dash_kwargs["antigravity"] = snapshot.antigravity
                if "sessions" in sig.parameters or has_varkw:
                    dash_kwargs["sessions"] = tuple(snapshot.sessions or ())
                if "ownership_rereads" in sig.parameters or has_varkw:
                    dash_kwargs["ownership_rereads"] = _ownership_reread_count_of(self._accounts)
                if "setup_readiness" in sig.parameters or has_varkw:
                    cur_s = self._settings()
                    dash_kwargs["setup_readiness"] = {
                        "shim_active": bool(snapshot.shim_active),
                        "hooks_installed": bool(snapshot.hooks_installed),
                        "memory_gate_installed": bool(snapshot.memory_gate_installed),
                        "codex_autoswitch_enabled": bool(
                            snapshot.codex_autoswitch_enabled
                            or cur_s.get("codex_autoswitch_enabled", False)
                        ),
                        "account_dialog_off": bool(cur_s.get("account_dialog_off", False)),
                        "account_dialog_off_supported": bool(snapshot.account_dialog_off_supported),
                        "score": int(snapshot.setup_readiness_score),
                        "total": int(snapshot.setup_readiness_total),
                    }
            except (TypeError, ValueError):
                pass
            path = build_dashboard(
                self._history_store(),
                self._rollups,
                snapshot.quota_rows,
                snapshot.accounts,
                **dash_kwargs,
            )
        except Exception as exc:
            message = f"dashboard failed: {_describe(exc, 'dashboard')}"
            _log(f"dashboard: {message}")
            self._dashboard_error = message
            return
        self._dashboard_error = None
        self._dashboard_note = f"Dashboard: {path}"
        _log(f"dashboard: wrote {path}")
        self._ask_desktop(_DESKTOP_OPEN, path)

    def _set_codex_account_enabled(self, account_id: str, flag: bool) -> None:
        """Flip one registry entry's ``enabled``. **Worker thread only.**

        The write goes through the source's own registry object rather than
        through a second reader of ``codex_accounts.json``: two writers over one
        atomic file take turns dropping each other's edits, which is the same
        trap ``state.settings_store()`` exists to avoid.
        """
        for _source, setter in self._each_source("set_account_enabled"):
            try:
                setter(account_id, flag)
            except Exception as exc:
                _log(f"codex account toggle failed: {_describe(exc)}")
            break
        else:
            registry = _codex_registry(self._sources)
            if registry is None:
                _log("codex account toggle ignored: no registry wired")
                return
            try:
                registry.set_enabled(account_id, flag)
            except Exception as exc:
                _log(f"codex account toggle failed: {_describe(exc)}")
        self._publish(replace(self._snapshot, quota_rows=self._collect_quota_rows()))

    @property
    def alive(self) -> bool:
        """Whether the worker thread is running.

        The main thread polls this: a dead worker publishes nothing, so without
        the check the menu would keep painting its last title forever with no
        error line and no way for the user to tell (Rule 12).
        """
        thread = self._thread
        return thread is not None and thread.is_alive()

    def submit(self, name: str, payload: Any = None) -> None:
        """Queue a command from the main thread; wakes the worker at once."""
        self._commands.put((name, payload))

    @property
    def cost_available(self) -> bool:
        """True when the cost side is wired (a scanner + store + prices).

        "A scanner" rather than "the Claude indexer": a machine with only a
        Codex corpus still has real cost to show, and gating on the Claude
        indexer would have made it read ``unavailable — cost modules are not
        wired`` (SPEC-CODEX 5.5).
        """
        if self._rollups is None or self._pricing is None:
            return False
        return self._indexer is not None or bool(self._sources)

    def _scanners(self) -> list[tuple[Vendor, Any]]:
        """``(vendor, scanner)`` for every corpus this widget should read.

        The Claude indexer comes first and is always included - it predates
        :class:`~cc_usage_widget.contracts.TranscriptSource` and has no
        ``available()``; the extra sources are filtered by their own
        ``available()``, because an absent ``~/.codex`` is a normal state and
        must produce no error, no empty section and no zeroed cost.
        """
        out: list[tuple[Vendor, Any]] = []
        if self._indexer is not None:
            out.append((getattr(self._indexer, "vendor", VENDOR_CLAUDE), self._indexer))
        codex_on = bool(self._settings().get("codex_tracking_enabled", True))
        for source in self._sources:
            if not callable(getattr(source, "scan_once", None)):
                # A quota-only source (SPEC-CODEX 6's live poller) has no
                # corpus, no progress and nothing to scan: it is collected by
                # _collect_quota_rows, never by the cost job. Including it
                # here killed the cost job with AttributeError: 'progress'
                # on the first tick after onboarding (2026-09-10).
                continue
            vendor = getattr(source, "vendor", VENDOR_CODEX)
            if vendor != VENDOR_CLAUDE and not codex_on:
                continue
            available = getattr(source, "available", None)
            if callable(available):
                try:
                    if not available():
                        continue
                except Exception as exc:  # a probe must never break the tick
                    _log(f"{vendor} source availability check failed: {exc!r}")
                    continue
            out.append((vendor, source))
        return out

    @property
    def extra_sources(self) -> tuple[Any, ...]:
        """The non-Claude sources actually wired (may be unavailable)."""
        return self._sources

    @property
    def source_errors(self) -> tuple[str, ...]:
        """Wiring failures of the extra sources, for the ``!`` menu lines."""
        return self._source_errors

    def source_roots(self) -> tuple[tuple[str, str], ...]:
        """``(label, path)`` per extra source **that has a corpus**.

        Filtered by :attr:`available_vendors` rather than by existence of the
        source object: a Claude-only machine must not be shown a
        ``Codex: /Users/…/.codex/sessions`` diagnostics line pointing at a
        directory that is not there. No ``stat`` happens here - this is called
        from the main thread while a menu is being built.
        """
        out: list[tuple[str, str]] = []
        present = self._available_vendors
        for source in self._sources:
            vendor = getattr(source, "vendor", VENDOR_CODEX)
            if vendor not in present:
                continue
            root = getattr(source, "root", None)
            if root is not None:
                out.append((vendor_label(vendor), str(root)))
        return tuple(out)

    def _wire_sources(self) -> None:
        """Build the extra vendor sources. **Worker thread only.**

        Deferred here rather than done in the constructor because building a
        source stats a corpus root, and the constructor runs on the AppKit main
        thread (SPEC 2.3). Runs exactly once; a missing ``codex_indexer.py`` is
        silent (a Claude-only install must see today's exact menu), while a
        module that imports but yields no usable source is surfaced - that is a
        broken feature, not an absent one.
        """
        self._antigravity_auto_wire = True
        if self._antigravity is None and bool(self._settings().get("antigravity_enabled", True)):
            self._antigravity = self._build_antigravity_monitor()
            if self._antigravity is not None:
                self._next_antigravity = 0.0
                try:
                    cached_agy = self._antigravity.snapshot()
                except Exception:
                    cached_agy = None
                if cached_agy is not None and self._snapshot.antigravity is None:
                    self._publish(replace(self._snapshot, antigravity=cached_agy))
        # Capacity: the monitor itself is built by the first job, not here, so
        # a widget with `capacity_enabled` off never constructs one. Making the
        # job due is all this needs to do.
        self._capacity_auto_wire = True
        if self._capacity is None and bool(self._settings().get("capacity_enabled", True)):
            self._next_capacity = 0.0
        # Worktrees: the job (and its engine, on its own thread) starts at the next loop pass.
        self._worktrees_auto_wire = True
        self._updater_auto_wire = True
        if bool(self._settings().get("update_check_enabled", True)) or self._mock_update_override_active():
            if self._updater is None:
                self._updater = self._build_update_monitor()
            if self._updater is not None:
                self._next_update_check = 0.0
                try:
                    cached_upd = self._updater.snapshot()
                except Exception:
                    cached_upd = None
                if cached_upd is not None and self._snapshot.update_info is None:
                    self._publish(replace(self._snapshot, update_info=cached_upd))
        if self._sources_wired or self._source_factory is None:
            return
        self._sources_wired = True
        try:
            built = tuple(self._source_factory(self._settings(), self._pricing) or ())
        except Exception as exc:
            self._source_errors = (f"codex source unavailable: {_describe(exc)}",)
            built = ()
        self._sources = built
        if built:
            _log(f"wired {len(built)} extra transcript source(s)")
        # A source wired after `start()` still gets its loop started (and the
        # current `codex_tracking_enabled` applied); `_start_sources` is
        # idempotent per source, so the ones already running are untouched.
        self._start_sources()
        self._publish(replace(self._snapshot, quota_rows=self._collect_quota_rows()))

    def _collect_quota_rows(self) -> tuple[AccountRow, ...]:
        """Read-only quota rows from the extra sources (SPEC-CODEX 4).

        Cheap by contract: a source reports what its **last scan** learned and
        must not scan here. Still worker-thread only, because "cheap" is not
        "guaranteed non-blocking" and the AppKit thread gets no I/O at all.

        Also records which extra vendors actually have a corpus
        (:attr:`available_vendors`). That answer costs a ``stat``, so it can
        only be produced here, on this thread - and the main thread needs it:
        "does this machine have Codex at all" is a question about the
        *filesystem*, not about whether a source object was constructed
        (``__main__.build()`` constructs one unconditionally). Availability is
        recorded independently of ``codex_tracking_enabled``, or switching the
        vendor off would delete the switch that turns it back on.
        """
        rows: list[AccountRow] = []
        present: list[Vendor] = []
        codex_on = bool(self._settings().get("codex_tracking_enabled", True))
        # A source that was unavailable at boot (no credential yet, feature
        # off) is started here, the tick after it becomes available; idempotent.
        self._start_sources()
        for source in self._sources:
            vendor = getattr(source, "vendor", VENDOR_CODEX)
            available = getattr(source, "available", None)
            if callable(available):
                try:
                    if not available():
                        continue
                except Exception as exc:  # a probe must never break the tick
                    _log(f"{vendor} source availability check failed: {exc!r}")
                    continue
            present.append(vendor)
            if vendor != VENDOR_CLAUDE and not codex_on:
                continue
            getter = getattr(source, "quota_rows", None)
            if not callable(getter):
                continue
            try:
                rows.extend(getter() or ())
            except Exception as exc:
                _log(f"quota_rows failed: {_describe(exc, 'quota')}")
        self._available_vendors = tuple(present)
        self._source_diagnostics = self._read_source_diagnostics()
        self._adopt_pending_codex_logins()  # CX-5: before the registry re-read
        self._codex_accounts = _codex_registry_entries(self._sources)
        # Last, and on every tick: the transcript-derived Codex row and a live
        # per-account row for the same login must never be two numbers for one
        # account (SPEC 4.3). Pure and total, so a registry toggle or a fetch
        # landing takes effect on the next tick with no restart, and with no
        # live source at all it returns the rows untouched — which is what
        # makes "zero credentials" byte-for-byte today's menu.
        return merge_quota_rows(rows)

    def _read_source_diagnostics(self) -> tuple[str, ...]:
        """Diagnostics lines from every source that offers them. Never raises.

        Gated on the registry FILE existing, for the same reason the Settings
        controls are: ``__main__.build()`` constructs the live quota source
        unconditionally, so "a source exists" says nothing about whether this
        machine uses the feature. Without the gate a Claude-only install would
        grow three new lines under Settings describing a credential directory
        it does not have - the exact regression
        ``test_absent_codex_corpus_offers_no_codex_settings`` was written for.
        ``--dry-run`` asks the sources directly and is deliberately not gated:
        it is an explicit diagnostic, not the widget's layout.
        """
        if not _codex_registry_present():
            return ()
        lines: list[str] = []
        for _source, diagnostics in self._each_source("diagnostics"):
            try:
                lines.extend(str(line) for line in (diagnostics() or ()))
            except Exception as exc:
                lines.append(f"diagnostics unavailable: {_describe(exc)}")
        return tuple(lines)

    @property
    def available_vendors(self) -> tuple[Vendor, ...]:
        """Extra vendors whose corpus existed at the last :meth:`_collect_quota_rows`.

        A plain tuple read, so the main thread may have it: the ``stat`` that
        produced it already happened on the worker.
        """
        return self._available_vendors

    def supports_index_rebuild(self) -> bool:
        """True when the rollup store can be emptied.

        A rebuild re-reads transcripts from offset 0, and ``merge`` *adds*, so
        rebuilding without first emptying the store would double-count every
        historical day. The menu item therefore only appears when the store
        exposes a clearing method - it is never faked with ``prune``.
        """
        store = self._rollups
        if store is None or (self._indexer is None and not self._sources):
            return False
        return any(callable(getattr(store, name, None)) for name in ("clear", "reset", "drop_all"))

    # -- publishing --------------------------------------------------------

    def attach_notifier(self, notifier: Any | None) -> None:
        """Wire (or clear) the transition notifier. Idempotent."""
        self._notifier = notifier

    def attach_ownership_env_probe(self, probe: Callable[[], Mapping[str, Any]] | None) -> None:
        """Wire (or clear) the ownership-environment probe. Idempotent; forces a re-probe."""
        self._ownership_env_probe = probe
        self._ownership_env = {}
        self._ownership_env_at = None

    def _ownership_env_fields(self) -> dict[str, Any]:
        """Snapshot kwargs for the ownership UI. **Worker thread only.**

        ``scoped_fallback_models`` is read every call (in-memory, lock-guarded);
        the probe fields are re-probed at most every
        :data:`OWNERSHIP_ENV_REFRESH_SECONDS` and served from cache in between.
        Never raises: a failed probe keeps the last good fields.
        """
        out: dict[str, Any] = {
            "scoped_fallback_models": _scoped_fallback_models_of(self._accounts),
        }
        probe = self._ownership_env_probe
        if probe is None:
            return out
        now = time.monotonic()
        stale = (
            self._ownership_env_at is None
            or now - self._ownership_env_at >= OWNERSHIP_ENV_REFRESH_SECONDS
        )
        if stale:
            self._ownership_env_at = now
            try:
                fresh = probe()
            except Exception as exc:
                _log(f"ownership env probe failed: {type(exc).__name__}")
                fresh = None
            if isinstance(fresh, Mapping):
                merged = dict(self._ownership_env)
                for key in _OWNERSHIP_ENV_FIELDS:
                    if key not in fresh:
                        continue
                    value = fresh[key]
                    if key == "claude_code_version":
                        merged[key] = str(value or "")
                    elif key in ("setup_readiness_score", "setup_readiness_total"):
                        merged[key] = int(value or 0)
                    else:
                        merged[key] = bool(value)
                self._ownership_env = merged
        out.update(self._ownership_env)
        return out

    def _publish(self, snapshot: UiSnapshot, *, built: Any = None) -> None:
        """Hand *snapshot*, carrying its control room, to the UI and the notifier.
        *built* is a room the caller already built at this moment (the tick's,
        as ``(now, room)``; ``room`` ``None`` for a build that raised), so it is
        not built twice."""
        snapshot = self._with_control(snapshot, built=built)
        previous = self._snapshot
        self._snapshot = snapshot
        if snapshot.capacity is not self._capacity_drawn:
            self._capacity_drawn, self._capacity_drawn_at = snapshot.capacity, time.monotonic()
        try:
            self._publish_cb(snapshot)
        except Exception as exc:  # never let the UI hand-off kill the loop
            _log(f"publish failed: {exc!r}")
        notifier = self._notifier
        if notifier is None:
            return
        # After the UI hand-off, never before: a repaint must not queue behind
        # a ledger write. The notifier itself does the sending on its own
        # daemon thread, so nothing here can block this tick (roadmap 7).
        try:
            notifier.notify(previous, snapshot)
        except Exception as exc:  # a notifier must never kill the worker
            _log(f"notify failed: {exc!r}")

    def _settings(self) -> dict[str, Any]:
        return self._snapshot.settings

    # -- the control room (SPEC-CAPACITY 13) -------------------------------

    def _quota_gate(self, snapshot: UiSnapshot, now: float | None = None) -> Any:
        """The quota half's inputs, in the engine's words, from the helpers the
        title and the Claude card already count with: :func:`_claude_room`,
        :func:`_binding_window`, :func:`_display_name`, :func:`_soonest_full_reset`.
        *now* is the wall time the room is built at; ``None`` reads the worker's
        own clock (:attr:`_control_clock_fn`), never ``time.localtime()`` bare,
        so a test that pins the clock pins ``next_reset`` too (review S4, S10)."""
        from .control import QuotaGate

        active = snapshot.active
        threshold = snapshot.autoswitch_threshold
        if threshold is None:
            threshold = _TITLE_FLEET_THRESHOLD_DEFAULT
        models = _effective_autoswitch_models(snapshot)
        notes = snapshot.account_notes or {}
        binding = _binding_window(active, models)
        noted = active is not None and active.slot in notes
        if noted:
            # A noted slot's figures are a last-good read: not room, and not shown.
            binding = None
        if active is None:
            has_room: bool | None = None
        elif noted:
            has_room = False
        elif binding is None:
            has_room = None
        else:
            has_room = binding[1] < threshold
        rooms = _claude_room(snapshot)
        next_reset = ""
        if rooms is not None and rooms[0] == 0:
            at = float(self._control_clock_fn()) if now is None else float(now)
            local = time.localtime(at)
            next_reset = _soonest_full_reset(snapshot, local.tm_hour * 60 + local.tm_min) or ""
        return QuotaGate(
            default_alias=_display_name(active) if active is not None else "",
            default_has_room=has_room,
            rooms=rooms,
            autoswitch=bool(snapshot.autoswitch_enabled),
            window=binding[0] if binding is not None else "",
            pct=binding[1] if binding is not None else None,
            next_reset=next_reset,
            usage_age=self._usage_age(snapshot, now),
        )

    def _usage_age(self, snapshot: UiSnapshot, now: float | None) -> float | None:
        """Seconds since the default login's usage was read, at *now*: the row's own age when
        the accounts were published (``usage_age_seconds``) plus the time since that publish
        (``accounts_at``), so a reading the accounts job stopped refreshing keeps ageing.
        ``None`` when the row carries no age (never a guess)."""
        active = snapshot.active
        age = getattr(active, "usage_age_seconds", None) if active is not None else None
        if isinstance(age, bool) or not isinstance(age, (int, float)) or not math.isfinite(float(age)):
            return None
        at = float(self._control_clock_fn()) if now is None else float(now)
        published = float(getattr(snapshot, "accounts_at", 0.0) or 0.0)
        since = at - published if published > 0 else 0.0
        return float(age) + max(0.0, since)

    def _build_control(self, snapshot: UiSnapshot, now: float) -> Any:
        from . import control

        aliases = {row.slot: _display_name(row) for row in snapshot.accounts}
        settings = snapshot.settings or {}
        capacity = snapshot.capacity if bool(settings.get("capacity_enabled", True)) else None
        return control.build(
            tuple(snapshot.sessions or ()),
            capacity,
            self._spend_index,
            self._quota_gate(snapshot, now),
            account_of=lambda slot: aliases.get(slot, ""),
            now=now,
            settings=settings,
            capacity_read_at=self._capacity_read_at,
            # The room already published: each memory figure it drew is held until a
            # fresh reading moves 50 MB, so the order and the numbers never flap.
            previous=snapshot.control,
        )

    def _try_build_control(self, snapshot: UiSnapshot, now: float) -> Any:
        """A room built from *snapshot* at *now*, or ``None`` when the build raised.
        A failure is one log line per failing streak, by exception type only (a
        message can carry a folder or an argv)."""
        try:
            room = self._build_control(snapshot, now)
        except Exception as exc:
            if not self._control_failing:
                _log(f"control room build failed: {type(exc).__name__}")
            self._control_failing = True
            return None
        self._control_failing = False
        return room

    def _with_control(self, snapshot: UiSnapshot, *, built: Any = None) -> UiSnapshot:
        """*snapshot* carrying a room built from its own inputs, on this thread.

        The room rides on a publish that is happening anyway, so the model adds no
        rebuild of its own; and when nothing a person can see changed
        (:func:`control.display_key`: each memory figure as drawn, which is held until
        it moves 50 MB; spend to $0.10; durations to their steps) the room already
        published is kept, object and all.

        A build that raises publishes no room at all (``control=None``): every
        surface then says the sessions could not be read, which is true for this
        pass, where keeping the old room would show rows that stopped being true.
        The clock key is cleared with it, so the tick stays quiet; the next publish
        that happens anyway builds again (review S2). *built* is ``(now, room)``
        when the caller already built at this moment."""
        from . import control

        if built is None:
            now = float(self._control_clock_fn())
            room = self._try_build_control(snapshot, now)
        else:
            now, room = built
        if room is None:
            self._control_clock = None
            self._control_said = None
            bare = snapshot if snapshot.control is None else replace(snapshot, control=None)
            return self._with_answer(bare, None, now)
        # One log line when the answer changes (its verdict or its reasons), in the model's
        # own words and two counts: what the bar said, and when, can be read back later.
        said = (room.start.verdict, room.start.reasons)
        if said != self._control_said:
            self._control_said = said
            _log(control.log_line(room))
        current = snapshot.control
        keep = current is not None and control.display_key(current) == control.display_key(room)
        # The tick compares against the room that is actually published, so its
        # clock key is taken from that one (a kept room keeps its own stamps).
        self._control_clock = self._control_clock_at(current if keep else room, snapshot, now)
        return self._with_answer(snapshot if keep else replace(snapshot, control=room),
                                 current if keep else room, now)

    def _build_needs(self, snapshot: UiSnapshot, room: Any, now: float) -> Any:
        """:func:`needs.build` over the published room and the snapshot's own parts, or ``None``
        with no room or when the build raised: one log line per failing streak, by exception
        type only (a message can carry a folder)."""
        from . import needs

        if room is None:
            return None
        active = snapshot.active
        eta = snapshot.fable_burn_eta_minutes
        try:
            built = needs.build(
                room,
                tuple(snapshot.sessions or ()),
                tuple(snapshot.accounts or ()),
                models=tuple(getattr(snapshot, "scoped_fallback_models", ()) or ()),
                notes=dict(snapshot.account_notes or {}),
                now=now,
                settings=snapshot.settings or {},
                burn_eta={active.slot: eta} if active is not None and eta is not None else None,
                # When the account rows were read: a reading older than a session's stop
                # cannot say the stop has cleared (SPEC-CAPACITY 17.1 rule 5).
                accounts_at=float(snapshot.accounts_at) if snapshot.accounts_at else None,
            )
        except Exception as exc:
            if not self._needs_failing:
                _log(f"needs build failed: {type(exc).__name__}")
            self._needs_failing = True
            return None
        self._needs_failing = False
        return built

    def _build_vendors(self, snapshot: UiSnapshot, now: float) -> tuple[Any, ...]:
        """:func:`vendors.build` from the Capacity reading while it is on and current (else no
        process count and no memory) and the snapshot's cost and Antigravity parts; ``()`` when
        the build raised, one log line per failing streak, by exception type only."""
        from . import control, vendors

        settings = snapshot.settings or {}
        capacity = snapshot.capacity if bool(settings.get("capacity_enabled", True)) else None
        if capacity is not None and not control.capacity_is_current(
            capacity, now=now, interval=self._capacity_interval(settings), read_at=self._capacity_read_at
        ):
            capacity = None
        # The proven Codex sessions of the last pass ride only with a current reading, and are
        # handed over only when there are any (a vendors module before 19.4 takes no such word).
        rows = self._codex_rows if capacity is not None else ()
        try:
            lines = tuple(vendors.build(capacity, snapshot, now=now, codex_rows=rows) if rows
                          else vendors.build(capacity, snapshot, now=now))
        except Exception as exc:
            if not self._vendors_failing:
                _log(f"vendors build failed: {type(exc).__name__}")
            self._vendors_failing = True
            return ()
        self._vendors_failing = False
        return lines

    def _with_answer(self, snapshot: UiSnapshot, room: Any, now: float) -> UiSnapshot:
        """*snapshot* carrying the needs-you answer and the vendor lines built after its room
        (SPEC-CAPACITY 17.1, 17.2). While what they draw is unchanged the objects already
        published are kept, so a menu or panel that compares them sees no change; a change in
        either rides on this publish and redraws an open panel as a changed room does."""
        from . import needs as needs_mod

        built = self._build_needs(snapshot, room, now)
        if built is not None and needs_mod.display_key(built) == needs_mod.display_key(snapshot.needs):
            built = snapshot.needs
        lines = self._build_vendors(snapshot, now)
        if _vendor_texts(lines) == _vendor_texts(snapshot.vendors):
            lines = snapshot.vendors
        if built is snapshot.needs and lines is snapshot.vendors:
            return snapshot
        return replace(snapshot, needs=built, vendors=lines)

    def _answer_moved(self, snapshot: UiSnapshot, room: Any, now: float) -> bool:
        """Whether the needs-you answer or the vendor lines built at *now* would draw something
        the published ones do not (the tick's and a Capacity pass's reason to publish)."""
        from . import needs as needs_mod, vendors

        if needs_mod.display_key(self._build_needs(snapshot, room, now)) != needs_mod.display_key(snapshot.needs):
            return True
        return vendors.display_key(self._build_vendors(snapshot, now)) != vendors.display_key(snapshot.vendors)

    def _vendors_moved(self, target: UiSnapshot) -> bool:
        """Whether the vendor lines of *target* would draw another count, spend or note than the
        published ones (memory alone rides with the next publish, as Capacity's figures do)."""
        from . import vendors

        at = float(self._control_clock_fn())
        return vendors.display_key(self._build_vendors(target, at)) != vendors.display_key(target.vendors)

    def _control_clock_at(self, room: Any, snapshot: UiSnapshot, now: float) -> tuple[Any, bool]:
        """What time alone can change in *room* at *now*: :func:`control.clock_key`
        and whether the Capacity reading is still current."""
        from . import control

        return (
            control.clock_key(room, now=now),
            control.capacity_is_current(
                snapshot.capacity,
                now=now,
                interval=self._capacity_interval(snapshot.settings),
                read_at=self._capacity_read_at,
            ),
        )

    def _control_tick(self) -> bool:
        """Republish when time alone moved what the room shows: a duration step
        (``waiting 5m+`` turning ``15m+``), a busy stamp turning background, or the
        Capacity reading growing too old to show as current. Returns whether it
        published.

        A moved clock key is only a reason to look: the room is built at this
        moment and published only when it differs from the published one by
        :func:`control.display_key`. Otherwise the new clock key is stored and
        nothing is published, so a step no surface draws costs no menu rebuild
        (review S1, S6, S8). Figures that changed without a publish (Capacity's
        figures-only passes) are no reason on their own: they ride with the next
        publish, as Capacity's own do. With no room published (none yet, or a build
        that raised) there is nothing to tick."""
        from . import control

        snapshot = self._snapshot
        room = snapshot.control
        if room is None or self._control_clock is None:
            return False
        at = float(self._control_clock_fn())
        try:
            ticked = self._control_clock_at(room, snapshot, at)
        except Exception as exc:
            _log(f"control tick failed: {type(exc).__name__}")
            return False
        if ticked == self._control_clock:
            return False
        fresh = self._try_build_control(snapshot, at)
        if (
            fresh is not None
            and control.display_key(fresh) == control.display_key(room)
            and not self._answer_moved(snapshot, room, at)
        ):
            self._control_clock = ticked
            return False
        # A build that raised publishes once with no room (S2); the tick is then quiet.
        self._publish(snapshot, built=(at, fresh))
        return True

    # -- rival actors (SPEC 5) ---------------------------------------------

    def _maybe_rescan_rivals(self, now: float) -> bool:
        """Rescan at most once per :data:`RIVAL_RESCAN_SECONDS`. Returns whether
        it did.

        The gate is separate from the scan so the cadence is testable against a
        fake clock: the promise being defended is that a 60 s UI tick does NOT
        mean a 60 s subprocess.
        """
        if now < self._next_rival_scan:
            return False
        self._next_rival_scan = now + RIVAL_RESCAN_SECONDS
        self._rescan_rivals()
        return True

    def _rescan_rivals(self) -> None:
        """Republish ``wiring_errors`` with the actors currently running.

        Worker thread only - it shells out to ``pgrep`` with a 3 s timeout, and
        the main thread may not block for 3 s (SPEC 2.3). The detector lives in
        ``__main__`` next to the pattern it uses and is imported lazily, both to
        avoid an import cycle (``__main__`` imports this module) and because a
        widget that never runs must never pay for it.
        """
        detector = self._rival_detector
        if detector is None:
            try:
                from .__main__ import _detect_rival_engines
            except Exception as exc:  # pragma: no cover - defensive
                _log(f"rival rescan unavailable: {_describe(exc)}")
                return
            detector = self._rival_detector = _detect_rival_engines
        try:
            found = tuple(detector())
        except Exception as exc:  # a failed scan must not kill the loop
            _log(f"rival rescan failed: {_describe(exc)}")
            return
        previous = self._snapshot.wiring_errors
        kept = tuple(text for text in previous if RIVAL_MARKER not in text)
        merged = kept + found
        if merged == previous:
            return
        for line in found:
            if line not in previous:
                _log(f"! {line}")
        self._publish(replace(self._snapshot, wiring_errors=merged))

    # -- the loop ----------------------------------------------------------

    def _loop(self) -> None:
        # Which backups exist is read HERE, on the worker thread, exactly once
        # per worker: the menu asks for it on the AppKit thread (SPEC 2.3), and
        # the answer only changes when this same thread makes or restores one.
        self._refresh_state_backups()
        next_ui = 0.0
        next_cost = 0.0
        # The engine's own deadline (SPEC 3.5: "claude-swap's own cadence").
        # `inf` until an accounts job has asked the adapter for one, so an
        # adapter that has no schedule to offer keeps the pre-2026-09 behaviour
        # of being ticked inside the UI job and nothing else.
        next_engine = float("inf")
        try:
            while not self._stop.is_set():
                try:
                    stop_now, next_ui, next_cost, next_engine = self._loop_once(
                        next_ui, next_cost, next_engine
                    )
                except BaseException as exc:  # noqa: BLE001 - see below
                    # `except Exception` was not enough. A CLI-shaped helper
                    # inside claude_swap calling `sys.exit()` on a fatal config
                    # error raises SystemExit, which is a BaseException: it
                    # escaped the loop, skipped the flush, and killed the thread
                    # for the rest of the process's life. The menu then painted
                    # its last title forever with no error line. Anything short
                    # of the stop event now degrades to a visible `!` row and the
                    # loop keeps its schedule.
                    if isinstance(exc, KeyboardInterrupt):
                        raise
                    self._publish(
                        replace(self._snapshot, accounts_error=_describe(exc))
                    )
                    next_ui = time.monotonic() + self._ui_interval()
                    next_cost = time.monotonic() + self._cost_interval()
                    # Re-armed by the next accounts job; never left in the past,
                    # or a raising adapter becomes a hot loop.
                    next_engine = float("inf")
                    continue
                if stop_now:
                    break
        finally:
            # Reached on every exit path, including a BaseException the guard
            # above re-raises: the flush is the only thing that closes the
            # merged-but-unsaved rollup window.
            self._flush()

    def _loop_once(
        self, next_ui: float, next_cost: float, next_engine: float = float("inf")
    ) -> tuple[bool, float, float, float]:
        """One iteration of :meth:`_loop`.

        Returns ``(stop, next_ui, next_cost, next_engine)`` - three independent
        deadlines, of which only the first two are ours. ``next_engine`` is
        claude-swap's, read back from the adapter after every tick, and is what
        stops a 15 s autoswitch interval from being served once a minute.
        """
        now = time.monotonic()
        reported = self._autoswitch_due_at(now)
        armed = self._has_armed_handoff() or self._has_compact_armed()
        # An overdue engine (``reported <= now``) wakes us at once - that is
        # the case W6 exists for. The 15 s floor lives in worker state so an
        # adapter that keeps answering "due now" is bounded to one tick per
        # floor; ``max(inf, floor)`` is still ``inf``, so an adapter with no
        # schedule buys no wake-up at all. When Thinking Guard or PreCompact
        # boundary mode is armed, wake on a 2 s cadence instead.
        floor_bound = (now + 2.0) if armed else self._engine_not_before
        next_engine = min(next_engine, max(reported, floor_bound if not armed else reported))
        tg_due = self._telegram_commands_due_at(now)
        agy_due = self._antigravity_due_at(now)
        cap_due = self._capacity_due_at(now)
        upd_due = self._update_check_due_at(now)
        due = min(next_ui, next_cost, next_engine, tg_due, agy_due, cap_due, upd_due)
        timeout = due - now
        command: tuple[str, Any] | None = None
        if timeout > 0:
            try:
                command = self._commands.get(timeout=timeout)
            except queue.Empty:
                command = None
        else:
            try:
                command = self._commands.get_nowait()
            except queue.Empty:
                command = None

        if command is not None:
            if command[0] == "__stop__":
                return True, next_ui, next_cost, next_engine
            force_ui, force_cost = self._handle_command(command)
            if force_ui:
                next_ui = 0.0
            if force_cost:
                next_cost = 0.0
                # An explicit click reads every corpus, not the one whose turn
                # it happens to be in the steady-state rotation.
                self._force_all_sources = True
            return False, next_ui, next_cost, next_engine

        now = time.monotonic()
        # W2: its own cadence, deliberately not the UI one - this is the only
        # subprocess the steady state runs. Pinned by
        # `test_the_worker_loop_actually_reaches_the_rival_gate`; a rewrite of
        # this function that drops the call fails that test rather than
        # silently reverting the widget to startup-only detection.
        self._maybe_rescan_rivals(now)
        self._maybe_poll_telegram_commands(now)
        if now >= next_ui:
            # Always re-arm, even if the job raised, so one broken read
            # cannot turn into a hot loop.
            next_ui = now + self._ui_interval()
            self._run_accounts_job(force=False)
            # That job ticked the engine too, so take its new deadline.
            fast_poll = self._has_armed_handoff() or self._has_compact_armed()
            next_engine = max(
                self._autoswitch_due_at(time.monotonic()),
                0.0 if fast_poll else self._engine_not_before,
            )
        elif now >= next_engine:
            # Re-arm BEFORE the call, in worker state: the deadline must move
            # even if the tick raises or the adapter keeps answering "due now".
            fast_poll = self._has_armed_handoff() or self._has_compact_armed()
            wake_step = 2.0 if fast_poll else AUTOSWITCH_WAKE_FLOOR_SECONDS
            self._engine_not_before = now + wake_step
            next_engine = self._engine_not_before
            self._run_autoswitch_tick()
            fast_poll = self._has_armed_handoff() or self._has_compact_armed()
            next_engine = max(
                0.0 if fast_poll else next_engine,
                self._autoswitch_due_at(time.monotonic()),
            )
        # Capacity runs AFTER the accounts job on purpose: it joins the fleet
        # rows that job just put in the snapshot (SPEC-CAPACITY 4.2), so a
        # session that started this tick is weighed this tick. Re-armed before
        # the call, like Antigravity, so a raising monitor cannot hot-loop.
        if not self._stop.is_set():
            self._capacity_tick(time.monotonic())
        if not self._stop.is_set() and time.monotonic() >= next_cost:
            next_cost = self._run_cost_job()
        if not self._stop.is_set() and time.monotonic() >= self._antigravity_due_at(time.monotonic()):
            self._next_antigravity = time.monotonic() + self._antigravity_interval()
            self._run_antigravity_job(force=False)
        if not self._stop.is_set() and time.monotonic() >= self._update_check_due_at(time.monotonic()):
            self._next_update_check = time.monotonic() + UPDATE_CHECK_FAILURE_TTL_SECONDS
            self._run_update_check_job(force=False)
        if not self._stop.is_set():
            self._worktrees_tick()
        if not self._stop.is_set():
            self._control_tick()
        return False, next_ui, next_cost, next_engine

    def _has_armed_handoff(self) -> bool:
        source = self._accounts
        checker = getattr(source, "has_armed_handoff", None)
        if source is None or not callable(checker):
            return False
        try:
            return bool(checker())
        except Exception:
            return False

    def _has_compact_armed(self) -> bool:
        source = self._accounts
        checker = getattr(source, "has_compact_armed", None)
        if source is None or not callable(checker):
            return False
        try:
            return bool(checker())
        except Exception:
            return False

    def _telegram_commands_due_at(self, now: float) -> float:
        notifier = self._notifier
        if notifier is None or not callable(getattr(notifier, "poll_telegram_commands", None)):
            return float("inf")
        settings = self._settings()
        if not (
            bool(settings.get("notifications_enabled", False))
            and bool(settings.get("telegram_notifications_enabled", False))
            and bool(settings.get("telegram_commands_enabled", False))
        ):
            return float("inf")
        return max(now, self._last_tg_poll_at + 15.0)

    def _maybe_poll_telegram_commands(self, now: float) -> None:
        if self._tg_poll_inflight or now < self._telegram_commands_due_at(now):
            return
        notifier = self._notifier
        if notifier is None or not callable(getattr(notifier, "poll_telegram_commands", None)):
            return
        self._last_tg_poll_at = now
        self._tg_poll_inflight = True
        snap = self._snapshot

        def _bg_poll() -> None:
            try:
                handlers = {
                    "best": lambda _arg: (self.submit(_CMD_SWITCH_BEST, None) or "Queued switch to best Claude slot"),
                    "switch": lambda arg: (self.submit(_CMD_SWITCH_TO, str(arg)) or f"Queued switch to Claude slot {arg}"),
                    "codex": lambda arg: (self.submit(_CMD_SWITCH_CODEX, str(arg)) or f"Queued Codex switch to {arg}"),
                }
                notifier.poll_telegram_commands(snap, handlers)
            except Exception as exc:
                _log(f"telegram command poll failed: {_describe(exc)}")
            finally:
                self._tg_poll_inflight = False

        threading.Thread(target=_bg_poll, name="cc-usage-tg-cmds", daemon=True).start()

    def _autoswitch_due_at(self, now: float) -> float:
        """Monotonic deadline of the adapter's next autoswitch evaluation.

        ``inf`` when there is no schedule to honour: no adapter, an adapter
        that predates :meth:`SwapAccountSource.next_tick_in`, autoswitch off,
        or an unreadable answer. Never guesses a cadence of its own - an
        unknown due time is "no extra wake-up", not an invented one.
        """
        if self._has_armed_handoff() or self._has_compact_armed():
            return now + 2.0
        source = self._accounts
        getter = getattr(source, "next_tick_in", None)
        if source is None or not callable(getter):
            return float("inf")
        try:
            delay = getter()
        except Exception as exc:
            _log(f"next_tick_in failed: {_describe(exc)}")
            return float("inf")
        if delay is None:
            return float("inf")
        try:
            return now + float(delay)
        except (TypeError, ValueError):
            return float("inf")

    def _run_autoswitch_tick(self) -> None:
        """One autoswitch evaluation between two UI ticks.

        Deliberately *not* :meth:`_run_accounts_job`: this path exists to give
        the engine its own due time, not to run the UI job four times as often.
        It therefore publishes only what a tick can change - a switch (rows +
        active account) or the engine's standing verdict.
        """
        accounts = self._accounts
        if accounts is None:
            return
        try:
            if not self._read_autoswitch(
                default=bool(self._settings().get("autoswitch_enabled", False))
            ):
                return
            poll_armed = getattr(accounts, "poll_armed_handoff", None)
            switched = poll_armed() if callable(poll_armed) else None
            if not switched:
                switched = accounts.evaluate_autoswitch()
            if switched:
                _log(f"autoswitch -> {switched}")
                accounts.refresh(force=True)
                rows = tuple(accounts.rows())
                # The login moved here, between two UI passes: a stop at a limit
                # written before now happened on the previous account.
                self._note_limit_hit_slot(getattr(accounts.active(), "slot", None))
                # Same diagnosis the UI job runs, so a switch published from
                # here cannot sit next to a stale error banner for a minute.
                error = self._accounts_diagnosis(rows)
                if not error:
                    _forget_failures("accounts")
                self._publish(
                    replace(
                        self._snapshot,
                        accounts=rows,
                        active=accounts.active(),
                        accounts_at=time.time(),
                        accounts_error=error,
                        autoswitch_enabled=True,
                        account_notes=_account_notes_of(accounts),
                        account_note_kinds=_account_note_kinds_of(accounts),
                        alert=_alert_of(accounts),
                        account_choice=_account_choice_of(accounts),
                        unmanaged_login=_unmanaged_login_of(accounts),
                        # The switch this tick made is the newest line of the
                        # journal; publishing rows without it would show a new
                        # active account above a "Recent switches" block that
                        # still ends on the previous one (up to 60 s).
                        recent_events=_recent_events_of(accounts),
                        switch_note=_switch_note_of(accounts),
                        autoswitch_threshold=_autoswitch_threshold_of(accounts),
                        autoswitch_models=_autoswitch_models_of(accounts),
                        autoswitch_strategy=self._read_autoswitch_strategy(),
                        **self._ownership_env_fields(),
                    )
                )
                return
            # No switch: the tick can still have changed the standing verdict
            # (all-exhausted, a quarantine) or appended a journal line (a
            # no-viable-target verdict, a detected external switch), and a
            # verdict the menu bar shows a minute late is the stale-state bug
            # the alert exists to end.
            alert = _alert_of(accounts)
            choice = _account_choice_of(accounts)
            events = _recent_events_of(accounts)
            unmanaged = _unmanaged_login_of(accounts)
            fallback = _scoped_fallback_models_of(accounts)
            if (
                alert != self._snapshot.alert
                or choice != self._snapshot.account_choice
                or events != self._snapshot.recent_events
                or unmanaged != self._snapshot.unmanaged_login
                or fallback != self._snapshot.scoped_fallback_models
            ):
                self._publish(
                    replace(
                        self._snapshot,
                        alert=alert,
                        account_choice=choice,
                        unmanaged_login=unmanaged,
                        recent_events=events,
                        switch_note=_switch_note_of(accounts),
                        scoped_fallback_models=fallback,
                    )
                )
        except Exception as exc:
            self._publish(
                replace(self._snapshot, accounts_error=_describe(exc, "accounts"))
            )

    def _flush(self) -> None:
        """Last save before the thread exits - still off the main thread.

        The indexer persists an advanced offset as soon as it reads bytes, so a
        delta that was merged but never saved would be counted as consumed and
        lost. Saving here closes that window at quit; ``save`` is a no-op when
        the store is clean.
        """
        if self._restore_frozen:
            # The files on disk are the restored ones and this process never
            # read the offsets that go with them; a "helpful" last save here
            # would undo the restore at the exact moment nobody is watching.
            _log(f"flush skipped: state restored from {self._restore_frozen}")
            return
        store = self._rollups
        if store is not None and self._rollups_loaded:
            try:
                store.save()
            except Exception as exc:
                _log(f"final rollup save failed: {_describe(exc)}")
        # Offsets last, and only now that the tokens they consumed are durable.
        # ``final`` also flushes every dedup sidecar, committed or not.
        self._commit_scan_state(final=True)

    def _all_scanners(self) -> list[tuple[Vendor, Any]]:
        """Every scanner ever wired, available or not.

        ``_scanners`` answers "what should this tick read"; this answers "whose
        state do we own". A source that has gone unavailable since its last
        scan - a removed volume, a toggled-off vendor - still has offsets that
        must be committed and flushed, or the tokens it already counted are
        lost.
        """
        out: list[tuple[Vendor, Any]] = []
        if self._indexer is not None:
            out.append((getattr(self._indexer, "vendor", VENDOR_CLAUDE), self._indexer))
        for source in self._sources:
            out.append((getattr(source, "vendor", VENDOR_CODEX), source))
        return out

    def _commit_scan_state(self, *, final: bool = False) -> None:
        """Persist every scanner's offsets, for those that defer it to us.

        Ordering is the whole point: the rollup must be on disk *before* the
        offsets that say those bytes were consumed. The reverse order turns any
        crash in the window into a permanent, invisible undercount that survives
        restarts and is only curable via ``Rebuild cost index``. With two
        vendors the rule is unchanged and now applies to both - one shared
        ``rollups.json``, one scan-state file per vendor (SPEC-CODEX 4).

        drift-1: each scanner's dedup sidecar is flushed right after its own
        offsets commit lands (``commit_state`` returned anything but False), so
        the sidecar is never older than the offsets it pairs with; before this
        the shutdown flush was its only writer. *final* (the quit path) flushes
        every sidecar regardless, as the old shutdown loop did.
        """
        for _vendor, scanner in self._all_scanners():
            commit = getattr(scanner, "commit_state", None)
            committed: Any = None
            if callable(commit):
                try:
                    committed = commit()
                except Exception as exc:
                    _log(f"scan-state commit failed: {_describe(exc)}")
                    committed = False
            elif not final:
                continue
            if committed is False and not final:
                continue
            flush_dedup = getattr(scanner, "flush_dedup", None)
            if callable(flush_dedup):
                try:
                    flush_dedup()
                except Exception as exc:
                    _log(f"dedup flush failed: {_describe(exc)}")

    def _ui_interval(self) -> float:
        """The accounts refresh interval: :func:`control.accounts_interval`, the one spelling
        the quota half also judges an old usage reading by (SPEC-CAPACITY 17.3)."""
        from .control import accounts_interval

        return accounts_interval(self._settings())

    def _cost_interval(self) -> float:
        low, high = SETTINGS_BOUNDS["cost_interval_seconds"]
        try:
            value = int(self._settings().get("cost_interval_seconds", 300))
        except (TypeError, ValueError):
            value = int(SETTINGS_DEFAULTS["cost_interval_seconds"])
        return float(min(max(value, low), high))

    def _antigravity_interval(self) -> float:
        low, high = SETTINGS_BOUNDS["antigravity_poll_interval_seconds"]
        try:
            value = int(self._settings().get("antigravity_poll_interval_seconds", 300))
        except (TypeError, ValueError):
            value = int(SETTINGS_DEFAULTS["antigravity_poll_interval_seconds"])
        return float(min(max(value, low), high))

    def _build_antigravity_monitor(self) -> Any | None:
        try:
            from .antigravity import AntigravityMonitor
        except Exception as exc:
            _log(f"antigravity monitor unavailable: {_describe(exc, 'antigravity')}")
            return None
        try:
            return AntigravityMonitor(settings=self._settings, log=_log)
        except Exception as exc:
            _log(f"antigravity monitor init failed: {_describe(exc, 'antigravity')}")
            return None

    def _antigravity_due_at(self, now: float) -> float:
        del now
        if not bool(self._settings().get("antigravity_enabled", True)):
            return float("inf")
        if self._antigravity is None and not self._antigravity_auto_wire:
            return float("inf")
        return self._next_antigravity

    def _run_antigravity_job(self, *, force: bool = False) -> None:
        """Poll :class:`AntigravityMonitor` off the AppKit thread.

        When ``antigravity_enabled`` is ``False``, skips ALL I/O and clears
        ``snapshot.antigravity`` to ``None`` cleanly.
        """
        if not bool(self._settings().get("antigravity_enabled", True)):
            if self._snapshot.antigravity is not None:
                self._publish(replace(self._snapshot, antigravity=None))
            return
        if self._antigravity is None and self._antigravity_auto_wire:
            self._antigravity = self._build_antigravity_monitor()
        monitor = self._antigravity
        if monitor is None:
            return
        try:
            snap = monitor.refresh(force=force)
        except Exception as exc:
            _log(f"antigravity refresh failed: {_describe(exc, 'antigravity')}")
            return
        if snap is not self._snapshot.antigravity:
            self._publish(replace(self._snapshot, antigravity=snap))

    # -- Capacity (SPEC-CAPACITY 4.2, 4.9) ----------------------------------

    def _capacity_interval(self, settings: Mapping[str, Any] | None = None) -> float:
        """The pace, clamped by ``SETTINGS_BOUNDS``. *settings* overrides the
        snapshot's: ``_set_setting`` re-arms BEFORE it publishes the new value."""
        low, high = SETTINGS_BOUNDS["capacity_interval_seconds"]
        source = self._settings() if settings is None else settings
        try:
            value = int(source.get("capacity_interval_seconds", 10))
        except (TypeError, ValueError):
            value = int(SETTINGS_DEFAULTS["capacity_interval_seconds"])
        return float(min(max(value, low), high))

    def _build_capacity_monitor(self) -> Any | None:
        try:
            from .capacity import CapacityMonitor
        except Exception as exc:
            _log(f"capacity monitor unavailable: {type(exc).__name__}")
            return None
        try:
            return CapacityMonitor(settings=self._settings, log=_log)
        except Exception as exc:
            _log(f"capacity monitor init failed: {type(exc).__name__}")
            return None

    def _capacity_due_at(self, now: float) -> float:
        """When the capacity job is next due, as a monotonic instant.

        Switched off, it is never due - except once, when a figure is still in
        the snapshot from before the switch: the job then runs only to clear
        it, so the menu cannot keep drawing a machine reading that is no
        longer being taken, whichever path changed the setting."""
        del now
        if not bool(self._settings().get("capacity_enabled", True)):
            return 0.0 if self._snapshot.capacity is not None else float("inf")
        if self._capacity is None and not self._capacity_auto_wire:
            return float("inf")
        follow_up = self._capacity_follow_up_at
        return self._next_capacity if follow_up is None else min(self._next_capacity, follow_up)

    def _capacity_tick(self, now: float) -> bool:
        """Run the capacity job when it is due at *now*; whether it ran.

        Re-armed by the interval BEFORE the call, so a raising monitor cannot
        hot-loop. The pass that follows a stop (:meth:`_capacity_stop`) is a
        forced one: it must draw a row going from "stopping" to gone or to
        "still running" even when nothing the regular pass publishes for has
        moved, and it is cleared before the call for the same reason."""
        if now < self._capacity_due_at(now):
            return False
        follow_up = self._capacity_follow_up_at
        forced = follow_up is not None and now >= follow_up
        if forced:
            self._capacity_follow_up_at = None
        self._next_capacity = now + self._capacity_interval()
        self._run_capacity_job(force=forced)
        return True

    def _capacity_stop(self, identities: Sequence[tuple[int, int]], *, force: bool) -> None:
        """SPEC-CAPACITY 4.10 and 12.4 on the worker: the person has confirmed, and
        each identity is judged again, now, by :mod:`capacity_stop`.

        * Stop is ``SIGTERM`` to each root; one that was sent is told to the
          engine (``note_stop``) so its row reads "stopping…". Force stop is
          ``SIGKILL`` to one tree. "Stop all" is the same command with several
          identities: one that is no longer stoppable is refused and the rest go on.
        * One log line per action: the label, the evidence the person saw, the
          outcome and the refusal code. Never an argv, a path or an exception's text.
        * A refused or failed action is told once in the menu's problem lines,
          the label and the refusal's sentence, as a failed account switch is
          told in its error line; a sent one says nothing more than its row.
        * Then it draws: one forced pass now, and one more forced pass
          :data:`capacity.STOP_GRACE_SECONDS` plus
          :data:`CAPACITY_STOP_FOLLOW_UP_MARGIN_SECONDS` later, through the
          loop's own deadline. No thread, no sleep.

        Off (``capacity_enabled`` False), nothing is judged and nothing is signalled."""
        from . import capacity_stop
        from .capacity import STOP_GRACE_SECONDS

        verb = "force stop" if force else "stop"
        if not bool(self._settings().get("capacity_enabled", True)):
            _log(f"capacity {verb} ignored: Capacity is off")
            return
        if self._capacity is None and self._capacity_auto_wire:
            self._capacity = self._build_capacity_monitor()
        monitor = self._capacity
        if monitor is None:
            _log(f"capacity {verb} ignored: no process readings")
            return
        shown = {
            (int(getattr(row, "pid", 0)), int(getattr(row, "start_us", 0))): row
            for row in (getattr(self._snapshot.capacity, "leftovers", ()) or ())
        }
        told: list[str] = []
        for pid, start_us in identities:
            try:
                if force:
                    result = capacity_stop.force_stop(
                        pid, start_us, judge=monitor.judge, identity=monitor.identity, killer=self._capacity_killer
                    )
                else:
                    # The start is read again right before the signal (the second read of wave 5):
                    # named here, so it does not rest on what the judge happens to be bound to.
                    result = capacity_stop.stop(pid, start_us, judge=monitor.judge, identity=monitor.identity,
                                                killer=self._capacity_killer)
            except Exception as exc:  # capacity_stop never raises; this keeps the loop if it ever does
                _log(f"capacity {verb} failed: {_short_failure(exc)}")
                result = capacity_stop.could_not_finish(pid, start_us)
            row = shown.get((pid, start_us))
            label = (result.label or str(getattr(row, "label", "") or "") or "a process")[:48]
            evidence = str(getattr(row, "evidence", "") or "")[:64]
            if result.outcome == capacity_stop.OUTCOME_SENT and not force:
                try:
                    monitor.note_stop(pid, start_us)
                except Exception as exc:
                    _log(f"capacity: note_stop failed: {_short_failure(exc)}")
            detail = f" ({result.refusal})" if result.refusal else ""
            if force and result.signalled:
                detail += f", {len(result.signalled)} ended, {len(result.skipped)} skipped"
            _log(f"capacity {verb}: {label}{f' [{evidence}]' if evidence else ''} {result.outcome}{detail}")
            if result.outcome in (capacity_stop.OUTCOME_REFUSED, capacity_stop.OUTCOME_FAILED):
                told.append(f"{CAPACITY_STOP_NOTE_MARKER} {label}: {result.message}")
        now = self._capacity_monotonic()
        self._tell_capacity_stop(tuple(told), now)
        self._capacity_follow_up_at = now + STOP_GRACE_SECONDS + CAPACITY_STOP_FOLLOW_UP_MARGIN_SECONDS
        self._next_capacity = now + self._capacity_interval()
        self._run_capacity_job(force=True)

    def _session_end_reads(self) -> tuple[Any, Any]:
        """``(registry rows, process table)`` read now, for :meth:`_session_end`: the fleet's
        rows (with their limit marks) from one fresh :func:`fleet.collect` pass, with the
        same arguments :meth:`_collect_fleet` gives it, and the live process table (``None``
        when none can be read: then nothing is sent).

        A fleet pass that fails raises here, and :meth:`_session_end` ends the call as failed
        with :func:`session_end.not_checked`. It is called straight rather than through
        :meth:`_collect_fleet`, whose failure is only the text of a note (review C9): matching
        that text would turn an unreadable registry into an empty one, refused with the wrong
        sentence, the day the note is reworded. A test replaces :attr:`_session_end_reader`,
        or ``fleet.collect`` and ``procs.default_table`` to run this method itself."""
        from . import procs

        snap = self._snapshot
        active = snap.active
        emails = {
            row.slot: row.email
            for row in tuple(snap.accounts or ())
            if row.vendor == VENDOR_CLAUDE and row.email
        }
        fleet_snapshot = fleet.collect(
            backup_dir=self._backup_dir(),
            active_slot=active.slot if active is not None else None,
            emails=emails,
        )
        return tuple(fleet_snapshot.sessions), procs.default_table()

    def _session_end(self, pid: int, start_us: int) -> None:
        """SPEC-CAPACITY 15.6 on the worker: the person has said yes to ending one idle
        session, and :func:`session_end.end` reads the registry and the process table again
        and sends one ``SIGTERM`` only if it is still the same idle session of this user.

        * One log line, from the module: the outcome and the refusal code, no name.
        * A refusal or a failure is told once in the menu's problem lines, as a refused
          Stop is (:meth:`_tell_capacity_stop`: the same marker, replaced by the next stop
          and dropped after :data:`CAPACITY_STOP_NOTE_SECONDS`), with the session's name
          from the room that drew the row. A sent one says nothing more.
        * After a sent signal the sessions are read again at once (the ``accounts`` and
          ``capacity`` wake), so the row goes as soon as the registry lets go of it."""
        from . import session_end

        room = self._snapshot.control
        shown = next(
            (line for line in (getattr(room, "sessions", ()) or ())
             if (int(getattr(line, "pid", 0)), int(getattr(line, "start_us", 0))) == (pid, start_us)),
            None,
        )
        name = " ".join(_shown_session_name(shown).split())[:48] or "a session"
        try:
            reader = self._session_end_reader or self._session_end_reads
            rows, table = reader()
            result = session_end.end(pid, start_us, sessions=rows, table=table,
                                     killer=self._session_end_killer, log=_log)
        except Exception as exc:  # end() never raises; the reads might
            _log(f"session end failed: {type(exc).__name__}")
            result = session_end.not_checked(pid, start_us)
        if result.outcome in (session_end.OUTCOME_REFUSED, session_end.OUTCOME_FAILED):
            self._tell_capacity_stop(
                (f"{CAPACITY_STOP_NOTE_MARKER} the session {name}: {result.message}",), self._capacity_monotonic()
            )
            return
        if result.outcome == session_end.OUTCOME_SENT:
            self._handle_external_wake(("accounts", "capacity"))

    def _session_folder_reads(self) -> Any:
        """The registry rows read now, for :meth:`_session_open_folder`: one fresh
        :func:`fleet.collect` pass with the arguments :meth:`_session_end_reads` gives it. No
        process table: a reveal sends nothing to any process. A pass that fails raises, and
        the click is told as a folder that could not be read."""
        snap = self._snapshot
        active = snap.active
        emails = {
            row.slot: row.email
            for row in tuple(snap.accounts or ())
            if row.vendor == VENDOR_CLAUDE and row.email
        }
        fleet_snapshot = fleet.collect(
            backup_dir=self._backup_dir(),
            active_slot=active.slot if active is not None else None,
            emails=emails,
        )
        return tuple(fleet_snapshot.sessions)

    def _tell_session_folder(self, text: str, now: float) -> None:
        """Replace the "Could not show the folder of" line with *text* (or take it out with
        ``""``), publishing only when the menu's problem lines changed."""
        errors = self._snapshot.wiring_errors
        kept = tuple(line for line in errors if not line.startswith(SESSION_FOLDER_NOTE_MARKER))
        lines = (text,) if text else ()
        if lines:
            self._session_folder_note_until = now + CAPACITY_STOP_NOTE_SECONDS
        if kept + lines != errors:
            self._publish(replace(self._snapshot, wiring_errors=kept + lines))

    def _session_open_folder(self, pid: int, start_us: int, session_id: str) -> None:
        """SPEC-CAPACITY 18.1 on the worker: show the folder of the session row the person
        clicked. The folder is read again from the registry, for that pid, that process
        start and that session id, at the click: the row was drawn up to a minute ago, and
        its pid may since belong to another session in another folder.

        * A registry row must have the same pid, the same session id and a ``procStart``
          that agrees with the row's start to within :data:`control.START_TOLERANCE_SECONDS`;
          else nothing is shown and the menu says once that the session ended or changed. The
          start alone is not enough: two seconds of tolerance can match another session's row
          on the same pid (review O1).
        * The reveal is parked for the AppKit thread (:data:`_DESKTOP_REVEAL_SESSION`) with
          the row's name, so neither this log line nor the reveal's names the folder.
        * A read that fails is told as a folder that could not be read; its error by type."""
        from .control import START_TOLERANCE_SECONDS

        room = self._snapshot.control
        shown = next(
            (line for line in (getattr(room, "sessions", ()) or ())
             if (int(getattr(line, "pid", 0)), int(getattr(line, "start_us", 0))) == (pid, start_us)),
            None,
        )
        name = " ".join(_shown_session_name(shown).split())[:48] or "a session"
        now = self._capacity_monotonic()
        try:
            reader = self._session_folder_reader or self._session_folder_reads
            rows = reader()
        except Exception as exc:
            _log(f"session folder: the registry could not be read ({type(exc).__name__})")
            rows = None
        if rows is None:
            self._tell_session_folder(
                f"{SESSION_FOLDER_NOTE_MARKER} {name}: the sessions could not be read again.", now)
            return
        on_pid = tuple(r for r in tuple(rows) if int(getattr(r, "pid", 0) or 0) == pid)
        if not on_pid:
            _log(f"session folder: refused for {name} (gone)")
            self._tell_session_folder(f"{SESSION_FOLDER_NOTE_MARKER} {name}: the session has ended.", now)
            return

        def same(candidate: Any) -> bool:
            proc_start = getattr(candidate, "proc_start", None)
            return (
                str(getattr(candidate, "session_id", "") or "") == session_id
                and isinstance(proc_start, (int, float)) and not isinstance(proc_start, bool)
                and math.isfinite(float(proc_start))
                and abs(start_us / 1_000_000.0 - float(proc_start)) <= START_TOLERANCE_SECONDS
            )

        row = next((r for r in on_pid if same(r)), None)
        if row is None:
            _log(f"session folder: refused for {name} (changed)")
            self._tell_session_folder(
                f"{SESSION_FOLDER_NOTE_MARKER} {name}: its process is another session now.", now)
            return
        folder = str(getattr(row, "cwd", "") or "")
        if not folder or not os.path.isabs(folder):
            _log(f"session folder: refused for {name} (no folder)")
            self._tell_session_folder(f"{SESSION_FOLDER_NOTE_MARKER} {name}: its folder is not known.", now)
            return
        self._tell_session_folder("", now)
        _log(f"session folder: showing the folder of session {name}")
        self._ask_desktop(_DESKTOP_REVEAL_SESSION, (folder, name))

    # -- Quit and Restart for the big apps (SPEC-CAPACITY 16.3) ---------------------------

    def _apps_proc_table(self) -> Any:
        """The one process table the apps are read with: a test's when given, else the live
        table, built on first use and kept (``LibprocTable``: "construct it once and keep it").
        A live table reads the kernel at each call, so keeping it keeps nothing stale."""
        if self._apps_table is not None:
            return self._apps_table
        if self._apps_live_table is None:
            from . import procs

            self._apps_live_table = procs.default_table()
        return self._apps_live_table

    def _apps_hosts(self) -> tuple[Any, Any]:
        """``(hosts, parent_of)`` read now from the kept process table: the pids that host a
        live Claude Code or Codex session (the registry's sessions and every CLI in the table),
        and a parent reader. ``(None, None)`` when no table can be read."""
        from . import apps

        table = self._apps_proc_table()
        return apps.session_hosts(table, tuple(self._snapshot.sessions or ())), apps.table_parent_of(table)

    def _apps_drawn_hosts(self) -> tuple[Any, Any]:
        """The hosts for DRAWING the offers: read at most once a minute, since each read walks
        every process and often forks ``ps`` (review SHOULD 3). A minute-old answer can only
        draw a Quit that the action then refuses: :meth:`_app_fresh_hosts` reads again right
        before anything is sent. An unread answer is not kept, so the next pass tries again."""
        now = self._capacity_monotonic()
        at = self._apps_hosts_at
        if self._apps_hosts_last is not None and at is not None and 0.0 <= now - at < _APPS_HOSTS_DRAW_SECONDS:
            return self._apps_hosts_last
        hosts, parent_of = (self._apps_hosts_reader or self._apps_hosts)()
        if hosts is None:
            self._apps_hosts_last, self._apps_hosts_at = None, None
        else:
            self._apps_hosts_last, self._apps_hosts_at = (hosts, parent_of), now
        return hosts, parent_of

    def _read_apps(self, snap: Any) -> bool:
        """Build the offers from this Capacity reading (SPEC-CAPACITY 16.3) into the worker's
        snapshot, on this thread, and note this minute's point of every group's line. Whether
        what the Memory page draws moved: which apps are offered, why not, and their names.
        A footprint or a history point alone is not a reason to rebuild the menu (trap 2.8):
        it rides with the next publish. The session hosts are read only when a group of 1 GiB
        or more names a running app, and then at most once a minute; the kept process table is
        handed to the listing, the hosts and the offers (one table, not one per read). A
        listing a test gave is never measured against the live table. A failure is logged by
        type and leaves no offer: an app that could not be judged is not offered."""
        from . import apps

        if self._apps_history is None:
            self._apps_history = apps.AppHistory()
        try:
            self._apps_history.record(snap, time.time())
            if self._apps_reader is not None:
                running = self._apps_reader()
                table = self._apps_table
            else:
                table = self._apps_proc_table()
                running = apps.list_running_apps(table=table)
            hosts, parent_of = (None, None)
            if apps._any_candidate(snap, running):
                hosts, parent_of = self._apps_drawn_hosts()
            offers = apps.offers(snap, hosts, running, history=self._apps_history.snapshot(), parent_of=parent_of,
                                 table=table)
        except Exception as exc:  # noqa: BLE001 - one failed read must not end the pass
            _log(f"apps read failed: {type(exc).__name__}")
            offers = ()
        before = tuple(getattr(self._snapshot, "apps", ()) or ())
        self._snapshot = replace(self._snapshot, apps=offers)
        return _apps_key(before) != _apps_key(offers)

    def _app_title(self, ident: tuple[str, int, float]) -> str:
        """The name the person saw on the row, from the published offers; never read again."""
        for offer in tuple(getattr(self._snapshot, "apps", ()) or ()):
            if (getattr(offer, "bundle_id", ""), getattr(offer, "pid", 0)) == ident[:2]:
                return " ".join(str(getattr(offer, "title", "") or "").split())[:48]
        return ""

    def _app_fresh_listing(self) -> Callable[[], Any]:
        """The running apps, listed when called (right before anything is sent), with the
        kept process table for a launch time AppKit does not know."""
        from . import apps

        if self._apps_reader is not None:
            return self._apps_reader
        return lambda: apps.list_running_apps(table=self._apps_proc_table())

    def _app_fresh_hosts(self) -> Any:
        """The hosts read NOW, for the action: never the copy kept for drawing, so a Quit
        drawn a minute ago cannot be sent to an app a session has started in since."""
        return (self._apps_hosts_reader or self._apps_hosts)()[0]

    def _app_quit(self, ident: tuple[str, int, float]) -> None:
        """SPEC-CAPACITY 16.3 on the worker: the person said yes to quitting one app, and
        :func:`apps.quit` lists the running apps again and asks it to quit, politely, only if
        it is still the same process with the same launch time and hosts no session. A quit
        returns at once (the app decides), so it runs here; the result goes through
        :meth:`_app_news`, as a restart's does."""
        from . import apps

        try:
            result = apps.quit(ident, running_apps=self._app_fresh_listing(), terminator=self._apps_terminator,
                               log=_log, hosts=self._app_fresh_hosts)
        except Exception as exc:  # quit() never raises; a seam of ours might
            _log(f"app quit failed: {type(exc).__name__}")
            result = apps.AppResult(apps.OUTCOME_FAILED, message=apps._MSG_BROKE_OFF)
        self._app_news((ident, result))

    def _app_restart(self, ident: tuple[str, int, float]) -> None:
        """A restart waits up to a minute for the app to quit, so it runs on a thread of its
        own and hands its result back through :data:`_CMD_APP_NEWS`: the worker's loop (every
        other job, every publish) never waits for an app deciding whether to save. One
        restart at a time; a second, while one runs, is told and sends nothing."""
        from . import apps

        running = self._apps_restarting
        if running is not None and running.is_alive():
            _log("app restart: refused (busy)")
            title = self._app_title(ident) or "the app"
            self._tell_capacity_stop(
                (f"{CAPACITY_STOP_NOTE_MARKER} {title}: another restart is still under way, so nothing was sent.",),
                self._capacity_monotonic(),
            )
            return
        reader = self._app_fresh_listing()
        terminator, opener, waiter = self._apps_terminator, self._apps_opener, self._apps_waiter
        hosts = self._app_fresh_hosts

        def run() -> None:
            try:
                result = apps.restart(ident, running_apps=reader, terminator=terminator, opener=opener,
                                      waiter=waiter, log=_log, hosts=hosts)
            except Exception as exc:  # restart() never raises; a seam of ours might
                _log(f"app restart failed: {type(exc).__name__}")
                result = apps.AppResult(apps.OUTCOME_FAILED, message=apps._MSG_BROKE_OFF)
            self.submit(_CMD_APP_NEWS, (ident, result))

        thread = threading.Thread(target=run, name="cc-usage-widget-app-restart", daemon=True)
        self._apps_restarting = thread
        thread.start()

    def _app_news(self, news: Any) -> None:
        """Tell the menu what a quit or a restart did, from THIS thread. A refusal or a
        failure is told once in the problem lines, the way a refused Stop is (the same marker,
        replaced by the next one and dropped after :data:`CAPACITY_STOP_NOTE_SECONDS`), with
        the app's name and the module's sentence, never a path. A sent one wakes Capacity, so
        the row goes once the app has quit."""
        from . import apps

        if not (isinstance(news, tuple) and len(news) == 2 and isinstance(news[1], apps.AppResult)):
            _log("apps: ignored malformed news")
            return
        ident, result = news
        if result.outcome in (apps.OUTCOME_REFUSED, apps.OUTCOME_FAILED):
            title = apps._clean_title(result.title) or (self._app_title(ident) if isinstance(ident, tuple) else "")
            self._tell_capacity_stop(
                (f"{CAPACITY_STOP_NOTE_MARKER} {title or 'the app'}: {result.message}",), self._capacity_monotonic()
            )
            return
        if result.outcome == apps.OUTCOME_SENT:
            self._handle_external_wake(("capacity",))

    def _tell_capacity_stop(self, lines: tuple[str, ...], now: float) -> None:
        """Replace the "Could not stop" lines with *lines*, and publish when that
        changed what the menu says. The menu's problem lines draw
        ``wiring_errors`` already; the rival rescan and the self check keep
        lines that are not theirs."""
        errors = self._snapshot.wiring_errors
        kept = tuple(text for text in errors if not text.startswith(CAPACITY_STOP_NOTE_MARKER))
        if lines:
            self._capacity_stop_note_until = now + CAPACITY_STOP_NOTE_SECONDS
        if kept + lines != errors:
            self._publish(replace(self._snapshot, wiring_errors=kept + lines))

    def _expire_capacity_stop_note(self, now: float) -> None:
        """Take the "Could not stop" lines out once they have stood for
        :data:`CAPACITY_STOP_NOTE_SECONDS`, and the "Could not show the folder of" line
        likewise. Stored, not published: the next publish of any job carries it, so the
        expiry costs no menu rebuild."""
        errors = self._snapshot.wiring_errors
        if now >= self._session_folder_note_until and any(
                text.startswith(SESSION_FOLDER_NOTE_MARKER) for text in errors):
            errors = tuple(text for text in errors if not text.startswith(SESSION_FOLDER_NOTE_MARKER))
            self._snapshot = replace(self._snapshot, wiring_errors=errors)
        if now < self._capacity_stop_note_until or not any(text.startswith(CAPACITY_STOP_NOTE_MARKER) for text in errors):
            return
        kept = tuple(text for text in errors if not text.startswith(CAPACITY_STOP_NOTE_MARKER))
        self._snapshot = replace(self._snapshot, wiring_errors=kept)

    def _read_queue(self) -> bool:
        """Read the heavy-check queue once (SPEC-CAPACITY 15.7) into the worker's snapshot, on
        this thread. Whether what a surface draws from it moved since the last reading
        (:func:`heavy_queue.queue_key`): the first reading after none moves nothing, since the
        Capacity publish that goes with it carries it. A reading that is the same but for its
        time is stored, not published. A reader that raises is logged by type alone and keeps
        the last reading while it is young (:meth:`_drop_stale_queue`): :func:`heavy_queue.read_queue`
        never raises, a test's might."""
        from . import heavy_queue

        reader = self._queue_reader or heavy_queue.read_queue
        try:
            state = reader()
        except Exception as exc:  # noqa: BLE001 - one failed read must not end the pass
            _log(f"heavy queue read failed: {type(exc).__name__}")
            return self._drop_stale_queue()
        before = getattr(self._snapshot, "queue", None)
        self._snapshot = replace(self._snapshot, queue=state)
        return before is not None and heavy_queue.queue_key(before) != heavy_queue.queue_key(state)

    def _drop_stale_queue(self) -> bool:
        """Drop the stored heavy-check reading once it is older than :data:`QUEUE_MAX_AGE_INTERVALS`
        Capacity intervals by its own ``read_at`` (wall clock, as the reader stamps it), or when
        that time is in the future (the clock moved back, so its age is not known). Whether it
        dropped one: the caller publishes, since ``None`` draws ``not read`` where the old
        reading drew counts. A young reading stays: one failed pass is not a reason to blank it."""
        state = getattr(self._snapshot, "queue", None)
        if state is None:
            return False
        try:
            age = time.time() - float(getattr(state, "read_at", 0.0) or 0.0)
        except (TypeError, ValueError):
            age = -1.0
        if 0.0 <= age <= QUEUE_MAX_AGE_INTERVALS * self._capacity_interval():
            return False
        self._snapshot = replace(self._snapshot, queue=None)
        return True

    # -- wave 7: MCP servers, tuning, proven Codex sessions, containers (SPEC-CAPACITY 19) ----

    def _wave7_reads_this_mac(self) -> bool:
        """Whether the wave-7 work that reads this Mac or writes a file may run with the real
        modules: only beside a Capacity monitor that reads the live process table, by the test
        the leftovers' launchd reader uses (``capacity.reads_live_processes`` on its table), and
        never under the test switch (:data:`_NO_REVEAL_ENV`). A wired flag alone is not enough:
        a test that wired a worker over a stand-in monitor, or ran a real pass, folded the real
        queue's totals into a ``tuning.json`` in the checkout (the wave-7 join)."""
        if os.environ.get(_NO_REVEAL_ENV):
            return False
        try:
            from .capacity import reads_live_processes
        except Exception:  # noqa: BLE001 - no engine, no live table
            return False
        return reads_live_processes(getattr(self._capacity, "_table", None))

    def _wave7(self, name: str, *, machine: bool = False) -> Any:
        """The module *name*, or ``None`` when it is missing or the worker is not wired (a test's
        worker reads nothing unless the test gives :attr:`_wave7_loader`). *machine*: the module
        reads this Mac or writes a file, so without a test's loader it is used only where
        :meth:`_wave7_reads_this_mac` says so."""
        loader = self._wave7_loader
        if loader is None:
            if not self._capacity_auto_wire:
                return None
            if machine and not self._wave7_reads_this_mac():
                return None
            loader = _import_optional
        try:
            return loader(name)
        except Exception:  # noqa: BLE001 - a loader that raises is a missing module
            return None

    def _streak(self, attr: str, label: str, exc: BaseException | None) -> None:
        """One log line per failing streak, by exception type only (a message can carry a folder,
        an argv or a container's name): *attr* is the streak's flag."""
        self._streak_named(attr, label, "" if exc is None else type(exc).__name__)

    def _streak_named(self, attr: str, label: str, error: str) -> None:
        """:meth:`_streak` for an error already reduced to its type's name (``""``: none), as
        ``codex_sessions.read_checked`` gives it."""
        if not error:
            setattr(self, attr, False)
            return
        if not getattr(self, attr):
            _log(f"{label} failed: {error}")
        setattr(self, attr, True)

    def _mcp_calls(self, now: float) -> Any:
        """``{session id: {server: calls}}`` of today and yesterday together
        (``AttributionStore.mcp_calls_recent``, Y8 of the wave 7 fix round), from the attribution
        store the cost job already keeps, or ``None`` when cost by project is off, the store is
        not built, or it cannot say for both days whole (never a store built here: building one
        is what creates ``attribution.json``)."""
        store = self._attribution if self._attribution_on else None
        reader = getattr(store, "mcp_calls_recent", None)
        if not callable(reader):
            return None
        try:
            return reader(float(now))
        except Exception:  # noqa: BLE001 - no counts is "unknown", never zero
            return None

    def _read_mcp(self, snap: Any) -> bool:
        """``mcp.build`` from this Capacity reading into the worker's snapshot (SPEC-CAPACITY
        19.1). Whether what the Memory page draws moved (:func:`_mcp_key`). A build that raised
        stores ``None``, never the object of an earlier pass; a missing module stores ``None``."""
        mod = self._wave7("mcp")
        cost = None
        if mod is not None:
            now = time.time()
            try:
                cost = mod.build(snap, tuple(self._snapshot.sessions or ()), self._mcp_calls(now), now=now)
            except Exception as exc:  # noqa: BLE001 - one failed build must not end the pass
                self._streak("_mcp_failing", "mcp build", exc)
                cost = None
            else:
                self._streak("_mcp_failing", "mcp build", None)
        before = getattr(self._snapshot, "mcp", None)
        self._snapshot = replace(self._snapshot, mcp=cost)
        return _mcp_key(before) != _mcp_key(cost)

    def _fold_tuning(self, snap: Any) -> bool:
        """Fold this pass and the queue read beside it into the day counters (``tuning.observe``),
        write them at most once in :data:`TUNING_SAVE_SECONDS`, and store the report
        (SPEC-CAPACITY 19.2). Whether its findings moved. A failure stores ``None``; a failed
        write is its own one log line and keeps the report, which did not depend on it."""
        mod = self._wave7("tuning", machine=True)
        report = None
        if mod is not None:
            try:
                days = mod.observe(snap, getattr(self._snapshot, "queue", None), now=time.time())
                report = mod.report(days)
            except Exception as exc:  # noqa: BLE001
                self._streak("_tuning_failing", "tuning", exc)
                report = None
            else:
                self._streak("_tuning_failing", "tuning", None)
                at = self._capacity_monotonic()
                last = self._tuning_saved_at
                if last is None or not 0.0 <= at - last < TUNING_SAVE_SECONDS:
                    self._tuning_saved_at = at
                    try:
                        mod.save(days)
                    except Exception as exc:  # noqa: BLE001 - its message carries the path
                        self._streak("_tuning_save_failing", "tuning.json write", exc)
                    else:
                        self._streak("_tuning_save_failing", "tuning.json write", None)
        before = getattr(self._snapshot, "tuning", None)
        self._snapshot = replace(self._snapshot, tuning=report)
        return _tuning_key(before) != _tuning_key(report)

    def _codex_home_aliases(self, mod: Any) -> tuple[Any, float | None]:
        """``(codex_accounts.home_aliases(), codex_accounts.default_login_changed_at())``, read
        together and kept together :data:`CODEX_ALIASES_SECONDS` (or until a wake drops them,
        :meth:`_drop_codex_aliases`): the login's time says whether the default home's alias may
        name a session at all (X19), so an alias is never paired with another read's time.
        ``{}`` when the alias helper is missing or raised (a home then has no alias: ``""``, never
        a guess); ``None`` for a time that was not read (the default home's alias then names no
        session)."""
        at = self._capacity_monotonic()
        kept = self._codex_aliases
        if kept is not None and 0.0 <= at - kept[0] < CODEX_ALIASES_SECONDS:
            return kept[1], kept[2]
        helper = getattr(mod, "home_aliases", None) if mod is not None else None
        try:
            aliases = dict(helper()) if callable(helper) else {}
        except Exception:  # noqa: BLE001
            aliases = {}
        when = getattr(mod, "default_login_changed_at", None) if mod is not None else None
        try:
            login_at = when() if callable(when) else None
        except Exception:  # noqa: BLE001
            login_at = None
        if isinstance(login_at, bool) or not isinstance(login_at, (int, float)) or not math.isfinite(login_at):
            login_at = None
        self._codex_aliases = (at, aliases, None if login_at is None else float(login_at))
        return aliases, self._codex_aliases[2]

    def _drop_codex_aliases(self) -> None:
        """Forget the kept aliases and login time, so the next pass reads both again: called when
        the panel is told the Codex accounts or the settings changed (Y5 of the wave 7 fix round),
        so a renamed account shows under its new name at the next pass."""
        self._codex_aliases = None

    def _read_codex_rows(self, snap: Any) -> None:
        """The proven Codex sessions of this reading (SPEC-CAPACITY 19.4), once per pass, for
        :meth:`_build_vendors` (which runs on every publish and must not read open files each
        time). A read that raised leaves no rows: a session that cannot be proven is not a row."""
        mod = self._wave7("codex_sessions", machine=True)
        if mod is None:
            self._codex_rows = ()
            return
        try:
            aliases, login_at = self._codex_home_aliases(self._wave7("codex_accounts", machine=True))
            found, error = mod.read_checked(self._apps_proc_table(), snap, aliases, now=time.time(),
                                            default_login_at=login_at)
            rows = tuple(found)
            error = str(error or "")
        except Exception as exc:  # noqa: BLE001 - read_checked never raises; a stand-in might
            rows, error = (), type(exc).__name__
        if error:
            rows = ()
        self._streak_named("_codex_failing", "codex sessions read", error)
        self._codex_rows = rows

    def _containers_read(self) -> None:
        """One read of the containers inside the VM, asked for by the person (SPEC-CAPACITY 19.3):
        never while Capacity says memory is critical (a read is a process start), at most once in
        :data:`CONTAINERS_READ_SECONDS`, and published as it came. A read that raised publishes
        ``None``. Nothing of a container is logged: names are drawn in the submenu only."""
        mod = self._wave7("containers", machine=True)
        if mod is None:
            return
        from .capacity import STATE_CRITICAL

        capacity = self._snapshot.capacity
        if getattr(capacity, "state", "") == STATE_CRITICAL:
            _log("containers: not read while memory is critical")
            return
        at = self._capacity_monotonic()
        last = self._containers_read_at
        if last is not None and 0.0 <= at - last < CONTAINERS_READ_SECONDS:
            return
        self._containers_read_at = at
        try:
            # One container product's VM only (containers.vm_bytes_for, Y9 of the wave 7 fix
            # round): with two products running there is no figure, so no advice.
            from .containers import vm_bytes_for

            read = mod.read(vm_bytes=vm_bytes_for(capacity), now=time.time())
        except Exception as exc:  # noqa: BLE001 - read() never raises; a stand-in might
            _log(f"containers read failed: {type(exc).__name__}")
            read = None
        self._publish(replace(self._snapshot, containers=read))

    def _app_open(self, bundle_id: str) -> None:
        """Open the container app by its bundle id (SPEC-CAPACITY 19.3: its own settings hold the
        VM's memory limit), through the opener seam Restart uses. Only the bundle id of the
        published offer whose key is the container VM's (the one the Memory page's ``Open``
        carries), and only while the apps listed again right before the open hold it: the command
        opens nothing else, and a refusal is logged by its reason alone. Under
        ``CC_USAGE_WIDGET_NO_REVEAL`` with no seam nothing opens."""
        from . import apps

        # Open is drawn on the container VM's row alone: the one bundle id that may be opened is
        # that published offer's. A Quit-only offer's app, or any other, is refused (Y2 of the
        # wave 7 fix round: an editor's id reached the opener from a Quit-only offer).
        offers = tuple(getattr(self._snapshot, "apps", ()) or ())
        if not any(getattr(o, "key", "") == _CONTAINER_KEY and getattr(o, "bundle_id", "") == bundle_id
                   for o in offers):
            _log("app open: refused (not the container app)")
            return
        try:
            listed = self._app_fresh_listing()()
        except Exception as exc:  # noqa: BLE001
            _log(f"app open failed: {type(exc).__name__}")
            return
        if listed is None or not any(getattr(a, "bundle_id", "") == bundle_id for a in listed):
            _log("app open: refused (not running now)")
            return
        opener = apps._opener_or_none(self._apps_opener)
        if opener is None:
            _log("app open: nothing opened (test switch)")
            return
        try:
            opened = bool(opener(bundle_id))
        except Exception as exc:  # noqa: BLE001 - a broken seam must not escape into the worker
            _log(f"app open failed: {type(exc).__name__}")
            return
        _log("app open: opened" if opened else "app open: not opened")

    def _run_capacity_job(self, *, force: bool = False) -> None:
        """One capacity pass off the AppKit thread, published only when it must be.

        Off (``capacity_enabled`` False): reads nothing - no monitor is built,
        no process table is opened - and clears ``snapshot.capacity``.

        On: hands the monitor the fleet rows already in the snapshot (the
        accounts job wrote them), so the engine never looks for sessions a
        second time. The monitor returns the SAME object while nothing a person
        can see has changed. A new one is published at once only when what is
        urgent changed (``urgent_key``: a reading gained or lost, the state, an
        alarm) or the pass was asked for; a change of figures alone is stored
        for the next publish, whichever job makes it, and published by this
        job only after :data:`CAPACITY_FIGURES_MAX_AGE_SECONDS` undrawn
        (SPEC 4.2, trap 2.8: a publish is a full menu rebuild).

        A raising monitor is logged once per failing streak, by exception type
        and the frame it came from - never its message, which could carry a
        path or an argv - and the previous figures stay where they are.
        """
        self._expire_capacity_stop_note(self._capacity_monotonic())
        if not bool(self._settings().get("capacity_enabled", True)):
            # The queue is read with Capacity's pass, so it goes with it: a stale "1 running"
            # would stand for as long as Capacity stays off.
            self._codex_rows = ()
            if (self._snapshot.capacity is not None or self._snapshot.queue is not None or self._snapshot.apps
                    or self._snapshot.mcp is not None or self._snapshot.tuning is not None
                    or self._snapshot.containers is not None):
                self._publish(replace(self._snapshot, capacity=None, queue=None, apps=(), mcp=None, tuning=None,
                                      containers=None))
            return
        if self._capacity is None and self._capacity_auto_wire:
            self._capacity = self._build_capacity_monitor()
        monitor = self._capacity
        if monitor is None:
            # No pass, so no queue read: a reading left from an earlier pass ages out.
            if self._drop_stale_queue():
                self._publish(self._snapshot)
            return
        try:
            snap = monitor.refresh(tuple(self._snapshot.sessions or ()), force=force)
        except Exception as exc:
            if not self._capacity_failing:
                _log(f"capacity refresh failed: {_short_failure(exc)}")
            self._capacity_failing = True
            if self._drop_stale_queue():
                self._publish(self._snapshot)
            return
        if self._capacity_failing:
            _log("capacity refresh recovered")
        self._capacity_failing = False
        self._capacity_read_at = time.time()
        # The heavy-check queue, once per pass and folded into the worker's snapshot BEFORE any
        # publish below, so a publish Capacity makes anyway carries it at no extra rebuild.
        queue_moved = self._read_queue()
        if snap is None:
            if queue_moved:
                self._publish(self._snapshot)
            return
        # The offers to quit or restart the big apps (SPEC-CAPACITY 16.3), from this reading,
        # folded in before any publish below, as the queue is.
        apps_moved = self._read_apps(snap)
        # SPEC-CAPACITY 19.1, 19.2, 19.4: what the MCP servers hold, the tuning counters and the
        # proven Codex sessions, folded in before any publish below, from the NEWEST sample
        # (``latest``): ``refresh`` hands back the published one while its display key holds, and
        # that key leaves out the developer-tool counts and each session's children (Y10 of the
        # wave 7 fix round). What is published, and when, still follows ``snap``.
        newest = self._capacity_latest(monitor, snap)
        mcp_moved = self._read_mcp(newest)
        tuning_moved = self._fold_tuning(newest)
        self._read_codex_rows(newest)
        current = self._snapshot.capacity
        # What this pass would publish, and whether it must. The snapshot is not stored before
        # an urgent publish: the notifier compares the published snapshot with the one before.
        target = self._snapshot
        must = False
        if snap is not current:
            target = replace(target, capacity=snap)
            if force or current is None or _capacity_key(snap, "urgent_key") != _capacity_key(current, "urgent_key"):
                must = True
            else:
                # Figures only: no rebuild of their own. The worker's snapshot
                # is what every job's next publish is built from.
                self._snapshot = target
        if not must and (
            _capacity_key(target.capacity, "display_key") != _capacity_key(self._capacity_drawn, "display_key")
            and time.monotonic() - self._capacity_drawn_at >= CAPACITY_FIGURES_MAX_AGE_SECONDS
        ):
            must = True
        # Nothing of Capacity's own to draw, but the heavy checks or the offers changed, or a
        # tool came into use or left it (SPEC-CAPACITY 17.2: a vendor line appears or goes).
        must = must or queue_moved or apps_moved or mcp_moved or tuning_moved or self._vendors_moved(target)
        built = None
        if must:
            # One room per pass (review w4, CONSIDER 8): built once here, handed to the publish,
            # and the same room written to room.json, never a second build moments later.
            at = float(self._control_clock_fn())
            built = (at, self._try_build_control(target, at))
            self._publish(target, built=built)
        self._write_room(built=built)
        # After the publish, never before: the notifier ran inside it, so
        # `capacity:self` is already on its way when the restart is asked for.
        # On every pass, not only a published one: a held trip (the loop guard)
        # comes due by the clock, with nothing new to draw.
        self._check_self_cap(snap)

    @staticmethod
    def _capacity_latest(monitor: Any, snap: Any) -> Any:
        """The monitor's newest answered sample (``CapacityMonitor.latest``), or *snap* when it
        has none or no such method (a stand-in) or it raised: never older than *snap*."""
        latest = getattr(monitor, "latest", None)
        if not callable(latest):
            return snap
        try:
            newest = latest()
        except Exception:  # noqa: BLE001 - the published sample is still a reading
            return snap
        return snap if newest is None else newest

    def _write_room(self, *, built: Any = None) -> None:
        """Write the answer for agents (SPEC-CAPACITY 16.1) on every pass that read the
        machine, published or not: a pass that changed only figures publishes nothing, yet the
        file must stay young, or every agent would read a quiet minute as unknown. *built* is
        ``(now, room)`` when the pass already built the room it published (``room`` ``None``
        for a build that raised): that room is written, never a second build. Without it a
        room is built now from the worker's snapshot, once. A failed write is one log line per
        failing streak, by exception type only (its message carries the path), and the pass
        goes on."""
        path = self._room_path
        if path is None:
            if not self._capacity_auto_wire:
                return
            from . import room as room_mod

            path = self._room_path = room_mod.room_path()
        if built is not None:
            room = built[1]
        else:
            room = self._try_build_control(self._snapshot, float(self._control_clock_fn()))
        if room is None:
            return
        try:
            from . import room as room_mod

            room_mod.write_room(room, self._snapshot.capacity, getattr(self._snapshot, "queue", None), path=path)
        except Exception as exc:  # noqa: BLE001 - the answer file must never end the pass
            if not self._room_failing:
                _log(f"room.json write failed: {type(exc).__name__}")
            self._room_failing = True
            return
        if self._room_failing:
            _log("room.json write recovered")
        self._room_failing = False

    # -- Worktrees (SPEC-CAPACITY 14.5, 14.6) --------------------------------

    def _worktrees_on(self) -> bool:
        return bool(self._settings().get("worktrees_enabled", True))

    def _stop_worktree_job(self) -> None:
        """Ask the job to end, without waiting on this thread: a slice may be in hand, and a
        switch or a Stop must not queue behind it. Whatever it still sends carries an old
        generation and is dropped by :meth:`_worktree_news`."""
        job, self._worktree_job = self._worktree_job, None
        if job is not None:
            job.stop(0.0)

    def _worktrees_tick(self) -> None:
        """Every loop pass: let an old "Could not move" line go, keep the job in step with the
        settings, and hand it the live sessions' folders. No I/O on this thread."""
        self._expire_worktree_note(self._worktree_monotonic())
        self._worktrees_sync()

    def _worktrees_sync(self) -> None:
        """Start, keep or stop the job. Off: no job and no snapshot (published once, when one
        was showing). On: one job, built with the current ``worktree_root``; a new root is a
        new job (the engine takes its root at birth)."""
        if not self._worktrees_on():
            self._stop_worktree_job()
            if self._snapshot.worktrees is not None:
                self._publish(replace(self._snapshot, worktrees=None))
            return
        if self._worktree_engine_factory is None and not self._worktrees_auto_wire:
            return
        root = str(self._settings().get("worktree_root", "") or "")
        job = self._worktree_job
        if job is not None and (root != self._worktree_root_running or not job.alive):
            self._stop_worktree_job()
            job = None
        # Each session's folder WITH its start (SPEC 17.6): whether it predates a worktree.
        sessions = tuple((getattr(row, "cwd", None), getattr(row, "started_at", None))
                         for row in (self._snapshot.sessions or ()))
        if job is None:
            job = self._start_worktree_job(root, sessions)
        else:
            job.set_sessions(sessions)

    def _start_worktree_job(self, root: str, sessions: Sequence[Any] = ()) -> Any:
        """A new job, given the sessions' folders BEFORE its thread starts: its first step
        discovers at once, and a discovery without them would wait ten minutes for the next."""
        from .worktrees_job import WorktreeJob

        factory = self._worktree_engine_factory
        process_dirs = self._worktree_process_dirs
        if factory is None or process_dirs is None:
            real_factory, real_dirs = self._real_worktree_parts()
            factory = factory or real_factory
            process_dirs = process_dirs or real_dirs
        from .worktrees_job import SIZES_FILE

        self._worktree_generation += 1
        make = factory
        home = self._state_home()
        job = WorktreeJob(
            carry=self._worktree_carry,
            engine_factory=lambda: make(root),
            hand_off=lambda news: self.submit(_CMD_WORKTREE_NEWS, news),
            process_dirs=process_dirs,
            log=lambda message: _log(message),
            generation=self._worktree_generation,
            reveal=lambda folder: self._ask_desktop(_DESKTOP_REVEAL, folder),
            trasher=self._worktree_trasher,
            mover=self._worktree_mover,
            clock=self._worktree_monotonic,
            hold=self._worktree_hold,
            sizes_path=os.path.join(str(home), SIZES_FILE) if home else None,
        )
        job.set_sessions(sessions)
        self._worktree_job = job
        self._worktree_root_running = root
        job.start()
        return job

    def _worktree_hold(self) -> bool:
        """For the worktrees job's thread: whether the newest Capacity snapshot says the Mac's
        answer for memory is "no" (its state is ``critical`` or ``swapping``), so no worktree size
        is walked (SPEC 15.5). One attribute read of the snapshot this worker last stored or
        published (an immutable value, replaced whole): it never takes a lock and never waits.
        No snapshot (Capacity off, or not read yet) holds nothing."""
        capacity = getattr(self._snapshot, "capacity", None)
        return str(getattr(capacity, "state", "") or "") in ("critical", "swapping")

    @staticmethod
    def _real_worktree_parts() -> tuple[Callable[[str], Any], Callable[[], list[str] | None]]:
        """The real engine and the live process table, both made on the job's thread when it
        first calls them. One table serves discovery and the engine's rule 8."""
        held: dict[str, Any] = {}

        def table() -> Any:
            if "table" not in held:
                from . import procs

                held["table"] = procs.default_table()
            return held["table"]

        def factory(root: str) -> Any:
            from .worktrees import WorktreeEngine

            return WorktreeEngine(table=table(), root=root)

        def process_dirs() -> list[str] | None:
            live = table()
            if live is None:
                return None
            out: list[str] = []
            for pid in live.pids():
                try:
                    folder = live.cwd(pid)
                except Exception:  # noqa: BLE001 - one unreadable process is not a failed discovery
                    continue
                if folder:
                    out.append(folder)
            return out

        return factory, process_dirs

    def _worktree_command(self, name: str, payload: Any) -> None:
        """Hand a confirmed trash, a put back or a reveal to the job; never wait for it.
        Malformed: one short log line and nothing else. Off: nothing is read or moved."""
        tokens = _worktree_tokens(name, payload)
        if tokens is None:
            _log(f"worktrees: ignored a malformed {name} command")
            return
        if not self._worktrees_on():
            _log(f"worktrees: {name} ignored: worktrees are off")
            return
        if name == _CMD_WORKTREE_TRASH_STOP:
            # A stop starts nothing: with no job there is no batch to end.
            if self._worktree_job is not None:
                self._worktree_job.request("trash_stop", None)
            return
        job = self._worktree_job
        if job is None or not job.alive:
            self._worktrees_sync()
            job = self._worktree_job
        if job is None:
            _log(f"worktrees: {name} ignored: nothing is being read")
            return
        if name == _CMD_WORKTREE_TRASH:
            job.request("trash", _worktree_trash_ask(payload))
        elif name == _CMD_WORKTREE_PUT_BACK:
            job.request("put_back", tokens[0])
        else:
            job.request("reveal", tokens[0])

    def _worktree_news(self, news: Any) -> None:
        """Take what the job handed over and publish it from THIS thread, the only publisher.

        A snapshot to publish goes out at once; a quiet one is stored for the next publish of
        any job. ``told`` (after a trash or a put back) replaces the "Could not move" lines,
        which then stand for ``worktrees_job.NOTE_SECONDS``. News from a job that has been
        replaced, or that arrives after the switch went off, is dropped."""
        from .worktrees_job import NOTE_MARKER, NOTE_SECONDS, WorktreeNews

        if not isinstance(news, WorktreeNews):
            _log("worktrees: ignored malformed news")
            return
        if news.carry is not None:
            if news.generation == self._worktree_generation:
                # Kept even when the switch went off meanwhile: the folders are in the Trash
                # either way.
                self._worktree_carry = tuple(news.carry)
            else:
                # From a job that was replaced while it was still moving a folder. That folder
                # is in the Trash all the same: its record joins the kept ones and goes to the
                # job that runs now, so Put back is still offered for it.
                extra = tuple(rec for rec in news.carry if rec not in self._worktree_carry)
                if extra:
                    self._worktree_carry = self._worktree_carry + extra
                    live = self._worktree_job
                    if live is not None:
                        live.request("adopt", extra)
        job = self._worktree_job
        if job is None or news.generation != job.generation or not self._worktrees_on():
            return
        now = self._worktree_monotonic()
        self._expire_worktree_note(now)
        snapshot = self._snapshot
        publish = False
        if news.snapshot is not None:
            snapshot = replace(snapshot, worktrees=news.snapshot)
            publish = bool(news.publish)
        if news.told is not None:
            lines = tuple(str(line) for line in news.told)
            errors = snapshot.wiring_errors
            kept = tuple(text for text in errors if not text.startswith(NOTE_MARKER))
            if lines:
                self._worktree_note_until = now + NOTE_SECONDS
            if kept + lines != errors:
                snapshot = replace(snapshot, wiring_errors=kept + lines)
                publish = True
        if publish:
            self._publish(snapshot)
        else:
            self._snapshot = snapshot

    def _expire_worktree_note(self, now: float) -> None:
        """Take the "Could not move" lines out once they have stood their time. Stored, not
        published: the next publish of any job carries it (as the Stop's note does)."""
        from .worktrees_job import NOTE_MARKER

        errors = self._snapshot.wiring_errors
        if now < self._worktree_note_until or not any(text.startswith(NOTE_MARKER) for text in errors):
            return
        kept = tuple(text for text in errors if not text.startswith(NOTE_MARKER))
        self._snapshot = replace(self._snapshot, wiring_errors=kept)

    def attach_self_restart(
        self,
        callback: Callable[[], None] | None,
        *,
        refusal: str | None = None,
        after_restart: bool = False,
        uptime: Callable[[], float] | None = None,
    ) -> None:
        """Wire the self check's restart (SPEC 4.9). Idempotent.

        *callback* asks the app to quit with :data:`SELF_RESTART_EXIT_STATUS`.
        *refusal*, when set, is why this process must never do that (launchd is
        not there to bring it back): a trip then raises one standing problem
        line instead. *after_restart* says the previous process already left
        that way, which holds a trip until
        :data:`SELF_RESTART_MIN_UPTIME_SECONDS` of *uptime* (a seam; the
        default counts from this worker's birth)."""
        self._self_restart_cb = callback
        self._self_restart_refusal = refusal
        self._self_restart_after_restart = bool(after_restart)
        if uptime is not None:
            self._self_restart_uptime = uptime

    def _check_self_cap(self, snap: Any) -> None:
        """Act on ``self_over_cap``: at most one restart request per process.

        The engine decides the trip (three passes over ``capacity_self_cap_mb``);
        this only routes it, three ways:

        * allowed - it asks the app to quit with status 75 after the normal
          flush, and launchd starts the panel again;
        * held - the previous process already restarted for this and this one
          has been up for less than :data:`SELF_RESTART_MIN_UPTIME_SECONDS`:
          one standing problem line (the ``wiring_errors`` pattern) says so, and
          the restart happens when that uptime is reached;
        * never - nothing would bring the panel back (not under launchd, no
          route wired): the same one line, and it stays up.
        """
        if self._self_restart_requested or not bool(getattr(snap, "ok", False)):
            return  # a restart is on its way, or this pass read nothing to judge by
        if not bool(getattr(snap, "self_over_cap", False)):
            # Under the cap again (it shrank, or the cap was raised): the line says nothing true now.
            errors = self._snapshot.wiring_errors
            kept = tuple(text for text in errors if CAPACITY_SELF_CAP_MARKER not in text)
            if len(kept) != len(errors):
                _log("capacity: this panel is back under its memory cap")
                self._publish(replace(self._snapshot, wiring_errors=kept))
            return
        from .capacity import fmt_size  # the one size format the menu and the CLI print

        size = fmt_size(int(getattr(snap, "self_footprint", 0) or 0))
        try:
            cap_mb = int(self._settings().get("capacity_self_cap_mb", 1024))
        except (TypeError, ValueError):
            cap_mb = int(SETTINGS_DEFAULTS["capacity_self_cap_mb"])
        refusal = self._self_restart_refusal
        callback = self._self_restart_cb
        hours = int(SELF_RESTART_MIN_UPTIME_SECONDS // 3600)
        held = False
        if refusal is None and callback is not None and self._self_restart_after_restart:
            try:
                held = float(self._self_restart_uptime()) < SELF_RESTART_MIN_UPTIME_SECONDS
            except Exception:
                held = False
        if refusal is None and callback is not None and not held:
            self._self_restart_requested = True
            _log(
                f"capacity: this panel holds {size}, {CAPACITY_SELF_CAP_MARKER} of {cap_mb} MB; "
                f"flushing and restarting (exit status {SELF_RESTART_EXIT_STATUS})"
            )
            try:
                callback()
            except Exception as exc:
                _log(f"capacity: restart request failed: {_short_failure(exc)}")
            return
        if held:
            line = (
                f"Capacity: this panel is {CAPACITY_SELF_CAP_MARKER} ({size} held, cap {cap_mb} MB) "
                f"again within {hours} hours of restarting itself for it: it will restart once it has "
                f"been up {hours} hours, or quit and reopen it now"
            )
        else:
            why = refusal or "no restart route is wired"
            line = (
                f"Capacity: this panel is {CAPACITY_SELF_CAP_MARKER} ({size} held, cap {cap_mb} MB) "
                f"and will not restart itself ({why}): quit and reopen it"
            )
        errors = self._snapshot.wiring_errors
        if any(CAPACITY_SELF_CAP_MARKER in text for text in errors):
            return
        _log(f"! {line}")
        self._publish(replace(self._snapshot, wiring_errors=errors + (line,)))

    def _mock_update_override_active(self) -> bool:
        """True when ``BELKINS_MOCK_UPDATE_VERSION`` is explicitly set for mock preview."""
        if str(os.environ.get("BELKINS_MOCK_UPDATE_VERSION", "") or "").strip():
            return True
        monitor = self._updater
        if monitor is not None:
            env_getter = getattr(monitor, "_env_map", None)
            if callable(env_getter):
                try:
                    env_map = env_getter()
                    if hasattr(env_map, "get") and str(env_map.get("BELKINS_MOCK_UPDATE_VERSION", "") or "").strip():
                        return True
                except Exception:
                    pass
        return False

    def _update_check_interval(self, info: Any = None) -> float:
        """Return pacing interval: 6h on healthy check, 30m failure backoff on offline/error."""
        monitor = self._updater
        ok_ttl = UPDATE_CHECK_TTL_SECONDS
        fail_ttl = UPDATE_CHECK_FAILURE_TTL_SECONDS
        if monitor is not None:
            raw_ok = getattr(monitor, "_ttl_seconds", None)
            raw_fail = getattr(monitor, "_failure_ttl_seconds", None)
            if isinstance(raw_ok, (int, float)) and not isinstance(raw_ok, bool) and float(raw_ok) > 0:
                ok_ttl = float(raw_ok)
            if isinstance(raw_fail, (int, float)) and not isinstance(raw_fail, bool) and float(raw_fail) > 0:
                fail_ttl = float(raw_fail)
        if info is None:
            return fail_ttl
        src = str(getattr(info, "source", "") or "").lower()
        ok = src in {"github", "engine", "mock"} or (
            src == "cache" and getattr(info, "latest_version", None) is not None
        )
        return ok_ttl if ok else fail_ttl

    def _build_update_monitor(self) -> Any | None:
        try:
            from .updater import UpdateMonitor
        except Exception as exc:
            _log(f"update monitor unavailable: {_describe(exc, 'updater')}")
            return None
        try:
            return UpdateMonitor(settings=self._settings, log=_log)
        except Exception as exc:
            _log(f"update monitor init failed: {_describe(exc, 'updater')}")
            return None

    def _update_check_due_at(self, now: float) -> float:
        del now
        if not bool(self._settings().get("update_check_enabled", True)) and not self._mock_update_override_active():
            return float("inf")
        if self._updater is None and not self._updater_auto_wire:
            return float("inf")
        return self._next_update_check

    def _run_update_check_job(self, *, force: bool = False) -> None:
        """Poll :class:`UpdateMonitor` off the AppKit thread.

        Skips ALL I/O when ``update_check_enabled`` is ``False`` unless
        ``BELKINS_MOCK_UPDATE_VERSION`` is explicitly set for mock preview.
        """
        mock_override = self._mock_update_override_active()
        if not bool(self._settings().get("update_check_enabled", True)) and not mock_override:
            self._next_update_check = float("inf")
            if self._snapshot.update_info is not None:
                self._publish(replace(self._snapshot, update_info=None))
            return
        if self._updater is None and self._updater_auto_wire:
            self._updater = self._build_update_monitor()
        monitor = self._updater
        if monitor is None:
            return
        try:
            info = monitor.refresh(force=force)
        except Exception as exc:
            self._next_update_check = time.monotonic() + self._update_check_interval(None)
            _log(f"update check failed: {_describe(exc, 'updater')}")
            return
        self._next_update_check = time.monotonic() + self._update_check_interval(info)
        published = None if str(getattr(info, "source", "") or "").lower() == "disabled" else info
        if published != self._snapshot.update_info:
            self._publish(replace(self._snapshot, update_info=published))

    def _resolve_settings_store(self) -> Any | None:
        """Return the active :class:`~cc_usage_widget.state.SettingsStore` when wired."""
        explicit = getattr(self, "_settings_store", None)
        if explicit is not None:
            return explicit
        persist = getattr(self, "_persist_settings", None)
        if persist is None:
            return None
        owner = getattr(persist, "__self__", None)
        if owner is not None and callable(getattr(owner, "reload_if_changed", None)):
            return owner
        attached = getattr(persist, "settings_store", None)
        if attached is not None and callable(getattr(attached, "reload_if_changed", None)):
            return attached
        if (
            getattr(persist, "__module__", "") == "cc_usage_widget.state"
            and getattr(persist, "__name__", "") == "save_settings"
        ):
            try:
                from . import state as _state_mod

                return _state_mod.settings_store()
            except Exception:
                return None
        return None

    def _reload_disk_settings(self) -> dict[str, Any] | None:
        """Re-read ``settings.json`` via ``SettingsStore.reload_if_changed()`` when available."""
        store = self._resolve_settings_store()
        if store is None:
            return None
        reload_fn = getattr(store, "reload_if_changed", None)
        if not callable(reload_fn):
            return None
        try:
            fresh = reload_fn()
            if isinstance(fresh, Mapping):
                return normalize_settings(fresh)
        except Exception as exc:
            _log(f"could not reload settings from disk: {_describe(exc)}")
        return None

    def _read_autoswitch_strategy(self) -> str:
        valid = ("best", "weekly-first", "consume-first", "priority-consume-first")
        source = self._accounts
        if source is None:
            return self._cached_strategy if self._cached_strategy in valid else "best"
        cached_getter = getattr(source, "cached_autoswitch_strategy", None)
        if callable(cached_getter):
            try:
                val = str(cached_getter() or "").strip().lower()
                if val in valid:
                    self._cached_strategy = val
                    return val
            except Exception:
                pass
        getter = getattr(source, "autoswitch_strategy", None)
        if callable(getter):
            try:
                val = str(getter() or "").strip().lower()
                if val in valid:
                    self._cached_strategy = val
                    return val
            except Exception:
                pass
        return self._cached_strategy if self._cached_strategy in valid else "best"

    def _handle_external_wake(self, raw_scopes: Any) -> None:
        """Respond immediately to an external CLI/TUI wake signal (``SIGUSR1``)."""
        if isinstance(raw_scopes, str):
            items: Iterable[Any] = (raw_scopes,)
        elif isinstance(raw_scopes, Iterable):
            items = raw_scopes
        else:
            items = ("all",)
        scopes = {str(s).strip().lower() for s in items if isinstance(s, str) and str(s).strip()}
        if not scopes:
            scopes = {"all"}
        want_all = "all" in scopes
        need_publish = False
        if scopes & _CODEX_ALIAS_WAKES:
            self._drop_codex_aliases()

        if want_all or "settings" in scopes:
            fresh = self._reload_disk_settings()
            if fresh is None:
                store = self._resolve_settings_store()
                if store is not None and getattr(store, "loaded", False) and callable(getattr(store, "as_dict", None)):
                    try:
                        cand = normalize_settings(store.as_dict())
                        if cand != self._snapshot.settings:
                            fresh = cand
                    except Exception:
                        fresh = None
            if fresh is not None:
                snap = replace(self._snapshot, settings=fresh)
                if not fresh.get("cost_tracking_enabled", True):
                    snap = replace(snap, cost=None, cost_error=None)
                if not fresh.get("codex_tracking_enabled", True):
                    snap = replace(snap, quota_rows=())
                if not fresh.get("antigravity_enabled", True):
                    snap = replace(snap, antigravity=None)
                    self._next_antigravity = float("inf")
                elif self._next_antigravity == float("inf"):
                    self._next_antigravity = 0.0
                if not fresh.get("capacity_enabled", True):
                    snap = replace(snap, capacity=None, queue=None)
                    self._next_capacity = float("inf")
                elif self._next_capacity == float("inf"):
                    self._next_capacity = 0.0
                if not fresh.get("update_check_enabled", True) and not self._mock_update_override_active():
                    snap = replace(snap, update_info=None)
                    self._next_update_check = float("inf")
                elif self._next_update_check == float("inf"):
                    self._next_update_check = 0.0
                snap = replace(
                    snap,
                    codex_autoswitch_enabled=bool(fresh.get("codex_autoswitch_enabled", False)),
                )
                self._snapshot = snap
                self._apply_source_pause()
                need_publish = True
            # ``bswap shim on|off`` wakes this scope, and the Shim switch is drawn from the
            # ownership probe, otherwise read again only every OWNERSHIP_ENV_REFRESH_SECONDS:
            # drop that cache so the switch is right on this publish (review O4).
            self._ownership_env_at = None
            env = self._ownership_env_fields()
            moved = {
                key: env[key] for key in _OWNERSHIP_ENV_FIELDS
                if key in env and getattr(self._snapshot, key, None) != env[key]
            }
            if moved:
                self._snapshot = replace(self._snapshot, **moved)
                need_publish = True

        ran_accounts = False
        if want_all or "codex" in scopes:
            self._force_sources_due()

        if want_all or "accounts" in scopes or "refresh" in scopes:
            force_accounts = want_all or ("refresh" in scopes)
            if not force_accounts and self._accounts is not None:
                invalidate = getattr(self._accounts, "invalidate_min_interval", None)
                if callable(invalidate):
                    invalidate()
            self._run_accounts_job(force=force_accounts)
            ran_accounts = True
            need_publish = False  # _run_accounts_job already published

        if (want_all or "codex" in scopes) and not ran_accounts:
            quota = self._maybe_autoswitch_codex(self._collect_quota_rows())
            self._maybe_record_quota_samples(self._snapshot.accounts, quota)
            self._snapshot = replace(
                self._snapshot,
                quota_rows=quota,
                codex_autoswitch_enabled=bool(self._settings().get("codex_autoswitch_enabled", False)),
            )
            need_publish = True

        if want_all or "antigravity" in scopes:
            if self._settings().get("antigravity_enabled", True) and (
                self._antigravity is not None or self._antigravity_auto_wire
            ):
                self._next_antigravity = time.monotonic() + self._antigravity_interval()
                self._run_antigravity_job(force=True)

        # After the accounts job above, for the same reason as in `_loop_once`:
        # a `bswap` action that just changed the fleet is weighed with it.
        if want_all or "capacity" in scopes:
            if self._settings().get("capacity_enabled", True) and (
                self._capacity is not None or self._capacity_auto_wire
            ):
                self._next_capacity = time.monotonic() + self._capacity_interval()
                self._run_capacity_job(force=True)
            elif self._snapshot.capacity is not None and not self._settings().get("capacity_enabled", True):
                self._run_capacity_job(force=True)  # off: clears the field, reads nothing

        if want_all or "game" in scopes:
            try:
                from . import belkins_game as _game_mod

                _game_mod.load_game_save()
            except Exception as exc:
                _log(f"game state wake reload failed: {_describe(exc)}")
            need_publish = True

        if "update" in scopes or want_all:
            if self._updater is not None or self._updater_auto_wire:
                self._run_update_check_job(force=("update" in scopes))

        if need_publish:
            self._publish(replace(self._snapshot))

    # -- commands ----------------------------------------------------------

    def _handle_command(self, command: tuple[str, Any]) -> tuple[bool, bool]:
        """Run one command. Returns ``(force_ui, force_cost)``."""
        name, payload = command
        try:
            if name == _CMD_EXTERNAL_WAKE:
                self._handle_external_wake(payload)
                return False, False
            if name == _CMD_REFRESH:
                # "Refresh now" answers for every seam at once, so a source
                # that polls on its own clock is told to stop waiting rather
                # than being left to its 300 s period (SPEC-CODEX 6). It still
                # decides when and whether to make the request.
                self._force_sources_due()
                self._run_accounts_job(force=True)
                self._next_antigravity = time.monotonic() + self._antigravity_interval()
                self._run_antigravity_job(force=True)
                self._next_capacity = time.monotonic() + self._capacity_interval()
                self._run_capacity_job(force=True)
                self._run_update_check_job(force=False)
                return False, True
            if name == _CMD_REFRESH_ANTIGRAVITY:
                self._next_antigravity = time.monotonic() + self._antigravity_interval()
                self._run_antigravity_job(force=True)
                return False, False
            if name in (_CMD_CAPACITY_STOP, _CMD_CAPACITY_FORCE_STOP):
                identities = _capacity_stop_identities(name, payload)
                if identities is None:
                    _log(f"capacity: ignored a malformed {name} command")
                else:
                    self._capacity_stop(identities, force=name == _CMD_CAPACITY_FORCE_STOP)
                return False, False
            if name == _CMD_SESSION_END:
                ident = _session_end_identity(payload)
                if ident is None:
                    _log(f"session end: ignored a malformed {name} command")
                else:
                    self._session_end(*ident)
                return False, False
            if name == _CMD_SESSION_OPEN_FOLDER:
                ident = _session_open_identity(payload)
                if ident is None:
                    _log(f"session folder: ignored a malformed {name} command")
                else:
                    self._session_open_folder(*ident)
                return False, False
            if name in (_CMD_APP_QUIT, _CMD_APP_RESTART):
                app_ident = _app_identity(payload)
                if app_ident is None:
                    _log(f"apps: ignored a malformed {name} command")
                elif name == _CMD_APP_QUIT:
                    self._app_quit(app_ident)
                else:
                    self._app_restart(app_ident)
                return False, False
            if name == _CMD_APP_NEWS:
                self._app_news(payload)
                return False, False
            if name == _CMD_CONTAINERS_READ:
                if not _containers_payload_ok(payload):
                    _log(f"containers: ignored a malformed {name} command")
                else:
                    self._containers_read()
                return False, False
            if name == _CMD_APP_OPEN:
                bundle = _app_open_bundle(payload)
                if bundle is None:
                    _log(f"apps: ignored a malformed {name} command")
                else:
                    self._app_open(bundle)
                return False, False
            if name == _CMD_WORKTREE_NEWS:
                self._worktree_news(payload)
                return False, False
            if name in _WORKTREE_COMMANDS:
                self._worktree_command(name, payload)
                return False, False
            if name == _CMD_CHECK_UPDATE:
                self._run_update_check_job(force=True)
                return False, False
            if name == _CMD_SET_AUTOSWITCH:
                self._set_autoswitch(bool(payload))
                return True, False
            if name == _CMD_SET_SETTING:
                key, value = payload
                cost_touching = key in (
                    "cost_tracking_enabled",
                    "lookback_days",
                    "codex_tracking_enabled",
                )
                self._set_setting(key, value)
                self._drop_codex_aliases()
                return True, cost_touching
            if name == _CMD_SWITCH_TO:
                self._switch_to(str(payload))
                return True, False
            if name == _CMD_SWITCH_BEST:
                self._switch_best()
                return True, False
            if name == _CMD_ADD_LOGIN:
                self._add_live_login()
                return True, False
            if name == _CMD_REBUILD_INDEX:
                self._rebuild_index(str(payload) if payload else None)
                return False, True
            if name == _CMD_RESTORE_BACKUP:  # roadmap item 17
                self._restore_backup(str(payload) if payload else None)
                return True, False
            if name == _CMD_WIRE_SOURCES:
                self._wire_sources()
                return True, True
            if name == _CMD_MAP_DIR:  # W3
                cwd, slot = payload
                # Both refresh themselves; a forced UI tick here would run the
                # accounts job (and a menu rebuild) a second time.
                self._map_directory(str(cwd), int(slot))
                return False, False
            if name == _CMD_UNMAP_DIR:  # W3
                self._unmap_directory(str(payload))
                return False, False
            if name == _CMD_SET_CODEX_ACCOUNT:  # SPEC-CODEX 6
                account_id, flag = payload
                self._set_codex_account_enabled(str(account_id), bool(flag))
                return True, False
            if name == _CMD_EXPORT_HISTORY:  # roadmap item 8
                self._export_history(str(payload))
                return True, False
            if name == _CMD_OPEN_DASHBOARD:  # roadmap item 9
                self._open_dashboard()
                return True, False
            if name == _CMD_CODEX_LOGIN:  # CX-5
                self._start_codex_login(str(payload) if payload else None)
                return False, False
            if name == _CMD_SWITCH_CODEX:
                try:
                    self._switch_codex(str(payload) if payload else "")
                finally:
                    # The switch rewrites the default home's login: its alias and its time are
                    # read again at the next pass, not five minutes later.
                    self._drop_codex_aliases()
                return True, False
            if name == _CMD_SET_AUTOSWITCH_THRESHOLD:
                self._set_autoswitch_threshold(float(payload))
                return True, False
            if name == _CMD_SET_AUTOSWITCH_STRATEGY:
                self._set_autoswitch_strategy(str(payload))
                return True, False
        except Exception as exc:
            self._publish(replace(self._snapshot, accounts_error=_describe(exc)))
        else:
            _log(f"ignoring unknown command {name!r}")
        return False, False

    def _set_autoswitch_strategy(self, strategy: str) -> None:
        valid = ("best", "weekly-first", "consume-first", "priority-consume-first")
        norm = str(strategy or "").strip().lower()
        if norm not in valid:
            return
        error: str | None = None
        setter = getattr(self._accounts, "set_autoswitch_strategy", None) if self._accounts is not None else None
        if not callable(setter):
            try:
                from . import accounts as _accounts_mod

                mod_setter = getattr(_accounts_mod, "set_autoswitch_strategy", None)
                if callable(mod_setter):
                    setter = mod_setter
            except Exception:
                setter = None
        if callable(setter):
            try:
                res = setter(norm)
                if isinstance(res, tuple) and len(res) >= 2:
                    ok, err_msg = bool(res[0]), str(res[1] or "")
                else:
                    ok, err_msg = bool(res), ""
                if ok:
                    self._cached_strategy = norm
                else:
                    error = err_msg or getattr(self._accounts, "last_error", None) or None
            except Exception as exc:
                error = _describe(exc)
        else:
            self._cached_strategy = norm
        effective = self._read_autoswitch_strategy()
        self._publish(
            replace(
                self._snapshot,
                autoswitch_strategy=effective if error else norm,
                accounts_error=error,
            )
        )

    def _set_autoswitch_threshold(self, pct: float) -> None:
        error: str | None = None
        setter = getattr(self._accounts, "set_autoswitch_threshold", None)
        if self._accounts is None:
            error = "no account source wired"
        elif callable(setter):
            try:
                if not setter(pct):
                    error = getattr(self._accounts, "last_error", None) or "could not set threshold"
            except Exception as exc:
                error = _describe(exc)
        truth = _autoswitch_threshold_of(self._accounts) if self._accounts is not None else None
        self._publish(
            replace(
                self._snapshot,
                autoswitch_threshold=float(truth if truth is not None else pct),
                accounts_error=error,
            )
        )

    def _set_autoswitch(self, enabled: bool) -> None:
        """Write through to claude-swap, then publish *its* answer.

        ``claude_swap``'s ``autoswitch.*`` settings are the single source of
        truth (SPEC 3.1); our ``settings.json`` key is a mirror so the choice
        survives a restart even if claude-swap reports nothing.
        """
        error: str | None = None
        if self._accounts is None:
            error = "no account source wired"
        else:
            try:
                self._accounts.set_autoswitch_enabled(enabled)
            except Exception as exc:
                error = _describe(exc)
        settings = self._merge_settings("autoswitch_enabled", enabled)
        truth = self._read_autoswitch(default=bool(settings["autoswitch_enabled"]))
        self._publish(
            replace(
                self._snapshot,
                settings=settings,
                autoswitch_enabled=truth,
                accounts_error=error,
            )
        )

    def _set_setting(self, key: str, value: Any) -> None:
        settings = self._merge_settings(key, value)
        snapshot = replace(
            self._snapshot,
            settings=settings,
            codex_autoswitch_enabled=bool(settings.get("codex_autoswitch_enabled", False)),
        )
        if key == "codex_autoswitch_enabled" and bool(settings.get("codex_autoswitch_enabled", False)):
            self._last_codex_autoswitch_at = 0.0
            if self._codex_autoswitch_state is not None:
                self._codex_autoswitch_state.last_switch_at = None
        if key == "codex_tracking_enabled":
            # Publish the snapshot the settings imply AND stop the requests.
            # Hiding the rows while a poller kept fetching would leave the
            # switch honest about the menu and silently wrong about the network
            # (SPEC-CODEX 6). `_apply_source_pause` reads the merged settings,
            # which are already in `self._snapshot` by way of `_merge_settings`.
            self._snapshot = snapshot
            self._apply_source_pause()
        if not settings.get("cost_tracking_enabled", True):
            snapshot = replace(snapshot, cost=None, cost_error=None)
        if not settings.get("codex_tracking_enabled", True):
            # Drop the pseudo-accounts now rather than leaving a frozen quota
            # bar on screen: they are only ever as fresh as the last scan of
            # the corpus we just stopped scanning.
            snapshot = replace(snapshot, quota_rows=())
        if not settings.get("antigravity_enabled", True):
            snapshot = replace(snapshot, antigravity=None)
            self._next_antigravity = float("inf")
        elif key in ("antigravity_enabled", "antigravity_plan"):
            self._next_antigravity = 0.0
        elif key == "antigravity_poll_interval_seconds":
            self._next_antigravity = min(
                self._next_antigravity,
                time.monotonic() + self._antigravity_interval(),
            )
        if not settings.get("capacity_enabled", True):
            # Off reads nothing from here on and draws nothing now.
            snapshot = replace(snapshot, capacity=None, queue=None)
            self._next_capacity = float("inf")
        elif key == "capacity_enabled":
            self._next_capacity = 0.0
        elif key == "capacity_interval_seconds":
            # A shorter pace takes effect now; a longer one at the next pass,
            # which re-arms with it.
            self._next_capacity = min(
                self._next_capacity,
                time.monotonic() + self._capacity_interval(settings),
            )
        if not settings.get("update_check_enabled", True) and not self._mock_update_override_active():
            snapshot = replace(snapshot, update_info=None)
            self._next_update_check = float("inf")
        elif key == "update_check_enabled":
            self._next_update_check = 0.0
        if not settings.get("worktrees_enabled", True):
            # Off reads no repository from here on and draws nothing now.
            self._stop_worktree_job()
            snapshot = replace(snapshot, worktrees=None)
        self._publish(snapshot)
        if key in ("worktrees_enabled", "worktree_root"):
            self._worktrees_sync()
        if key in ("antigravity_enabled", "antigravity_plan") and settings.get("antigravity_enabled", True):
            if self._antigravity is not None or self._antigravity_auto_wire:
                self._next_antigravity = time.monotonic() + self._antigravity_interval()
                self._run_antigravity_job(force=True)
        if key == "capacity_enabled" and settings.get("capacity_enabled", True):
            if self._capacity is not None or self._capacity_auto_wire:
                self._next_capacity = time.monotonic() + self._capacity_interval()
                self._run_capacity_job(force=True)
        if key == "update_check_enabled" and (
            settings.get("update_check_enabled", True) or self._mock_update_override_active()
        ):
            if self._updater is not None or self._updater_auto_wire:
                self._run_update_check_job(force=False)

    def _merge_settings(self, key: str, value: Any) -> dict[str, Any]:
        """Normalise, persist, and return the new settings dict.

        Reloads external disk edits via :meth:`SettingsStore.reload_if_changed`
        before merging ``{**fresh_disk, key: value}`` so UI clicks never clobber
        concurrent ``bswap`` CLI writes.
        """
        fresh_disk = self._reload_disk_settings()
        base = fresh_disk if fresh_disk is not None else self._snapshot.settings
        settings = normalize_settings({**base, key: value})
        if self._persist_settings is not None:
            try:
                self._persist_settings(settings)
            except Exception as exc:
                _log(f"could not persist settings: {_describe(exc)}")
        return settings

    def _switch_to(self, slot_or_alias: str) -> None:
        if self._accounts is None:
            return
        error: str | None = None
        try:
            if not self._accounts.switch_to(slot_or_alias):
                error = f"switch to {slot_or_alias} was refused"
        except Exception as exc:
            error = _describe(exc)
        self._run_accounts_job(force=True, error_override=error)

    def _switch_best(self) -> None:
        """One-click "go where the engine would go" (switch-ux).

        The pick is claude-swap's (``strategy="best"``), not ours. A source
        that predates this command simply has no ``switch_best`` - report that
        instead of raising, so an older adapter degrades to a visible line.
        """
        if self._accounts is None:
            return
        switch_best = getattr(self._accounts, "switch_best", None)
        if not callable(switch_best):
            self._run_accounts_job(
                force=True,
                error_override="this account source cannot pick a best account",
            )
            return
        # The reason the refusal happened is the whole value of this command:
        # "all four are at their limit, staying on main" and "I could not read
        # the current account's usage" are different situations and the
        # operator acts differently on each. The source records that reason in
        # `last_error`, but `_accounts_diagnosis` only surfaces `last_error`
        # when `rows()` came back EMPTY - on a healthy fleet it returns None
        # and the reason would never reach the menu. So read it here and pass
        # it as the override; the generic line is the fallback for a source
        # that recorded nothing.
        before = getattr(self._accounts, "last_error", None)
        error: str | None = None
        try:
            if not switch_best():
                after = getattr(self._accounts, "last_error", None)
                error = (
                    after[:MAX_ERROR_CHARS]
                    if after and after != before
                    else "switch to the best account was refused"
                )
        except Exception as exc:
            error = _describe(exc)
        self._run_accounts_job(force=True, error_override=error)

    def _add_live_login(self) -> None:
        """``Add to pool: …``: claude-swap's ``cswap add`` for the live login.

        The refusal reason is the value here too (a credential that does not
        belong to the named account, a login that changed underneath), so it
        is read back from the source and shown, as :meth:`_switch_best` does.
        """
        add = getattr(self._accounts, "add_live_login", None)
        if not callable(add):
            return
        before = getattr(self._accounts, "last_error", None)
        error: str | None = None
        try:
            if not add():
                after = getattr(self._accounts, "last_error", None)
                error = (
                    after[:MAX_ERROR_CHARS]
                    if after and after != before
                    else "adding the signed-in login to the pool was refused"
                )
        except Exception as exc:
            error = _describe(exc)
        self._run_accounts_job(force=True, error_override=error)

    def _rebuild_index(self, backup_name: str | None = None) -> None:
        """Empty the rollup store and reset **every** scanner, then re-index.

        All-or-nothing across vendors on purpose: the store is shared, so
        emptying it while resetting only one vendor would drop the other
        vendor's days without re-reading them (its offsets still say
        "consumed") - a permanent, invisible undercount.

        **The snapshot comes first** (roadmap item 17). A rebuild is not
        idempotent against a shrinking corpus: Claude Code prunes
        ``~/.claude/projects`` on ``cleanupPeriodDays``, so a day the store
        recorded three weeks ago may have no transcript left to re-read, and
        what the rebuild produces can legitimately be *worse* than what it
        destroyed. :func:`statebackup.create_backup` therefore runs before the
        first ``clear()``, inside the same ``try`` - a snapshot that raises
        aborts the rebuild with the store intact, which is the whole point of
        taking it. *backup_name* is the directory name the confirmation dialog
        already showed the user, so the alert and the disk agree.
        """
        scanners = self._all_scanners()
        if not scanners or self._rollups is None:
            return
        try:
            home = self._state_home()
            if home is not None:
                created = statebackup.create_backup(home, name=backup_name)
                self._refresh_state_backups()
                _log(
                    f"state backed up to {created}"
                    if created is not None
                    else "nothing to back up before rebuild"
                )
            # A rebuild is a deliberate fresh start and re-reads everything
            # from offset 0, so the restore freeze - which exists only to stop
            # this process writing over files it never read - is answered by it.
            self._restore_frozen = None
            for name in ("clear", "reset", "drop_all"):
                method = getattr(self._rollups, name, None)
                if callable(method):
                    method()
                    break
            else:
                raise RuntimeError("rollup store cannot be emptied; refusing to re-index")
            # Any audit plan in flight describes the store that was just
            # destroyed. `clear()` bumps the store's generation, which is what
            # makes the refusal survive a restart; dropping the plan here is
            # what makes it survive THIS process. Both, because the plan can be
            # published by the audit thread a moment after the clear.
            self._drop_audit_plan("the cost index was rebuilt")
            for _vendor, scanner in scanners:
                scanner.reset()
            # The attribution cache is a decomposition OF the store that was
            # just emptied. Left standing it would be re-added on top of itself
            # by the re-index, which is the exact double count roadmap item 1
            # exists to prevent - one dimension lower.
            attribution = self._attribution
            if attribution is not None:
                try:
                    attribution.clear()
                    attribution.save(force=True)
                except Exception as exc:
                    _log(f"attribution clear failed: {_describe(exc)}")
            self._cost_project_rows = ()
            self._cost_session_rows = ()
            self._spend_index = None
            # Deliberately emptied, so no vendor may later be diagnosed as
            # having "lost" its offsets and have its rows dropped a second time.
            self._reconciled.update(vendor for vendor, _scanner in scanners)
            save_error: str | None = None
            try:
                self._rollups.save()
            except Exception as exc:
                # A failed save here means the emptied store never reached disk
                # while every scanner's offsets HAVE been reset — the next
                # restart reads a stale rollup against reset offsets. Logging
                # it and then publishing cost_error=None hid that from the only
                # person who can act on it (2026-08-26).
                save_error = _describe(exc)
                _log(f"rollup save after reset failed: {save_error}")
            self._publish(
                replace(
                    self._snapshot,
                    cost=None,
                    cost_error=save_error,
                    progress=IndexProgress(),
                )
            )
        except Exception as exc:
            self._publish(replace(self._snapshot, cost_error=_describe(exc)))

    def _restore_backup(self, name: str | None = None) -> None:
        """Copy a backup's files back over the live state (roadmap item 17).

        The undo for ``Rebuild cost index``, and it is deliberately the same
        thing the operator did by hand on 2026-09-10: put the files back. What
        it does NOT do is pretend the running process can carry on as if
        nothing happened - see :attr:`_restore_frozen`. The rollup store is
        re-read (``load()`` is public and replaces the store wholesale), the
        cost side stops scanning and stops saving, and the menu says so until
        the widget is relaunched. Half a restore - restored days against
        post-rebuild offsets - would be an invisible undercount, which is the
        one outcome worse than asking for a relaunch.
        """
        home = self._state_home()
        if home is None:
            return
        target = os.path.join(home, name) if name else statebackup.latest_backup(home)
        if target is None:
            self._publish(replace(self._snapshot, cost_error="no state backup to restore"))
            return
        try:
            restored = statebackup.restore_backup(target, home)
        except Exception as exc:
            self._publish(replace(self._snapshot, cost_error=_describe(exc)))
            return
        label = os.path.basename(os.fspath(target))
        self._restore_frozen = label
        _log(f"restored {statebackup.describe(restored)} from {target}")
        if self._rollups is not None:
            try:
                self._rollups.load()
                self._rollups_loaded = True
            except Exception as exc:
                _log(f"rollup reload after restore failed: {_describe(exc)}")
            # A restore replaces the days wholesale with other bytes, which is
            # exactly as fatal to an outstanding plan as a rebuild: `observed`
            # describes figures nobody holds any more. `load()` does not bump
            # the generation (it is a read), so this does.
            bump = getattr(self._rollups, "bump_generation", None)
            if callable(bump):
                try:
                    bump()
                except Exception as exc:  # pragma: no cover - defensive
                    _log(f"generation bump after restore failed: {_describe(exc)}")
        self._drop_audit_plan("the cost index was restored")
        self._refresh_state_backups()
        self._restore_note = (
            f"Restored {len(restored)} state file(s) from {label} - "
            "relaunch the widget to resume indexing"
        )
        self._publish(replace(self._snapshot, cost=self._restored_breakdown()))

    def _restored_breakdown(self) -> Any:
        """Today's figures from the just-restored store, or ``None``.

        Published instead of ``cost=None`` because the Cost section renders a
        missing breakdown as ``indexing…`` - which, on a widget that has just
        frozen its cost side, would be the one thing SPEC 4.3 forbids: a label
        claiming work that is not happening and will not happen until a
        relaunch.

        ``complete=True`` is a statement about the BREAKDOWN, not about the
        scanners: it means "these numbers are the whole of what this store
        holds", which is exactly true of a file that was captured whole. What
        the scanners think is a different question, and the diagnostics line
        answers it in words.
        """
        rollups = self._rollups
        pricing = self._pricing
        if rollups is None or pricing is None:
            return None
        try:
            return rollups.cost_breakdown(
                pricing,
                today=local_day_key(time.time()),
                progress=IndexProgress(complete=True),
            )
        except Exception as exc:
            _log(f"cost recompute after restore failed: {_describe(exc)}")
            return None

    def _apply_lookback(self, days: int) -> None:
        """Push a changed ``lookback_days`` into the seams that cache it.

        ``prune`` takes the window as an argument, but the indexer's scan
        window and the store's own window (which bounds ``save`` and clamps the
        breakdown's ``Last Nd`` labels) are constructor state. Without this a
        Settings change would be only half-applied. Both setters are optional -
        neither is in the protocol - so a seam that does not expose one keeps
        whatever it was built with.
        """
        if self._lookback_applied == days:
            return
        self._lookback_applied = days
        targets: list[tuple[Any, str]] = [(self._rollups, "set_keep_days")]
        targets += [(scanner, "set_lookback_days") for _v, scanner in self._all_scanners()]
        for target, name in targets:
            method = getattr(target, name, None)
            if callable(method):
                try:
                    method(days)
                except Exception as exc:
                    _log(f"{name}({days}) failed: {_describe(exc)}")

    # -- jobs --------------------------------------------------------------

    def _read_autoswitch(self, default: bool) -> bool:
        """claude-swap's answer, falling back to our mirrored setting."""
        if self._accounts is None:
            return default
        try:
            value = self._accounts.autoswitch_enabled()
        except Exception as exc:
            _log(f"autoswitch_enabled failed: {_describe(exc)}")
            return default
        return default if value is None else bool(value)

    def _accounts_diagnosis(self, rows: tuple[AccountRow, ...]) -> str | None:
        """Turn an empty, uncomplaining account read into a visible error.

        ``SwapAccountSource`` never raises: a missing ``claude_swap``, a locked
        Keychain or a renamed upstream symbol all end up as ``last_error`` plus
        an empty ``rows()``. Without this, a completely broken backend rendered
        as a normal, *empty* menu (``Accounts`` -> ``none found``) and the only
        trace was a log line on a stderr the user never sees (Rule 12).
        """
        if rows:
            return None
        source = self._accounts
        cause = getattr(source, "last_error", None)
        unavailable = getattr(source, "available", True) is False
        if not cause and not unavailable:
            return None
        return f"{ACCOUNTS_UNAVAILABLE}: {cause or 'no snapshot yet'}"[:MAX_ERROR_CHARS]

    def _maybe_record_quota_samples(
        self, accounts_rows: Sequence[AccountRow], quota_rows: Sequence[AccountRow]
    ) -> None:
        if self._rollups is None or not bool(self._settings().get("history_enabled", True)):
            return
        now_mono = time.monotonic()
        if now_mono - self._last_quota_sample_at < 60.0:
            return
        store = self._history_store()
        if store is None:
            return
        recorder = getattr(store, "record_quota_samples", None)
        if not callable(recorder):
            return
        self._last_quota_sample_at = now_mono
        try:
            recorder(tuple(accounts_rows) + tuple(quota_rows), now=time.time())
        except Exception as exc:
            _log(f"quota sample mirror failed: {_describe(exc)}")

    def _maybe_autoswitch_codex(self, quota_rows: tuple[AccountRow, ...]) -> tuple[AccountRow, ...]:
        settings = self._settings()
        if not (
            bool(settings.get("codex_autoswitch_enabled", False))
            and bool(settings.get("codex_tracking_enabled", True))
        ):
            return quota_rows
        now_mono = time.monotonic()
        if now_mono - self._last_codex_autoswitch_at < 30.0:
            return quota_rows
        live = [r for r in quota_rows if r.vendor == VENDOR_CODEX and r.slot < 0]
        if not live:
            return quota_rows

        legacy_patched = (
            safe_switch_codex_auth is not _ORIG_SAFE_SWITCH_CODEX_AUTH
            or best_codex_row is not _ORIG_BEST_CODEX_ROW
        )
        eval_fn = None if legacy_patched else evaluate_codex_autoswitch
        if eval_fn is None and not legacy_patched:
            cdx_mod = _import_optional("codex_accounts")
            cand_fn = getattr(cdx_mod, "evaluate_codex_autoswitch", None) if cdx_mod is not None else None
            if callable(cand_fn):
                eval_fn = cand_fn

        if callable(eval_fn):
            try:
                registry = _codex_registry(self._sources)
                accounts_dir = Path(
                    _codex_login.accounts_dir_for(self._sources)
                    if _codex_login is not None
                    else CODEX_ACCOUNTS_REGISTRY_PATH.parent / "codex-accounts"
                )
                reg_path = (
                    getattr(registry, "path", None)
                    if registry is not None
                    else CODEX_ACCOUNTS_REGISTRY_PATH
                )
                auth_path, fetch_states = _codex_source_context(self._sources)
                if self._codex_autoswitch_state is None and callable(CodexAutoSwitchState):
                    self._codex_autoswitch_state = CodexAutoSwitchState()
                try:
                    sig = inspect.signature(eval_fn)
                except (TypeError, ValueError):
                    sig = None
                params = sig.parameters if sig is not None else {}
                has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
                call_kw: dict[str, Any] = {}
                pos_args: list[Any] = []
                if "rows" in params:
                    call_kw["rows"] = tuple(live)
                elif "quota_rows" in params:
                    call_kw["quota_rows"] = tuple(live)
                elif params:
                    pos_args.append(tuple(live))
                if "settings" in params or has_varkw:
                    call_kw["settings"] = settings
                if "accounts_dir" in params or has_varkw:
                    call_kw["accounts_dir"] = accounts_dir
                if "auth_path" in params and auth_path is not None:
                    call_kw["auth_path"] = auth_path
                if "registry_path" in params or has_varkw:
                    call_kw["registry_path"] = reg_path
                if "fetch_states" in params and fetch_states:
                    call_kw["fetch_states"] = fetch_states
                if "state" in params and self._codex_autoswitch_state is not None:
                    call_kw["state"] = self._codex_autoswitch_state
                if "now" in params:
                    call_kw["now"] = time.time()
                if "live_sessions" in params:
                    call_kw["live_sessions"] = self._codex_rows if self._codex_rows else None
                if "enabled" in params:
                    call_kw["enabled"] = True
                res = eval_fn(*pos_args, **call_kw)
                switched_target: str | None = None
                switched_reason: str = ""
                if isinstance(res, tuple) and len(res) >= 1 and isinstance(res[0], bool):
                    if res[0]:
                        switched_target = str(res[1]) if len(res) > 1 and res[1] else "target"
                        switched_reason = str(res[2]) if len(res) > 2 and res[2] else ""
                elif isinstance(res, Mapping):
                    if bool(res.get("switched") or res.get("ok")):
                        switched_target = str(
                            res.get("target_alias") or res.get("target") or res.get("alias") or "target"
                        )
                        switched_reason = str(res.get("trigger") or res.get("reason") or "")
                elif isinstance(res, str):
                    if res.strip():
                        switched_target = res.strip()
                elif isinstance(res, bool):
                    if res:
                        switched_target = "target"
                elif res is not None:
                    if bool(getattr(res, "switched", False) or getattr(res, "ok", False)):
                        switched_target = str(
                            getattr(res, "target_alias", None)
                            or getattr(res, "target", None)
                            or getattr(res, "alias", None)
                            or "target"
                        )
                        switched_reason = str(
                            getattr(res, "trigger", "") or getattr(res, "reason", "") or ""
                        )
                if switched_target:
                    self._last_codex_autoswitch_at = now_mono
                    self._drop_codex_aliases()
                    suffix = f" ({switched_reason})" if switched_reason else ""
                    _log(f"codex autoswitch -> {switched_target}{suffix}")
                    self._force_sources_due()
                    return self._collect_quota_rows()
                return quota_rows
            except Exception as exc:
                _log(f"codex autoswitch engine failed: {_describe(exc)}")
                return quota_rows

        if not (callable(best_codex_row) and callable(safe_switch_codex_auth)):
            return quota_rows
        active_row = next((r for r in live if r.is_active), None)
        if active_row is None:
            return quota_rows
        expired = set(active_row.expired_windows or ())
        wk_capped = (
            active_row.seven_day_pct is not None
            and active_row.seven_day_pct >= 100.0
            and "seven_day" not in expired
        )
        fh_capped = (
            active_row.five_hour_pct is not None
            and active_row.five_hour_pct >= 98.0
            and "five_hour" not in expired
        )
        crit_note = getattr(active_row, "attention_kind", "") == "crit"
        if not (wk_capped or fh_capped or crit_note):
            return quota_rows
        candidate = best_codex_row(live)
        if candidate is None or candidate.is_active:
            return quota_rows
        target_alias = (candidate.alias or "").strip()
        if not target_alias:
            return quota_rows
        self._last_codex_autoswitch_at = now_mono
        try:
            registry = _codex_registry(self._sources)
            accounts_dir = (
                _codex_login.accounts_dir_for(self._sources)
                if _codex_login is not None
                else CODEX_ACCOUNTS_REGISTRY_PATH.parent / "codex-accounts"
            )
            ok, reason = safe_switch_codex_auth(
                target_alias,
                accounts_dir=Path(accounts_dir),
                registry_path=(
                    getattr(registry, "path", None)
                    if registry is not None
                    else CODEX_ACCOUNTS_REGISTRY_PATH
                ),
            )
            if ok:
                self._drop_codex_aliases()  # the default home's login changed: read it again
                _log(f"codex autoswitch -> {target_alias} ({reason})")
                self._force_sources_due()
                return self._collect_quota_rows()
        except Exception as exc:
            _log(f"codex autoswitch failed: {_describe(exc)}")
        return quota_rows

    def _note_limit_hit_slot(self, active_slot: int | None) -> tuple[float, bool]:
        """``(seen_at, initial)`` of the active account, for the limit-hit block.

        ``seen_at`` is the wall time this worker saw *active_slot* become the
        active account, whoever moved the login there (this job, the engine's
        own tick, a manual switch; another tool's switch counts from the next
        pass). ``initial`` says it is the first account the worker ever saw.
        While the login is on no known account nothing can be placed on one:
        every stop keeps its one first wake, none repeats, and the account the
        login comes back to, even the same one, starts a new time.
        """
        if active_slot is None:
            self._limit_hit_slot_lost = self._limit_hit_slot is not None
            return float("inf"), True
        if active_slot != self._limit_hit_slot or self._limit_hit_slot_lost:
            self._limit_hit_slot_initial = self._limit_hit_slot is None
            self._limit_hit_slot = active_slot
            self._limit_hit_slot_lost = False
            self._limit_hit_slot_seen_at = float(self._limit_hit_wall())
        return self._limit_hit_slot_seen_at, self._limit_hit_slot_initial

    def _run_accounts_job(self, *, force: bool, error_override: str | None = None) -> None:
        """Read claude-swap's usage store and (if enabled) tick autoswitch.

        ``refresh(force=False)`` respects claude-swap's pacing, so this makes
        no API call of our own (SPEC 3.5).

        It also re-reads the vendor pseudo-accounts, which is what keeps the
        Codex quota block on the 60 s cadence with the Claude bars rather than
        the 300 s cost cadence - and what makes it appear on a machine that has
        no ``claude_swap`` at all (SPEC-CODEX 5.5).
        """
        cdx_autoswitch = bool(self._settings().get("codex_autoswitch_enabled", False))
        if self._accounts is None:
            quota = self._maybe_autoswitch_codex(self._collect_quota_rows())
            self._maybe_record_quota_samples((), quota)
            if (
                quota != self._snapshot.quota_rows
                or cdx_autoswitch != self._snapshot.codex_autoswitch_enabled
            ):
                self._publish(
                    replace(
                        self._snapshot,
                        quota_rows=quota,
                        codex_autoswitch_enabled=cdx_autoswitch,
                    )
                )
            return
        try:
            self._accounts.refresh(force=force)
            rows = tuple(self._accounts.rows())
            active = self._accounts.active()
            autoswitch = self._read_autoswitch(
                default=bool(self._settings().get("autoswitch_enabled", False))
            )
            already_switched = False
            if autoswitch:
                # The adapter enforces claude-swap's own cadence and is a no-op
                # when the toggle is off; the check above is belt-and-braces so
                # a stale adapter cannot switch accounts behind an OFF label.
                poll_armed = getattr(self._accounts, "poll_armed_handoff", None)
                switched = poll_armed() if callable(poll_armed) else None
                if not switched:
                    switched = self._accounts.evaluate_autoswitch()
                if switched:
                    already_switched = True
                    _log(f"autoswitch -> {switched}")
                    self._accounts.refresh(force=True)
                    rows = tuple(self._accounts.rows())
                    active = self._accounts.active()
            if not error_override:
                error_override = self._accounts_diagnosis(rows)
            if not error_override:
                _forget_failures("accounts")
            fleet_snapshot = self._collect_fleet(rows, active)  # W3
            self._note_fleet_sessions(fleet_snapshot.sessions)
            active_slot = getattr(active, "slot", None) if active is not None else None
            slot_seen_at, slot_initial = self._note_limit_hit_slot(active_slot)
            limited_keys: set[tuple[int, str, int | None]] = set()
            limited_here = False
            for sess in fleet_snapshot.sessions:
                if not bool(getattr(sess, "hit_rate_limit", False)):
                    continue
                owner_slot = getattr(sess, "owner_slot", None)
                if not (active_slot is None or owner_slot is None or owner_slot == active_slot):
                    continue
                since = getattr(sess, "limit_since", None)
                here = isinstance(since, (int, float)) and float(since) >= slot_seen_at
                # A stop written before this account became active happened on the
                # account the login was on then: it says nothing about this one.
                # Only the first account this worker saw still counts an older
                # stop, and only for the first wake; so does a stop with no time.
                if not (here or slot_initial or since is None):
                    continue
                limited_keys.add(_session_limit_key(sess, active_slot))
                limited_here = limited_here or here
            fleet_ok = not any(
                "fleet unreadable" in str(note) for note in (fleet_snapshot.notes or ())
            )
            if fleet_ok:
                self._seen_rate_limit_sessions.intersection_update(limited_keys)
            new_limited = limited_keys - self._seen_rate_limit_sessions
            wake_label: str | None = None
            if new_limited and autoswitch:
                self._seen_rate_limit_sessions.update(new_limited)
                if not already_switched:
                    wake_label = "local limit-hit"
            elif (
                limited_here
                and autoswitch
                and not already_switched
                and _active_stale_held_followers_of(self._accounts) > 0
            ):
                # A session that stays limited is seen once; while the 429 hold
                # keeps the login in place, wake the switch again every 300 s,
                # and only for a stop that happened on this account.
                last_wake = self._limit_hit_last_wake_at
                if last_wake is None or (
                    self._limit_hit_monotonic() - last_wake >= _LIMIT_HIT_REWAKE_S
                ):
                    wake_label = "local limit-hit, repeat"
            if wake_label is not None:
                self._limit_hit_last_wake_at = self._limit_hit_monotonic()
                notify_fn = getattr(self._accounts, "notify_local_limit_hit", None)
                if callable(notify_fn):
                    try:
                        notify_fn(kind="rate_limit")
                    except Exception as exc:
                        _log(f"notify_local_limit_hit failed: {_describe(exc)}")
                reactive_switched = self._accounts.evaluate_autoswitch()
                if reactive_switched:
                    _log(f"autoswitch ({wake_label}) -> {reactive_switched}")
                    self._accounts.refresh(force=True)
                    rows = tuple(self._accounts.rows())
                    active = self._accounts.active()
                    if not error_override:
                        error_override = self._accounts_diagnosis(rows)
                    fleet_snapshot = self._collect_fleet(rows, active)
                    self._note_fleet_sessions(fleet_snapshot.sessions)
                    new_active_slot = getattr(active, "slot", None) if active is not None else None
                    if new_active_slot != active_slot:
                        # The login moved now: a later stop happens on the new account.
                        self._note_limit_hit_slot(new_active_slot)
                        self._seen_rate_limit_sessions.update(
                            _session_limit_key(sess, new_active_slot)
                            for sess in fleet_snapshot.sessions
                            if bool(getattr(sess, "hit_rate_limit", False))
                            and (
                                new_active_slot is None
                                or getattr(sess, "owner_slot", None) is None
                                or getattr(sess, "owner_slot", None) == new_active_slot
                            )
                        )
            quota = self._maybe_autoswitch_codex(self._collect_quota_rows())
            self._maybe_record_quota_samples(rows, quota)
            self._publish(
                replace(
                    self._snapshot,
                    accounts=rows,
                    quota_rows=quota,
                    active=active,
                    autoswitch_enabled=autoswitch,
                    accounts_error=error_override,
                    accounts_at=time.time(),
                    account_notes=_account_notes_of(self._accounts),
                    account_note_kinds=_account_note_kinds_of(self._accounts),
                    alert=_alert_of(self._accounts),
                    account_choice=_account_choice_of(self._accounts),
                    unmanaged_login=_unmanaged_login_of(self._accounts),
                    recent_events=_recent_events_of(self._accounts),
                    switch_note=_switch_note_of(self._accounts),
                    autoswitch_threshold=_autoswitch_threshold_of(self._accounts),
                    autoswitch_models=_autoswitch_models_of(self._accounts),
                    sessions=fleet_snapshot.sessions,  # W3
                    mappings=fleet_snapshot.mappings,  # W3
                    fleet_notes=fleet_snapshot.notes,  # W3
                    fleet_scanned=fleet_snapshot.pinned_scanned,  # W3
                    fable_burn_eta_minutes=_fable_burn_eta_minutes_of(self._accounts),
                    fable_burn_rate_pct_per_min=_fable_burn_rate_pct_per_min_of(self._accounts),
                    autoswitch_strategy=self._read_autoswitch_strategy(),
                    active_stale_held_followers=_active_stale_held_followers_of(self._accounts),
                    codex_autoswitch_enabled=cdx_autoswitch,
                    **self._ownership_env_fields(),
                )
            )
        except Exception as exc:
            # The last rows stay, and so does ``accounts_at``: it is when THEY were read, and
            # the quota half ages them from it (``_usage_age``, SPEC-CAPACITY 17.3). Stamping
            # the failure's time here made a stale reading look seconds old, and a failure
            # every minute kept it so. The menu tells a failed first read from one under way
            # by ``accounts_error``, not by this time.
            self._publish(
                replace(
                    self._snapshot,
                    accounts_error=error_override or _describe(exc, "accounts"),
                )
            )

    # -- fleet (W3) --------------------------------------------------------

    def _backup_dir(self) -> Any:
        """claude-swap's backup root, or ``None``.

        Derived from the adapter's own ``autoswitch_state_path()`` (that file
        lives directly in the backup dir) rather than hardcoded: claude-swap
        resolves the root per platform, and a hardcoded ``~/.claude-swap-backup``
        would silently read a directory nobody writes.
        """
        getter = getattr(self._accounts, "autoswitch_state_path", None)
        if not callable(getter):
            return None
        try:
            path = getter()
        except Exception:
            return None
        return path.parent if path is not None else None

    def _note_fleet_sessions(self, sessions: Any) -> None:
        note_fn = getattr(self._accounts, "note_fleet_sessions", None)
        if callable(note_fn):
            try:
                note_fn(sessions)
            except Exception as exc:
                _log(f"note_fleet_sessions failed: {_describe(exc)}")

    def _collect_fleet(
        self, rows: tuple[AccountRow, ...], active: AccountRow | None
    ) -> "fleet.FleetSnapshot":
        """One fleet pass, on the worker thread. Never raises.

        Pure file reads (SPEC 2.1): a handful of small JSON registry files plus
        ``os.kill(pid, 0)``. No subprocess, no network, nothing on the main
        thread. A failure degrades to a note the menu shows - never to a
        missing section that would read as "no sessions".
        """
        try:
            emails = {
                row.slot: row.email
                for row in rows
                if row.vendor == VENDOR_CLAUDE and row.email
            }
            return _safe_fleet_names(fleet.collect(
                backup_dir=self._backup_dir(),
                active_slot=active.slot if active is not None else None,
                emails=emails,
            ))
        except Exception as exc:
            return fleet.FleetSnapshot(notes=(f"fleet unreadable: {_describe(exc)}",))

    def _map_directory(self, cwd: str, slot: int) -> None:
        """Pin *cwd* to *slot* for the next ``cswap run`` there.

        Stored by IDENTITY (email + organizationUuid), which is what upstream
        keys on - slot numbers are reused when an account is removed and
        re-added. A slot whose identity we cannot read raises rather than
        writing a guessed mapping that would never resolve.
        """
        if not cwd or not os.path.isabs(cwd):
            # `MappingStore.set("")` would resolve to the WIDGET's own cwd and
            # pin that for every future `cswap run` there (review 2026-09-01).
            raise RuntimeError(
                f"cannot pin {cwd!r}: the session reported no absolute directory"
            )
        backup = self._backup_dir()
        if backup is None:
            raise RuntimeError(
                "cannot pin a directory: claude-swap's backup directory is unknown"
            )
        identity = fleet.identity_for_slot(backup, slot)
        if identity is None:
            raise RuntimeError(
                f"cannot pin to slot {slot}: its stored identity is unreadable"
            )
        email, org_uuid = identity
        fleet.set_mapping(backup, cwd, email, org_uuid)
        _log(f"pinned {cwd} -> slot {slot}")
        active = self._snapshot.active
        if active is not None and active.slot == slot:
            # The same-account fast path in `cswap run` execs plain `claude` on
            # the DEFAULT profile, so this pin buys no isolation while slot is
            # the active login - and that session will follow the next switch.
            _log(
                f"note: slot {slot} is the current default login, so `cswap run` in "
                f"{cwd} launches an UNPINNED session until the login changes"
            )
        self._run_accounts_job(force=False)

    def _unmap_directory(self, cwd: str) -> None:
        """Remove the pin on *cwd* (exact directory, not its ancestors)."""
        backup = self._backup_dir()
        if backup is None:
            raise RuntimeError(
                "cannot unpin a directory: claude-swap's backup directory is unknown"
            )
        removed = fleet.clear_mapping(backup, cwd)
        _log(f"unpinned {cwd}" if removed else f"no pin to remove for {cwd}")
        self._run_accounts_job(force=False)

    @staticmethod
    def _store_has_vendor(rollups: RollupStore, vendor: Vendor) -> bool:
        """Whether the store already holds days containing *vendor*'s usage.

        This is what makes the doubling guard below **per vendor**: adding
        Codex to an existing install means Codex starts with no scan state
        while the store is full of Claude days, and that is not a doubling
        risk - there is nothing of Codex's in there to double. Only a vendor
        whose own rows survived while its own offsets vanished can double.

        Errs towards ``True`` on any surprise: over-clearing costs one
        re-index, under-clearing corrupts the figures permanently.
        """
        try:
            for day in rollups.days():
                rollup = rollups.get(day)
                if rollup is None:
                    continue
                vendors = getattr(rollup, "vendors", None)
                if vendors is None:
                    return bool(getattr(rollup, "models", None)) and vendor == VENDOR_CLAUDE
                if vendor in vendors:
                    return True
        except Exception as exc:
            _log(f"could not inspect the rollup store for {vendor}: {exc!r}")
            return True
        return False

    def _reconcile_lost_scan_state(
        self, scanners: Sequence[tuple[Vendor, Any]], rollups: RollupStore
    ) -> None:
        """Drop a vendor's cached rows when *its* scan state came back missing.

        ``rollups.json`` and ``scan_state.json`` are two independently-persisted
        halves of one accounting fact, and ``merge`` is purely additive. If the
        offsets are gone while the rollup survived - the file deleted, truncated,
        or unparseable - the next pass re-reads the whole lookback window and
        ADDS it on top of what is already there: every day in the window doubles,
        permanently, once per loss (measured: ``Last 3d`` $1,568.52 -> $3,137.03,
        exactly 2.000x). This is the same invariant ``_rebuild_index`` documents;
        the only difference is that nobody clicked anything.

        **Trigger and cure are both per vendor.** The two vendors share one
        store because a window total has to span both, but they do not share an
        accounting fate: only a vendor that lost its own offsets while its own
        rows survived can double (:meth:`_store_has_vendor`), so only that
        vendor's rows are dropped (``RollupStore.drop_vendors``) and only its
        scanner is reset. Curing globally would delete the other vendor's
        history to fix a fault it did not have - and that history is not always
        reconstructible: Claude Code prunes ``~/.claude/projects`` on its own
        ``cleanupPeriodDays``, so a day that has aged off disk would be zeroed
        for good by a Codex-side cache loss. It also contradicts what both
        modules advertise (``contracts.CODEX_SCAN_STATE_PATH``: "deleting one
        vendor's cache re-indexes only that vendor").

        A store too old to know about vendors falls back to the global
        ``clear()`` + reset-everything cure, because for such a store the only
        vendor that can be in it is claude.

        **Called for every scanner the first time it appears**, not once per
        process: ``codex_tracking_enabled`` can be switched on mid-session, and
        an unavailable corpus (a late-mounted volume) can become available, so
        a source can join the tick after the store was loaded. Its first
        ``scan_once`` is still its first merge, and that is what has to be
        reconciled. :attr:`started_from_empty_state` is fixed at load, so
        re-asking is stable; ``_reconciled`` is what keeps the cure to once per
        vendor.
        """
        lost = [
            vendor
            for vendor, scanner in scanners
            if vendor not in self._reconciled
            and getattr(scanner, "started_from_empty_state", None) is True
            and self._store_has_vendor(rollups, vendor)
        ]
        self._reconciled.update(vendor for vendor, _scanner in scanners)
        if not lost:
            return
        days = len(rollups) if hasattr(rollups, "__len__") else 0
        if not days:
            return  # ordinary first run: nothing to double
        drop_vendors = getattr(rollups, "drop_vendors", None)
        if callable(drop_vendors):
            removed = drop_vendors(lost)
            # Only the lost vendors are re-read, so only their offsets may be
            # thrown away. The others' rows are still in the store and their
            # offsets still describe them correctly.
            doomed = set(lost)
            reset = [pair for pair in scanners if pair[0] in doomed]
            note = (
                f"scan state was missing for {', '.join(lost)}; dropped "
                f"{removed} cached row(s) for that vendor and re-read only its "
                "corpus, leaving every other vendor's history intact"
            )
        else:
            for name in ("clear", "reset", "drop_all"):
                method = getattr(rollups, name, None)
                if callable(method):
                    method()
                    break
            else:
                self._publish(
                    replace(
                        self._snapshot,
                        cost_error=(
                            "scan state lost and the rollup store cannot be emptied; "
                            "figures would double — use Rebuild cost index"
                        ),
                    )
                )
                return
            # A vendor-blind store was emptied wholesale, so every scanner's
            # offsets now say "consumed" for days that are gone; without
            # resetting them all, their history would vanish instead of being
            # re-read.
            reset = list(scanners)
            note = (
                f"scan state was missing for {', '.join(lost)}; dropped {days} "
                "cached day(s) and reset every source so the window is not "
                "counted twice"
            )
        for _vendor, scanner in reset:
            try:
                scanner.reset()
            except Exception as exc:
                _log(f"reset after reconciliation failed: {_describe(exc)}")
        _log(note)
        try:
            rollups.save()
        except Exception as exc:
            _log(f"rollup save after reconciliation failed: {_describe(exc)}")

    @staticmethod
    def _scan_note(vendor: Vendor, result: Any, *, labelled: bool) -> str:
        """The SPEC 2.1 evidence line for one scanner.

        Unlabelled and byte-identical to the pre-Codex wording when there is
        only one corpus, so a Claude-only install's diagnostics do not change.
        """
        prefix = f"{vendor_label(vendor)}: " if labelled else ""
        return (
            f"{prefix}{result.duration_ms:.0f} ms · {result.files_read} of "
            f"{result.files_seen} file(s) read · {result.bytes_read / 1024:,.0f} KB"
            f" · {result.records_counted:,} records"
        )

    def audit_status_label(self) -> str | None:
        """``Last audit: 11:40 · 0 drift`` for the Settings menu, or ``None``.

        Read on the AppKit thread, so it must not touch the disk: the label is
        computed on the worker (``_maybe_run_audit``, which runs every cost tick
        and has already loaded the sidecar there) and cached in
        ``_audit_status``. ``None`` before the first audit of this process,
        which is what keeps a machine that has never audited from claiming that
        it has. The docstring used to say "cached" while the reader went
        straight to ``SelfAudit.status_label`` - a sidecar read on the AppKit
        thread (fixed 2026-09-10).
        """
        return self._audit_status

    def _publish_audit_plan(
        self, repairs: Sequence[Any], note: str | None
    ) -> None:
        """Hand a finished audit's plan and note to the worker. **Audit thread.**

        The only writer of the pair from that thread, and it writes both at
        once: see ``_audit_lock``.
        """
        with self._audit_lock:
            self._audit_repairs = tuple(repairs)
            self._audit_note = note

    def _take_audit_plan(self) -> tuple[tuple[Any, ...], str | None]:
        """Take the outstanding plan and the note it was published with,
        leaving none behind. **Worker thread.** The note travels with the plan
        so the verdict written after the apply can only ever land on THIS
        plan's note, never on one the audit thread published meanwhile."""
        with self._audit_lock:
            plan, self._audit_repairs = self._audit_repairs, ()
            return tuple(plan), self._audit_note

    def _drop_audit_plan(self, reason: str) -> None:
        """Throw away any outstanding repair plan. **Worker thread.**

        Called by every path that replaces the store's contents wholesale
        (``_rebuild_index``, ``_restore_backup``). The plan is a correction
        against days that no longer exist, and the note must stop claiming a
        rebuild it will now never do.
        """
        with self._audit_lock:
            had = bool(self._audit_repairs)
            self._audit_repairs = ()
        if not had:
            # Nothing was pending, so nothing is being refused. A note left
            # from an audit that already applied its plan told the truth about
            # what happened to it, and rewriting it here would take that back.
            return
        _log(f"audit: repair plan dropped ({reason})")
        self._set_audit_note_tail(f"NOT rebuilt - {reason}")

    def _set_audit_note_tail(self, tail: str, expected: str | None = None) -> str | None:
        """Rewrite the published verdict of the current audit note.

        With *expected* (the note a plan was taken with), the rewrite happens
        only while that exact note is still the published one - a note the
        audit thread published mid-apply keeps its own pending tail.

        SPEC 3.2a: the note's tail is a claim about what happened to the plan,
        and only this thread knows. ``rebuilt`` is published *after* the repair
        landed; every other exit rewrites it to ``NOT rebuilt - <reason>``.
        Leaving the audit thread's optimistic wording standing is what let a
        dropped plan report a rebuild that never happened.
        """
        note = expected if expected is not None else self._audit_note
        if not note:
            return None
        try:
            from .audit import note_with_tail
        except Exception:  # pragma: no cover - defensive
            return None
        with self._audit_lock:
            if self._audit_note != note:
                return None
            self._audit_note = note_with_tail(note, tail)
            return self._audit_note

    def _maybe_run_audit(
        self,
        rollups: Any,
        scanners: Sequence[tuple[Vendor, Any]],
        *,
        today: str,
        settings: dict[str, Any],
        progress: IndexProgress,
    ) -> None:
        """Start today's self-audit if it is due, on a thread of its own.

        Four gates, each for its own reason:

        * ``self_audit_enabled`` off - the feature has an off switch like every
          other (house rule), and off means no corpus is re-read at all.
        * the first index is still running - the live store is *known* partial,
          so every cell would "drift" and the repair would fight the indexer.
        * one already running - the audit is idempotent but two of them would
          repair the same day twice against each other.
        * not due today - the sidecar remembers the day, so a restart at 09:00
          does not re-audit what 08:00 already did.

        The thread is a daemon and mutates nothing: it leaves its verdict in
        ``_audit_note`` and its repair PLAN in ``_audit_repairs``, and the next
        cost tick applies the one and publishes the other (SPEC 3.2a).
        """
        if not settings.get("self_audit_enabled", SETTINGS_DEFAULTS["self_audit_enabled"]):
            # Off means the note goes too. Leaving the last verdict standing
            # would keep a `!` line on the Cost section for a feature the owner
            # has switched off, with nothing left that could ever clear it
            # (lifecycle checklist: set / cleared / aged / rehydrated /
            # DISABLED).
            self._publish_audit_plan((), None)
            return
        if self._stop.is_set():
            return
        if not progress.complete:
            return
        thread = self._audit_thread
        if thread is not None and thread.is_alive():
            return
        if self._audit is None:
            try:
                from .audit import SelfAudit
            except Exception as exc:  # pragma: no cover - defensive
                _log(f"self-audit unavailable: {_describe(exc)}")
                return
            store_path = getattr(rollups, "path", None)
            self._audit = (
                SelfAudit.beside(store_path) if store_path is not None else SelfAudit()
            )
        audit = self._audit
        # The Settings line, refreshed on THIS thread every cost tick - before
        # the due check, so the label is current even on the ~287 ticks a day
        # that stop right there. `status_label` reads the sidecar from disk and
        # the AppKit thread must never do that.
        try:
            self._audit_status = audit.status_label()
        except Exception:  # pragma: no cover - a label must never raise
            self._audit_status = None
        try:
            if not audit.due(today=today):
                return
        except Exception as exc:
            _log(f"self-audit due check failed: {_describe(exc)}")
            return
        # Everything the audit needs from the LIVE scanners is read here, on the
        # worker thread, under their scan locks. The thread below then works
        # from frozen data - it used to call `tombstone_rollups` (and through it
        # `_ensure_states_loaded`) on the live scanners while a scan was in
        # flight.
        try:
            sources = audit.snapshot_scanners(tuple(scanners), today=today)
        except Exception as exc:
            _log(f"self-audit could not read scan state: {_describe(exc)}")
            return

        def _run() -> None:
            try:
                result = audit.run(rollups, sources, today=today)
                _log(result.log_line)
                # Data only, and both halves at once. `_apply_audit_repairs`
                # puts it into the store on the worker thread, at the top of
                # the next cost job, and rewrites the note's tail with what
                # actually happened to it.
                self._publish_audit_plan(result.repairs, result.note)
                audit.mark_ran(result, today=today)
            except Exception as exc:  # an audit must never kill the widget
                _log(f"self-audit failed: {_describe(exc)}")

        thread = threading.Thread(target=_run, name="cc-usage-audit", daemon=True)
        self._audit_thread = thread
        thread.start()

    def _apply_audit_repairs(self, rollups: Any) -> None:
        """Apply the audit's repair plan. **Worker thread**, never raises.

        The other half of the audit's split (roadmap item 2, hardened
        2026-09-10): the daemon thread computes, this applies. Each
        ``(day, vendor)`` goes in through ONE atomic
        ``replace_day_for_vendor`` - retract and re-add under a single
        acquisition of the store lock - and the plan carries what the audit
        OBSERVED as well as what it found, so a delta this worker merged while
        the audit was running is carried across instead of being overwritten by
        a stale absolute figure. Those deltas are bytes the indexer has already
        consumed; overwriting them loses them permanently.

        Runs before this tick's scans so the repaired day is what the merge
        lands on, and saves once for the whole plan: a crash between here and
        the next save would otherwise leave the inflated cells on disk with the
        audit already marked as done for today.
        """
        plan, taken_note = self._take_audit_plan()
        if not plan:
            return
        generation = int(getattr(rollups, "generation", 0) or 0)
        stale = [item for item in plan if int(getattr(item, "generation", 0)) != generation]
        if stale:
            # The store was rebuilt (or restored) between the plan and this
            # tick. The plan is a CORRECTION - current - observed + fresh - so
            # applying it now subtracts an `observed` that describes days
            # nobody holds any more: `max(0, 1M - 50M + 1M)` is 0, and the day
            # the re-index had just put back is silently zeroed. The older
            # guard only caught an EMPTY store, which a rebuild stops being on
            # its first delta; the generation catches it however far the
            # re-index has got.
            _log(
                "audit: repair plan dropped (the cost index was rebuilt: plan "
                f"generation {stale[0].generation}, store {generation})"
            )
            self._set_audit_note_tail("NOT rebuilt - the cost index was rebuilt since", expected=taken_note)
            return
        if not rollups.days():
            # Belt to the generation's braces: a store emptied by something
            # that does not bump the generation (a reconcile that dropped every
            # vendor's rows) still must not have a correction applied to it.
            _log("audit: repair plan dropped (the store was rebuilt)")
            self._set_audit_note_tail("NOT rebuilt - the store was emptied", expected=taken_note)
            return
        replace_day = getattr(rollups, "replace_day_for_vendor", None)
        if not callable(replace_day):
            _log(
                f"{len(plan)} audited day(s) could not be repaired: this store "
                "has no replace_day_for_vendor; rebuild the cost index"
            )
            self._set_audit_note_tail("NOT rebuilt - this store cannot repair a day", expected=taken_note)
            return
        repaired: list[str] = []
        pairs: list[tuple[str, str]] = []
        for item in plan:
            try:
                replace_day(
                    item.day,
                    item.vendor,
                    item.fresh_models,
                    observed=item.observed_models,
                )
            except Exception as exc:  # one bad day must not cost the tick
                _log(f"self-audit repair failed for {item.day}: {_describe(exc)}")
                continue
            pairs.append((item.day, item.vendor))
            if item.day not in repaired:
                repaired.append(item.day)
        if not repaired:
            self._set_audit_note_tail("NOT rebuilt - every repair failed", expected=taken_note)
            return
        try:
            rollups.save(force=True)
        except Exception as exc:
            _log(f"self-audit repair not saved: {_describe(exc)}")
        _log(f"audit: repaired {len(repaired)} day(s) on the worker")
        published = self._set_audit_note_tail("rebuilt", expected=taken_note)
        self._mirror_audit_repair(rollups, repaired)
        self._reset_repaired_projects(pairs, expected=published)

    def _reset_repaired_projects(
        self, pairs: Sequence[tuple[str, str]], expected: str | None = None
    ) -> None:
        """Drop the per-project split of every repaired ``(day, vendor)``.

        A repair rebuilds a day's AGGREGATE from the corpus. The attribution
        cache and ``history.daily_project`` are decompositions OF that
        aggregate, and nothing in the plan says how to decompose it - the plan
        is per ``(day, model)``. Left standing they keep quoting a split of a
        figure the aggregate has already disowned, and the two numbers disagree
        about that day for ever (the aggregate mirror had this fixed in
        ``_mirror_audit_repair``; this is the same fix one dimension along).

        So both are dropped for that day and vendor, and the note SAYS SO -
        "(project split for 2026-09-09 reset)" - because an empty decomposition
        with no explanation reads as a bug in the menu rather than as the
        deliberate consequence of a repair. The next scan re-attributes
        whatever it reads; a day whose transcripts are gone simply has no
        split any more, which is the honest answer.
        """
        if not pairs:
            return
        settings = self._settings()
        # Built here rather than read from `_attribution`, which is None until
        # the first `_absorb_attribution` of this process: on the tick after a
        # restart the stale split is still on disk, and skipping it because
        # nothing has loaded it yet is how it would survive the repair. Off
        # still means off - the store is never constructed then, so
        # `attribution.json` is never created (the rule the feature ships under).
        store = (
            self._attribution_store()
            if bool(settings.get("cost_by_project_enabled", True))
            else None
        )
        days: list[str] = []
        for day, vendor in pairs:
            dropped = 0
            if store is not None:
                drop = getattr(store, "drop_day_for_vendor", None)
                if callable(drop):
                    try:
                        dropped += int(drop(day, vendor) or 0)
                    except Exception as exc:
                        _log(f"attribution: repaired day not reset: {_describe(exc)}")
            if bool(settings.get("history_enabled", True)):
                history = self._history_store()
                drop_rows = getattr(history, "drop_project_day", None)
                if history is not None and callable(drop_rows):
                    try:
                        dropped += int(drop_rows(day, vendor) or 0)
                    except Exception as exc:
                        _log(f"history: repaired day not reset: {_describe(exc)}")
            if dropped and day not in days:
                days.append(day)
        if not days:
            return
        if store is not None:
            # Durable before the note claims it: the drop is the only thing
            # that makes the empty decomposition true, and a crash between the
            # two would leave the menu quoting the old split under a note that
            # says it was reset.
            try:
                store.save(force=True)
            except Exception as exc:  # pragma: no cover - defensive
                _log(f"attribution: save after repair failed: {_describe(exc)}")
            self._cost_project_rows = ()
            self._cost_session_rows = ()
            self._spend_index = None
        self._set_audit_note_tail(
            f"rebuilt (project split for {', '.join(days)} reset)", expected=expected
        )

    def _mirror_audit_repair(self, rollups: Any, days: Sequence[str]) -> None:
        """Push repaired days into the long-term record (roadmap item 8).

        ``history.sqlite`` mirrors the store's days, so a day the audit rebuilt
        must be REPLACED there rather than merged into - otherwise the mirror
        keeps the inflated figure for ever and the dashboard reads from it.
        Discovered by name (``replace_day``) so this works whichever way the
        two features merged, and silent when the feature is off or the store
        does not offer it.
        """
        if not bool(self._settings().get("history_enabled", True)):
            return
        store = self._history_store()
        if store is None:
            return
        replace_day = getattr(store, "replace_day", None)
        if not callable(replace_day):
            return
        for day in days:
            rollup = rollups.get(day)
            if rollup is None:
                continue
            try:
                replace_day(day, rollup, self._pricing)
            except Exception as exc:
                _log(f"history: audit repair not mirrored: {_describe(exc)}")
                self._history_errors = (f"history: {_describe(exc)}",)
                return

    @staticmethod
    def _retract(rollups: Any, result: Any) -> None:
        """Apply one scan's :attr:`ScanResult.retractions` to the store.

        ``retract_rollups`` is an *optional* capability of
        ``contracts.RollupStore``, discovered by name like ``clear`` and
        ``drop_vendors``. A store without it that is handed a non-empty
        retraction is the one case worth shouting about: the pass is about to
        re-add a contribution that nothing took out, which is the double count
        the ledger exists to prevent.
        """
        retractions = getattr(result, "retractions", ())
        if not retractions:
            return
        retract = getattr(rollups, "retract_rollups", None)
        if not callable(retract):
            _log(
                f"{len(retractions)} day(s) of re-read usage could not be retracted: "
                "this store has no retract_rollups; rebuild the cost index"
            )
            return
        try:
            clamped = retract(retractions)
        except Exception as exc:  # a broken retraction must not kill the tick
            _log(f"retraction failed: {_describe(exc, 'cost')}")
            return
        if clamped:
            # The ledger described more than the store held - pruned, rebuilt,
            # or partially lost. Not fatal, but never silent (Rule 12).
            _log(f"retraction clamped {clamped} cell(s) at zero")

    def _run_cost_job(self) -> float:
        """One incremental scan per vendor + cost recompute. Returns the next due time.

        The shape is unchanged from the single-vendor version and every
        ordering guarantee still holds; the only difference is that the scan
        step is a loop, and that the merged deltas of both vendors land in one
        store keyed by ``(vendor, model)`` so the window totals span both
        (SPEC-CODEX 5.2).
        """
        interval = self._cost_interval()
        if self._restore_frozen:
            # A restore put files on disk that this process has not read
            # (roadmap item 17). Scanning would credit records the restored
            # rollup already contains; saving would put the rebuild's state
            # back on top of the restore. Neither, until a relaunch.
            return time.monotonic() + interval
        settings = self._settings()
        if not settings.get("cost_tracking_enabled", True):
            if self._snapshot.cost is not None:
                self._publish(replace(self._snapshot, cost=None))
            return time.monotonic() + interval
        if not self.cost_available:
            return time.monotonic() + interval

        rollups = self._rollups
        pricing = self._pricing
        assert rollups is not None and pricing is not None
        scanners = self._scanners()
        if not scanners:
            # Every corpus is absent or switched off: nothing to read, and an
            # absent corpus is a normal state, not an error (SPEC-CODEX 5.5).
            return time.monotonic() + interval

        try:
            if not self._rollups_loaded:
                # Load before the first merge, never after: a load replaces the
                # in-memory store and would discard freshly merged deltas.
                rollups.load()
                self._rollups_loaded = True
            # Every tick, not only the first: a scanner that joins later (the
            # Codex toggle switched on, a corpus that became available) has its
            # own first merge to reconcile. Cheap - a no-op set membership test
            # once every vendor has been seen.
            self._reconcile_lost_scan_state(scanners, rollups)
            # The audit's plan from a previous tick, applied HERE - on this
            # thread, before anything is merged - so the repaired day is what
            # this tick's deltas land on and no reader ever sees a day with its
            # cells taken out and not yet put back (roadmap item 2).
            self._apply_audit_repairs(rollups)

            keep_days = int(
                settings.get("lookback_days", SETTINGS_DEFAULTS["lookback_days"])
            )
            self._apply_lookback(keep_days)
            # Roadmap item 6. Read every tick and pushed only on a change, so
            # flipping the setting takes effect on the next tick without the
            # scanners paying for a getattr sweep in steady state.
            self._set_attribution(
                bool(settings.get("cost_by_project_enabled", True))
            )

            before = [scanner.progress() for _v, scanner in scanners]
            was_partial = any(not item.complete for item in before)
            if was_partial:
                # Chunked mode re-runs about once a second. Only the corpora
                # that are actually still indexing take part: re-walking a
                # finished ~3,200-file tree every second to satisfy another
                # vendor's first index would burn the SPEC 2.1 idle budget for
                # no new data, and that vendor's own 300 s cadence has not come
                # due anyway.
                due = [pair for pair, item in zip(scanners, before) if not item.complete]
            elif len(scanners) > 1 and not self._force_all_sources:
                # SPEC 2.1: the 30 ms budget is PER TICK, and a steady tick is
                # ~100% directory walk - 6,270 `DirEntry.stat()` calls across
                # the two trees, zero files opened. Measured here: Claude 19.9 ms
                # (a bare hand-written walk of the same tree costs 19.8) + Codex
                # 9.9 ms = 30.1 ms combined, over the line, and nothing in
                # Python can make a walk cheaper than the walk.
                #
                # So the two corpora are walked on ALTERNATE ticks and the tick
                # fires proportionally more often: each vendor is still scanned
                # once per `cost_interval_seconds`, its data is exactly as fresh,
                # the time-averaged CPU is unchanged - and no single tick pays
                # for both trees. A vendor joining or leaving just shifts the
                # rotation; the worst case is one extra interval before its turn.
                index = self._scan_cursor % len(scanners)
                self._scan_cursor = index + 1
                due = [scanners[index]]
                interval = interval / len(scanners)
            else:
                # One corpus, or an explicit Refresh / settings change, which
                # must answer for every vendor at once rather than a slice.
                due = scanners
            self._force_all_sources = False
            budget = INDEX_CHUNK_SECONDS if was_partial else STEADY_SCAN_DEADLINE_SECONDS
            # The budget is split, not handed to each in turn: during a first
            # index one 15 GB corpus would otherwise eat every chunk and the
            # other vendor's figures would stay empty for as long as it ran.
            share = budget / len(due)
            results = []
            for _vendor, scanner in due:
                result = scanner.scan_once(deadline=time.monotonic() + share)
                results.append(result)
                # RETRACT BEFORE MERGE (roadmap item 1). A pass that re-read a
                # file from byte 0 hands back that file's recorded contribution;
                # taking it out first is what turns an add-only store into an
                # idempotent one. The other order would re-add the contribution
                # and then subtract it again, leaving the day short.
                self._retract(rollups, result)
                if result.deltas:
                    rollups.merge(result.deltas)
                # The same bytes, attributed. Same tick, same order (roadmap
                # item 6), so the project totals cannot drift from the day
                # totals they decompose.
                self._absorb_attribution(scanner)

            today = local_day_key(time.time())
            rollups.prune(today=today, keep_days=keep_days)
            self._publish_attribution(today, keep_days)

            # Combined over EVERY scanner, not just the ones that ran: one
            # vendor still indexing must keep the dollar figures behind the
            # `indexing…` label (SPEC 4.3, SPEC-CODEX 5.2).
            progress = IndexProgress.combined(scanner.progress() for _v, scanner in scanners)
            any_deltas = any(
                result.deltas or getattr(result, "retractions", ())
                for result in results
            )
            if any_deltas:
                # Unthrottled on purpose. The old 5 s throttle left up to five
                # seconds of merged deltas in memory while the indexer's offsets
                # were already durable, so a force-quit in that window silently
                # dropped them for good. There are only ~14 chunks in a whole
                # first index, so writing an 8 KB file per delta-producing tick
                # costs nothing measurable.
                rollups.save()
                self._last_rollup_save = time.monotonic()
            # ONLY NOW may the offsets be persisted: "these bytes are consumed"
            # must never reach disk before the tokens they contained. One save
            # covers both vendors, so neither may commit before it.
            self._commit_scan_state()

            # Integrity tick (roadmap item 2). After the merge and the commit,
            # so it audits the state a restart would find; on its own daemon
            # thread, so a slow corpus cannot starve the accounts tick.
            self._maybe_run_audit(rollups, scanners, today=today, settings=settings,
                                  progress=progress)
            # OPS-7: bound launchd's append-forever log once per local day, not
            # only at launch. Beside the store (as history_path_for does), so a
            # test's temp store never touches the installed widget's log.
            if getattr(self, "_log_bound_day", None) != today:
                self._log_bound_day = today
                store_path = getattr(rollups, "path", None)
                if store_path is not None:
                    try:
                        from .__main__ import _bound_widget_log

                        _bound_widget_log(log_path=os.path.join(
                            os.path.dirname(os.fspath(store_path)), "logs", "widget.log"))
                    except Exception as exc:
                        _log(f"log bound failed: {_describe(exc)}")

            breakdown =rollups.cost_breakdown(pricing, today=today, progress=progress)
            note = " | ".join(
                self._scan_note(vendor, result, labelled=len(scanners) > 1)
                for (vendor, _scanner), result in zip(due, results)
            )
            # Per vendor, and remembered: a steady tick reads ONE corpus, so
            # taking the error line from this tick alone would clear a still-
            # broken vendor's `!` row every time the other vendor's turn came
            # round and then bring it back - an error that blinks is an error a
            # user learns to ignore (Rule 12). Each vendor's line stands until
            # that vendor is read again and reports differently.
            for (scanned, _s), result in zip(due, results):
                self._scan_errors[scanned] = tuple(result.errors)
            errors = tuple(
                error
                for vendor, _scanner in scanners
                for error in self._scan_errors.get(vendor, ())
            )
            warning: str | None = None
            if not errors:
                _forget_failures("cost")
            else:
                warning = f"{len(errors)} file(s) unreadable: {errors[0]}"[:MAX_ERROR_CHARS]
            # Mirror the window into history.sqlite (roadmap item 8). AFTER the
            # rollups and the offsets are durable, so the long-term record can
            # never be ahead of the aggregate it mirrors, and traps its own
            # errors so a history failure cannot cost us this tick's numbers.
            self._mirror_history(rollups, keep_days, today)
            self._mirror_attribution(keep_days)
            self._publish(
                replace(
                    self._snapshot,
                    cost=breakdown,
                    progress=progress,
                    quota_rows=self._collect_quota_rows(),
                    cost_error=warning,
                    scan_note=note,
                    audit_note=self._audit_note,
                    cost_at=time.time(),
                )
            )
            if not progress.complete:
                made_progress = any(
                    result.files_read > 0 or result.deltas for result in results
                )
                # No progress while incomplete means the indexer is stalled or
                # idle; back off to the normal interval instead of spinning.
                delay = INDEX_CHUNK_PAUSE_SECONDS if made_progress else interval
                return time.monotonic() + delay
            return time.monotonic() + interval
        except Exception as exc:
            self._publish(
                replace(
                    self._snapshot,
                    cost_error=_describe(exc, "cost"),
                    cost_at=time.time(),
                )
            )
            return time.monotonic() + interval


# ---------------------------------------------------------------------------
# Menu helpers
# ---------------------------------------------------------------------------


class _CallbackRegistry(dict):
    """rumps' NSMenuItem -> (MenuItem, callback) map, where an item this app
    has retired answers a late click with a no-op instead of a KeyError
    raised inside an AppKit action."""

    def __missing__(self, _key: Any) -> tuple[None, Callable[[Any], None]]:
        return (None, _ignore_retired_click)


def _ignore_retired_click(_sender: Any) -> None:
    return None


def _menu_natives(items: Iterable[Any]) -> list[Any]:
    """Every NSMenuItem under *items* (rumps MenuItems), submenus included."""
    out: list[Any] = []
    stack = [item for item in items if item is not None]
    while stack:
        item = stack.pop()
        native = getattr(item, "_menuitem", None)
        if native is not None:
            out.append(native)
        try:
            stack.extend(child for child in item.values() if child is not None)
        except Exception:
            pass
    return out


def _callback_registry() -> dict[Any, Any] | None:
    """rumps' class-level NSMenuItem -> (MenuItem, callback) map, made a
    :class:`_CallbackRegistry` on first use; ``None`` if rumps changed shape."""
    owner = getattr(getattr(rumps, "rumps", None), "NSApp", None)
    registry = getattr(owner, "_ns_to_py_and_callback", None)
    if not isinstance(registry, dict):
        return None
    if not isinstance(registry, _CallbackRegistry):
        registry = _CallbackRegistry(registry)
        owner._ns_to_py_and_callback = registry
    return registry


def _retire_natives(natives: Iterable[Any], keep: Iterable[Any] = ()) -> int:
    """Release NSMenuItems that are no longer shown (review appkit-2).

    rumps records every MenuItem it creates in the class-level registry and
    never removes one, so every rebuild kept the whole previous menu alive -
    and under a card theme each BlockView with its Block, its paint/action
    closures and their snapshot. Drops the registry entry and detaches the
    view of each of *natives* not in *keep*. Returns how many it dropped.
    """
    registry = _callback_registry()
    if registry is None:
        return 0
    kept = set(keep)
    dropped = 0
    for native in natives:
        if native in kept:
            continue
        try:
            view = native.view()
            if view is not None:
                if hasattr(view, "block"):
                    view.block = None
                native.setView_(None)
        except Exception:
            pass
        if registry.pop(native, None) is not None:
            dropped += 1
    return dropped


def _dedupe_titles(items: Sequence[Any]) -> list[Any]:
    """Make every title in one menu level unique.

    ``rumps.Menu`` keys items by title and ignores a key it already holds, so
    two rows that happen to render identically would silently collapse into
    one. Padding the duplicate with zero-width spaces keeps the visible text
    identical while giving it a distinct key.
    """
    seen: set[str] = set()
    out: list[Any] = []
    for item in items:
        if item is None:
            out.append(item)
            continue
        if isinstance(item, str):
            item = rumps.MenuItem(item)
        title = getattr(item, "title", None)
        if isinstance(title, str):
            unique = title
            while unique in seen:
                unique += _ZWSP
            if unique != title:
                item.title = unique
            seen.add(unique)
        out.append(item)
    return out


def _submenu(title: str, children: Sequence[Any]) -> rumps.MenuItem:
    """A parent item with *children* attached, titles de-duplicated."""
    parent = rumps.MenuItem(title)
    for child in _dedupe_titles(children):
        parent.add(child)
    return parent


def _info(text: str) -> rumps.MenuItem:
    """A non-clickable line (no callback = greyed out in AppKit)."""
    return rumps.MenuItem(text, callback=None)


WORKTREE_ROW_TITLE_W = 400.0
"""The widest title of a worktree row in a group's own submenu (the third level of a native menu,
or the submenu of a Mac tab card row). :data:`card_base.MENU_TITLE_W` (270 pt) holds the MAIN
menu at the cards' width; a group's submenu is a window of its own whose width moves nothing
else, and at 270 pt a row kept about 38 characters, which cut ``orbit-2 · agent-0002`` to
``orbi…``: the names are how a person finds the folder. 400 pt plus AppKit's 78 pt of columns
is a 478 pt submenu."""


def _attach_block_submenus(blocks: Sequence[Any], items: Sequence[Any]) -> None:
    """A card block that lists rows (a worktrees group, SPEC-CAPACITY 14.8) opens them as a
    native submenu: its ``submenu_rows`` are ``(names, figure, tooltip, action)``, the action a
    zero-argument callable or ``None`` for a line with nothing to click. Each title is fitted to
    the menu's width with the names cut first, so a long folder name cannot widen the submenu and
    the figure stays."""
    for block, item in zip(blocks, items):
        rows = getattr(block, "submenu_rows", None)
        if not rows or item is None:
            continue
        for child in _block_submenu_children(rows):
            item.add(child)


def _shown_session_name(line: Any) -> str:
    """A room row's name for a log line or a menu note, through :func:`control.safe_name`: the
    room's own rows carry a safe name already, and a row made elsewhere must not bring a path."""
    from . import control

    if line is None:
        return ""
    return control.safe_name(getattr(line, "name", ""), str(getattr(line, "place", "") or ""))


def _safe_fleet_names(snapshot: Any) -> Any:
    """*snapshot* (a ``fleet.FleetSnapshot``) with each session's name through
    :func:`control.safe_name`: a name that is a path becomes the session's place. The fleet rows
    the worker keeps feed every surface that names a session without the control room (the
    notifications, the Capacity reading's holders, the Claude tab), so the rule is applied once
    where they are kept (SPEC-CAPACITY 19.6, the wave-7 join). Any other name is kept."""
    from . import control
    from .capacity import place_for

    rows = tuple(getattr(snapshot, "sessions", ()) or ())
    kept = []
    changed = False
    for row in rows:
        name = str(getattr(row, "name", "") or "")
        safe = control.safe_name(name, place_for(str(getattr(row, "cwd", "") or "") or None)) if name else ""
        if safe != name:
            row = replace(row, name=safe)
            changed = True
        kept.append(row)
    return replace(snapshot, sessions=tuple(kept)) if changed else snapshot


def _block_submenu_children(rows: Sequence[Any]) -> list[Any]:
    """The items of a card block's native submenu, one per ``(names, figure, tooltip, action)``
    row, titles de-duplicated: the one builder of :func:`_attach_block_submenus` and of the
    live fill of an open menu (:func:`_live_fill_submenus`)."""
    children: list[Any] = []
    for left, right, tip, act in rows:
        callback = (lambda _sender, a=act: a()) if callable(act) else None
        child = rumps.MenuItem(_capacity_pair_title("", str(left), str(right), WORKTREE_ROW_TITLE_W),
                               callback=callback)
        if tip:
            try:
                child._menuitem.setToolTip_(_ns(str(tip)))
            except Exception:
                pass
        children.append(child)
    return _dedupe_titles(children)


def _submenu_rows_key(rows: Sequence[Any]) -> tuple[Any, ...]:
    """What a submenu shows of its rows: the words and whether each has a click. An action is
    made anew at each build, so its identity is not a change."""
    return tuple((str(left), str(right), str(tip or ""), callable(act)) for left, right, tip, act in rows)


_LIVE_ROWS_FAILED: set[str] = set()
"""Exception types a ``live_rows`` has raised, each logged once: the fill runs at every publish
while the menu is open, and a row that keeps failing would write a line each time."""


def _live_fill_submenus(menu: Any, snapshot: Any) -> int:
    """Make the rows of every open-menu block that has ``live_rows`` again from *snapshot*, and
    where they differ from what its submenu shows, replace that submenu's items in place: the
    same ``NSMenu`` object, items from :func:`_block_submenu_children` (SPEC-CAPACITY 19.3: a
    container read that ends while the menu is open reaches the open submenu). Nothing else of
    the menu is touched; a ``live_rows`` that raises changes nothing and is one log line by
    type. How many submenus were replaced."""
    replaced = 0
    if menu is None:
        return replaced
    try:
        natives = list(menu.itemArray())
    except Exception:  # noqa: BLE001 - no menu to walk
        return replaced
    for native in natives:
        try:
            view = native.view()
        except Exception:  # noqa: BLE001
            continue
        block = getattr(view, "block", None)
        live = getattr(block, "live_rows", None)
        if not callable(live):
            continue
        sub = native.submenu()
        if sub is None:
            continue
        try:
            rows = tuple(live(snapshot))
            if not rows or _submenu_rows_key(rows) == _submenu_rows_key(getattr(block, "submenu_rows", None) or ()):
                continue
            children = _block_submenu_children(rows)
        except Exception as exc:  # noqa: BLE001 - the open submenu stays as it was
            kind = type(exc).__name__
            if kind not in _LIVE_ROWS_FAILED and len(_LIVE_ROWS_FAILED) < 32:
                _LIVE_ROWS_FAILED.add(kind)
                _log(f"live submenu rows failed: {kind}")
            continue
        sub.removeAllItems()
        for child in children:
            sub.addItem_(child._menuitem)
        block.submenu_rows = rows
        replaced += 1
    return replaced


_MENU_DELEGATE_CLASS: Any = None


def _menu_delegate_class() -> Any:
    """The status menu's delegate class, made once (an Objective-C class name is the process's):
    its ``menuWillOpen_`` calls the instance's ``on_open``."""
    global _MENU_DELEGATE_CLASS
    if _MENU_DELEGATE_CLASS is None:
        from Foundation import NSObject

        class CCUsageMenuDelegate(NSObject):  # type: ignore[misc]
            def menuWillOpen_(self, _menu: Any) -> None:
                on_open = getattr(self, "on_open", None)
                if callable(on_open):
                    on_open()

        _MENU_DELEGATE_CLASS = CCUsageMenuDelegate
    return _MENU_DELEGATE_CLASS


_CAPACITY_TEXT_ROLE: dict[str, str] = {"ok": "label", "warn": "warn_text", "crit": "crit_text"}
"""Capacity severity -> a TEXT role. Text is never drawn in a bar fill
(``ok`` is systemBlue, ``warn``/``crit`` the raw hues): the ``*_text`` roles
are the legible variants every card theme already uses."""


def _capacity_title(text: str, maxw: float | None = None) -> str:
    """A Capacity row title, capped to the menu's width.

    :func:`card_base.fit_menu_title` when the cards are importable (the same
    cap the common tail uses), its own 32-character fallback otherwise: a
    native title wider than ``MENU_TITLE_W`` widens the WHOLE menu past the
    fixed-width cards (review appkit-1)."""
    if _card_base is not None:
        return _card_base.fit_menu_title(text) if maxw is None else _card_base.fit_menu_title(text, maxw)
    cap = 32 if maxw is None else int(32 * maxw / 270.0)
    return text if len(text) <= cap else text[: cap - 1].rstrip() + "…"


def _capacity_tint(item: Any, role: str) -> None:
    """Recolour a native Capacity row with a text role; plain when AppKit is absent."""
    if _card_base is not None and role != "label":
        _card_base.apply_native_title(item, [(str(item.title), role)])


def _capacity_pair_title(pad: str, left: str, right: str, maxw: float | None = None) -> str:
    """``{pad}{left}  {right}`` inside the menu's width, cutting the NAME first.

    A tail cut of the whole line would drop the figure, the one thing a
    Capacity row is for; so while the line is too wide the left part is
    shortened (binary search, a few width measurements, and only for the rare
    row that does not fit) and the right part kept whole. A figure that is
    itself too wide falls back to the plain tail cut."""
    full = f"{pad}{left}  {right}".rstrip()
    fitted = _capacity_title(full, maxw)
    if fitted == full or not right:
        return fitted
    lo, hi, best = 1, len(left) - 1, ""
    while lo <= hi:
        mid = (lo + hi) // 2
        candidate = f"{pad}{left[:mid].rstrip()}…  {right}"
        if _capacity_title(candidate, maxw) == candidate:
            best, lo = candidate, mid + 1
        else:
            hi = mid - 1
    return best or fitted


def _capacity_wrapped_items(text: str, pad: str, role: str = "label") -> list[Any]:
    """*text* as one or two non-clickable lines inside the menu's width, broken at a
    space (the words are the model's, only the break is ours), the whole text in each
    line's tooltip. A native title holds about 270 pt, which cut a sentence mid-word.

    The break starts from the longest prefix that fits, which :func:`_capacity_title`
    already found for the whole line (its tail cut, ``prefix…``), backed off to its
    last space. That cut kept room for the ``…`` a line broken at a space does not
    draw, so the word it fell inside is tried whole, once (it fits now and then);
    the first word end that does not fit stops it. Probing every cut point from the
    longest down measured each head anew (review C17); the break is the same."""
    first, rest = text, ""
    whole = f"{pad}{text}"
    fitted = _capacity_title(whole)
    if fitted != whole and fitted.endswith("…"):
        prefix = fitted[: -len("…")]
        cut = len(prefix)
        # The tail cut strips a trailing space: a cut on a word's end keeps that word.
        end = max(cut if whole[cut:cut + 1] == " " else prefix.rfind(" "), len(pad))
        while True:
            nxt = whole.find(" ", end + 1)
            if nxt < 0 or _capacity_title(whole[:nxt]) != whole[:nxt]:
                break
            end = nxt
        if end > len(pad):
            first, rest = whole[len(pad):end].rstrip(" "), whole[end:].lstrip(" ")
    items: list[Any] = []
    for line in [f"{pad}{first}"] + ([f"{pad}  {rest}"] if rest else []):
        item = _info(_capacity_title(line))
        _capacity_tint(item, role)
        try:
            item._menuitem.setToolTip_(_ns(text))
        except Exception:
            pass
        items.append(item)
    return items


_CONTROL_TONE_ROLE: dict[str, str] = {"good": "good_text", "warn": "warn_text", "crit": "crit_text"}
"""A control-room tone (:func:`control.sentence_tone`) -> a native menu TEXT role; no
tone is ``label``, the menu's plain text."""

QUEUE_MAX_AGE_INTERVALS = 3
"""A heavy-check reading older than this many Capacity intervals is dropped (``None``, drawn
``not read``) while Capacity's pass keeps failing: the queue is read only with a pass that
succeeds, and a stale ``1 running`` must not stand for as long as the failures last."""


_CONTROL_UNREAD = "Session details could not be read"
"""What a sessions list says when the worker published no control room (SPEC-CAPACITY 13.7)."""


def _control_row_dress(item: Any, line: Any, room: Any, pad: str) -> None:
    """Give *item* a joined session row's title and tooltip, both from
    :mod:`control` (every word of a row is the model's), taken at the room's own
    ``built_at``: this runs on the AppKit thread and reads no clock."""
    from . import control

    name, *figures = control.row_cells(line, at=room.built_at)
    # One space between the figures: at 270 pt a wider separator left the name two letters.
    item.title = _capacity_pair_title(pad, name, " ".join(figures))
    try:
        item._menuitem.setToolTip_(_ns(control.row_tip(line, at=room.built_at)))
    except Exception:
        pass


def _capacity_row_item(row: Any, pad: str) -> rumps.MenuItem:
    """One :class:`themes.CapacityRow` as a non-clickable line, its tip as the tooltip."""
    item = _info(_capacity_pair_title(pad, row.left, row.right))
    if row.tip:
        try:
            item._menuitem.setToolTip_(_ns(row.tip))
        except Exception:
            pass
    _capacity_tint(item, _CAPACITY_TEXT_ROLE.get(row.tone, "label"))
    return item


_CAPACITY_NUMBER_RE = re.compile(r"[+\-\u2212]?\d[\d.,]*")
"""A bare number, as a figure's words carry it before its unit."""


def _capacity_row_items(row: Any, pad: str) -> list[Any]:
    """One :class:`themes.CapacityRow` as one native line, or two when its figure is wider than
    the menu. A native title holds about 270 pt, and a figure cut at its tail loses its meaning
    (``2.0 GB in use of 3.0 GB · 2.0 GB…`` for a swap that grew 2.0 GB in ten minutes). Such a
    row continues on a second line: after the last `` · `` that leaves two lines that fit, else
    at a space (:func:`_capacity_wrapped_items`). Every word is kept and is the shared view's;
    both lines carry the whole figure, then the row's tip, as their tooltip."""
    first = _capacity_row_item(row, pad)
    full = f"{pad}{row.left}  {row.right}".rstrip()
    named = getattr(row, "group", "") != "machine"
    if str(first.title) == full or (named and not str(first.title).endswith("…")):
        # It fits; or it is a row named after a process, whose name was shortened and whose
        # figure is whole. A Machine row's left part is a fixed word (``Compressor``), which
        # is never cut: such a row takes the second line too.
        return [first]
    role = _CAPACITY_TEXT_ROLE.get(row.tone, "label")
    parts = str(row.right).split(" · ")
    items: list[Any] = []
    for cut in range(len(parts) - 1, 0, -1):
        head = f"{pad}{row.left}  {' · '.join(parts[:cut])}"
        tail = f"{pad}  {' · '.join(parts[cut:])}"
        if _capacity_title(head) == head and _capacity_title(tail) == tail:
            for line in (head, tail):
                item = _info(line)
                _capacity_tint(item, role)
                items.append(item)
            break
    if not items:
        # No separator to break at: the last space that leaves two lines that fit, and never
        # one between a number and its unit (``holding 34.0`` / ``GB``).
        whole = f"{pad}{row.left}  {row.right}"
        for cut in range(len(whole) - 1, len(pad) + len(str(row.left)) + 1, -1):
            if whole[cut] != " " or _CAPACITY_NUMBER_RE.fullmatch(whole[:cut].rsplit(" ", 1)[-1]):
                continue
            head, tail = whole[:cut].rstrip(), f"{pad}  {whole[cut:].strip()}"
            if _capacity_title(head) == head and _capacity_title(tail) == tail:
                for line in (head, tail):
                    item = _info(line)
                    _capacity_tint(item, role)
                    items.append(item)
                break
    if not items:
        items = _capacity_wrapped_items(f"{row.left}  {row.right}", pad, role)
    tip = f"{row.left}: {row.right}" + (f"\n{row.tip}" if row.tip else "")
    for item in items:
        try:
            item._menuitem.setToolTip_(_ns(tip))
        except Exception:
            pass
    return items


def _check(item: rumps.MenuItem, on: bool) -> rumps.MenuItem:
    """Set the native checkmark. Used *in addition* to an ON/OFF label."""
    item.state = 1 if on else 0
    return item


def _apply_activation_policy() -> None:
    """``NSApplicationActivationPolicyAccessory`` - no Dock icon, no Cmd-Tab.

    ``rumps`` never sets a policy, so under a framework Python the process
    would park a "Python" icon in the Dock for as long as the widget runs
    (SPEC 5). Failure is non-fatal: a Dock icon is ugly, not broken.
    """
    try:
        import AppKit

        AppKit.NSApplication.sharedApplication().setActivationPolicy_(
            AppKit.NSApplicationActivationPolicyAccessory
        )
    except Exception as exc:  # pragma: no cover - depends on the host AppKit
        _log(f"could not set accessory activation policy: {exc!r}")


# ---------------------------------------------------------------------------
# The app
# ---------------------------------------------------------------------------


class CCUsageWidgetApp(rumps.App):
    """The status-bar app (SPEC 4).

    Collaborators are injected - this class constructs none of them, which is
    what lets ``__main__`` wire real implementations and a test wire fakes.
    Every method on this class runs on the AppKit main thread and does no I/O;
    clicks are turned into worker commands.
    """

    def __init__(
        self,
        *,
        accounts: AccountSource | None = None,
        indexer: TranscriptIndexer | None = None,
        rollups: RollupStore | None = None,
        pricing: PricingTable | None = None,
        settings: dict[str, Any] | None = None,
        persist_settings: Callable[[dict[str, Any]], None] | None = None,
        wiring_errors: Sequence[str] = (),
        sources: Sequence[TranscriptSource] | None = None,
        confirm: Callable[..., bool] | None = None,
        name: str = APP_NAME,
        antigravity: Any | None = None,
        updater: Any | None = None,
        settings_store: Any | None = None,
    ) -> None:
        super().__init__(name, title=TITLE_ICON, quit_button=None)
        self._confirm_cb = confirm or _confirm
        """Modal used in front of the two destructive menu actions.

        Injected rather than patched so a test can answer the question without
        a window ever existing; the default (:func:`_confirm`) answers "no"
        under ``CC_USAGE_WIDGET_NO_REVEAL`` for the same reason."""
        normalized = normalize_settings(settings)
        self._lock = threading.Lock()
        self._snapshot = UiSnapshot(
            settings=normalized,
            autoswitch_enabled=bool(normalized["autoswitch_enabled"]),
            codex_autoswitch_enabled=bool(normalized.get("codex_autoswitch_enabled", False)),
            wiring_errors=tuple(wiring_errors),
        )
        self._dirty = False
        self._fast_repaint_pending = False
        self._worker = BackgroundWorker(
            publish=self._publish,
            snapshot=self._snapshot,
            accounts=accounts,
            indexer=indexer,
            rollups=rollups,
            pricing=pricing,
            persist_settings=persist_settings,
            sources=sources,
            source_factory=_build_extra_sources,
            antigravity=antigravity,
            updater=updater,
            settings_store=settings_store,
        )
        self._sync_timer = rumps.Timer(self._on_sync_tick, SYNC_INTERVAL_SECONDS)
        self._quit_timer: Any = None
        self._quit_deadline = 0.0
        self._worker_restarts = 0
        self._worker_alive_since = 0.0
        self._running = False
        self._auto_compact = False
        self._auto_icon_only = False
        self._auto_compact_since = 0.0
        self._compact_trigger_others = 0
        self._compact_trigger_title_len = 0
        self._title_hidden_streak = 0
        self._title_fit_checked_at = 0.0
        self._hotkey_monitor: Any = None
        self._quitting = False
        """Set by the first :meth:`shutdown`, whoever asked for it."""
        self._exit_status: int | None = None
        """``None`` for every quit but one: a Capacity self-restart sets
        :data:`SELF_RESTART_EXIT_STATUS` here before it starts the normal
        shutdown, and ``__main__`` exits with it once the flush is done."""
        self._self_restart_refusal: str | None = "not started by launchd"
        """Why a cap trip may not restart this process; ``__main__`` replaces it
        through :meth:`configure_self_restart`. The default refuses, so a panel
        run by hand (or built by a test) never exits on its own with nobody to
        bring it back."""
        self._self_restart_after_restart: bool = False
        """The previous process exited with :data:`SELF_RESTART_EXIT_STATUS`
        (``__main__`` reads it from launchd once, at start)."""
        self._main_dispatch: Callable[[Callable[[], None]], None] = _dispatch_to_main
        """Runs a callable on the AppKit main thread. A seam for tests."""
        self.rebuild_menu()

    # -- lifecycle ---------------------------------------------------------

    def _register_sync_timer_common_modes(self) -> None:
        """Add ``_sync_timer``'s underlying NSTimer to ``NSRunLoopCommonModes`` so
        desktop hand-offs (opening Dashboard / Terminal) run even while NSMenu is open."""
        try:
            from Foundation import NSRunLoop, NSRunLoopCommonModes

            nstimer = getattr(self._sync_timer, "_nstimer", None)
            if nstimer is not None:
                NSRunLoop.currentRunLoop().addTimer_forMode_(nstimer, NSRunLoopCommonModes)
        except Exception:
            pass

    def _sync_global_hotkeys(self, enabled: bool) -> None:
        """Install or remove opt-in global hotkeys (`⌃⌥B` Switch Best, `⌃⌥U` Refresh)."""
        if not enabled or not self._running or os.environ.get(_NO_REVEAL_ENV):
            mon, self._hotkey_monitor = getattr(self, "_hotkey_monitor", None), None
            if mon is not None:
                try:
                    import AppKit

                    AppKit.NSEvent.removeMonitor_(mon)
                except Exception:
                    pass
            return
        if getattr(self, "_hotkey_monitor", None) is not None:
            return
        try:
            import AppKit

            ctrl_opt = int(AppKit.NSEventModifierFlagControl) | int(AppKit.NSEventModifierFlagOption)
            cmd_mask = int(AppKit.NSEventModifierFlagCommand)

            def _on_key(event: Any) -> None:
                try:
                    flags = int(event.modifierFlags())
                    if (flags & ctrl_opt) != ctrl_opt or (flags & cmd_mask):
                        return
                    ch = str(event.charactersIgnoringModifiers() or "").lower()
                    if ch == "b":
                        self._on_switch_best(None)
                    elif ch == "u":
                        self._on_refresh_now(None)
                except Exception:
                    pass

            self._hotkey_monitor = AppKit.NSEvent.addGlobalMonitorForEventsMatchingMask_handler_(
                AppKit.NSEventMaskKeyDown, _on_key
            )
        except Exception as exc:
            _log(f"global hotkeys unavailable: {_describe(exc)}")

    def run(self, **options: Any) -> None:
        """Start the worker and the repaint tick, then enter the AppKit loop.

        The extra vendor sources are wired from **here**, as a queued worker
        command, for two reasons: building one stats a corpus root and the
        constructor runs on the AppKit main thread (SPEC 2.3), and a widget
        that is constructed but never run - every test in ``tests/`` - must not
        touch ``~/.codex`` at all.
        """
        _apply_activation_policy()
        self._running = True
        self._worker.attach_notifier(
            notify_mod.build_notifier(settings=lambda: self.snapshot().settings, log=_log)
        )
        self._worker.attach_ownership_env_probe(OwnershipEnvProbe(backup_dir=self._worker._backup_dir))
        self._attach_self_restart()
        self._worker.submit(_CMD_WIRE_SOURCES, None)
        self._worker.start()
        self._sync_timer.start()
        self._register_sync_timer_common_modes()
        self._sync_global_hotkeys(bool(self.snapshot().settings.get("global_hotkeys_enabled", False)))
        try:
            super().run(**options)
        finally:
            self._running = False
            self._sync_global_hotkeys(False)
            self._worker.stop()

    QUIT_GRACE_SECONDS = 5.0
    """How long the worker gets to reach its final flush after a Quit."""

    def shutdown(self, *, exit_status: int | None = None) -> None:
        """Ask the worker to finish, then leave the AppKit loop once it has.

        The single quit path: the Quit menu item and ``__main__``'s SIGINT /
        SIGTERM handlers all call this, so a signal exits exactly as cleanly as
        a click. Idempotent.

        *exit_status* is given only by a Capacity self-restart (75). A person's
        quit and a self-restart must not take each other's exit status: a Quit
        clicked while a self-restart is flushing has to leave the panel down
        (status 0, launchd does not bring it back), and a cap trip that arrives
        while a person's quit is in flight must not turn that quit into a
        restart. So a quit with no status always clears the mark, and a quit
        with one sets it only if no quit is already under way.

        It **signals** rather than joins. Joining here blocked the AppKit main
        thread for as long as the worker was inside a Keychain read or an HTTPS
        request (SPEC 2.3), and a join that timed out was indistinguishable from
        a clean exit - so the final flush was skipped silently. Liveness is
        polled instead, and a deadline that expires is logged loudly.
        """
        if exit_status is None:
            self._exit_status = None
        elif not self._quitting:
            self._exit_status = int(exit_status)
        already, self._quitting = self._quitting, True
        if already or self._quit_timer is not None:
            return  # a quit is already in flight
        try:
            self._sync_timer.stop()
        except Exception:  # pragma: no cover - a timer that never started
            pass
        if not self._worker.alive:
            self._worker.stop(timeout=0.0)
            rumps.quit_application()
            return
        self._worker.signal_stop()
        self._quit_deadline = time.monotonic() + self.QUIT_GRACE_SECONDS
        try:
            self._quit_timer = rumps.Timer(self._on_quit_tick, 0.2)
            self._quit_timer.start()
        except Exception:  # pragma: no cover - no runloop to hang a timer on
            self._worker.stop(timeout=self.QUIT_GRACE_SECONDS)
            rumps.quit_application()

    def _on_quit_tick(self, _timer: Any) -> None:
        """Poll the worker after a Quit; leave the loop when it is gone."""
        try:
            if self._worker.alive and time.monotonic() < self._quit_deadline:
                return
            if self._worker.alive:
                _log(
                    "worker did not finish within "
                    f"{self.QUIT_GRACE_SECONDS:.0f}s; quitting anyway "
                    "(a merged-but-unsaved rollup delta may be lost)"
                )
            try:
                self._quit_timer.stop()
            except Exception:  # pragma: no cover - defensive
                pass
            self._worker.stop(timeout=0.0)
        finally:
            rumps.quit_application()

    # -- Capacity self-restart (SPEC-CAPACITY 4.9) -------------------------

    def _attach_self_restart(self) -> None:
        """Hand the worker the restart route and the two facts ``__main__`` decided.
        What :meth:`run` does; apart so a test can prove the loop guard arrives."""
        self._worker.attach_self_restart(
            self.request_self_restart,
            refusal=self._self_restart_refusal,
            after_restart=self._self_restart_after_restart,
        )

    def configure_self_restart(self, *, refusal: str | None, after_restart: bool = False) -> None:
        """Say whether a cap trip may restart this process. Call before :meth:`run`.

        *refusal* ``None`` allows it; a string is the reason it never may,
        shown in the problem line such a trip raises instead. *after_restart*
        says the previous process already restarted itself for its cap, which
        holds this one's trip until it has been up for
        :data:`SELF_RESTART_MIN_UPTIME_SECONDS`. ``__main__`` decides both once
        at start (launchd's last exit code)."""
        self._self_restart_refusal = refusal
        self._self_restart_after_restart = bool(after_restart)

    def request_self_restart(self) -> None:
        """Quit through the normal path, then exit with status 75. Any thread.

        Called by the worker when a published capacity snapshot says the panel
        is over its own memory cap. It runs :meth:`shutdown` on the main thread
        with the status to leave with, so the worker stops and flushes exactly
        as it does for a Quit; ``__main__`` turns the mark into the exit status
        once AppKit is terminating (see ``_exit_status_on_quit``). The mark is
        set on the main thread, inside that shutdown: if the hand-off fails, no
        later Quit inherits a 75."""

        def restart() -> None:
            self.shutdown(exit_status=SELF_RESTART_EXIT_STATUS)

        try:
            self._main_dispatch(restart)
        except Exception as exc:  # no main loop to hand it to
            _log(f"capacity: could not schedule the restart: {_short_failure(exc)}")

    def exit_status(self) -> int | None:
        """The status this process must exit with, or ``None`` for an ordinary quit."""
        return self._exit_status

    def kickoff(self) -> None:
        """Queue the first account read and cost scan on the worker thread.

        :meth:`run` already starts the worker with both jobs due, so this is
        belt-and-braces for an explicit ``__main__``: it makes the first pass
        queued work rather than a schedule the loop happens to notice, and it is
        what starts the first-run index off the AppKit thread before the menu is
        ever painted (SPEC 3.2 "First run"). Safe before or after
        :meth:`run`; the queue is drained as soon as the thread exists.
        """
        self._worker.submit(_CMD_REFRESH, None)

    def trigger_external_wake(self, scopes: Iterable[str] | str = ("all",)) -> None:
        """Enqueue a live external wake from ``__main__``'s :class:`WakeSignalListener`.

        Thread-safe and non-blocking: submits :data:`_CMD_EXTERNAL_WAKE` to the
        worker queue so ``bswap`` CLI/TUI changes reflect in the menu bar in
        ``<250 ms`` without polling.
        """
        if isinstance(scopes, str):
            raw_items: Iterable[Any] = (scopes,)
        else:
            raw_items = scopes
        cleaned = tuple(
            sorted(
                {
                    str(item).strip().lower()
                    for item in raw_items
                    if isinstance(item, str) and str(item).strip()
                }
            )
        )
        self._worker.submit(_CMD_EXTERNAL_WAKE, cleaned or ("all",))

    # -- thread hand-off ---------------------------------------------------

    def _schedule_main_repaint(self, *, default_mode_only: bool = False) -> None:
        """Dispatch a coalesced main-thread repaint without waiting for the 1 s timer."""
        def _run_on_main() -> None:
            with self._lock:
                self._fast_repaint_pending = False
            if not getattr(self, "_running", False):
                return
            if self._is_menu_tracking():
                # Menu tracking is active; re-queue on default run-loop mode so
                # the rebuild runs the moment cancelTracking() returns. Meanwhile the
                # open menu's live submenus take the newest snapshot (SPEC-CAPACITY 19.3).
                _live_fill_submenus(self._status_nsmenu(), self.snapshot())
                if not default_mode_only:
                    with self._lock:
                        self._fast_repaint_pending = True
                    self._schedule_main_repaint(default_mode_only=True)
                return
            self._on_sync_tick(None)

        try:
            if default_mode_only:
                from Foundation import NSDefaultRunLoopMode, NSRunLoop

                run_loop = NSRunLoop.mainRunLoop()
                if hasattr(run_loop, "performInModes_block_"):
                    run_loop.performInModes_block_([NSDefaultRunLoopMode], _run_on_main)
                    return
            from Foundation import NSOperationQueue

            NSOperationQueue.mainQueue().addOperationWithBlock_(_run_on_main)
        except Exception:
            with self._lock:
                self._fast_repaint_pending = False

    def _publish(self, snapshot: UiSnapshot) -> None:
        """Called on the worker thread. Stores, flags, and coalesces a fast main-thread repaint."""
        schedule_fast = False
        with self._lock:
            self._snapshot = snapshot
            self._dirty = True
            if getattr(self, "_running", False) and not getattr(self, "_fast_repaint_pending", False):
                self._fast_repaint_pending = True
                schedule_fast = True
        if schedule_fast:
            self._schedule_main_repaint()

    def snapshot(self) -> UiSnapshot:
        """Current snapshot (main thread reads, worker writes, under a lock)."""
        with self._lock:
            return self._snapshot

    @property
    def extra_sources(self) -> tuple[Any, ...]:
        """The non-Claude transcript sources the worker is driving.

        Read-only, for diagnostics (``--dry-run``). The tuple itself is safe to
        read from any thread; calling into a source is **not** - only
        :meth:`TranscriptSource.available` is documented cheap and non-throwing,
        and that is all a diagnostic should touch.
        """
        return self._worker.extra_sources

    @staticmethod
    def _is_menu_tracking() -> bool:
        try:
            from Foundation import NSEventTrackingRunLoopMode, NSRunLoop

            return str(NSRunLoop.currentRunLoop().currentMode() or "") == str(NSEventTrackingRunLoopMode)
        except Exception:
            return False

    def _on_sync_tick(self, _timer: Any) -> None:
        """Main-thread repaint tick: cheap when nothing changed.

        Wrapped end to end - an exception escaping a ``rumps.Timer`` callback
        would take the tick (and with it every future repaint) down.
        """
        try:
            self._supervise_worker()
            # The worker's desktop hand-offs, performed HERE because this is
            # the AppKit thread and NSWorkspace is AppKit (see _DESKTOP_REVEAL).
            self._drain_desktop_handoffs()
            if self._is_menu_tracking():
                # Never call menu.clear() while NSMenu is actively tracking a hover/click;
                # keep `_dirty` set so the menu rebuilds the instant tracking ends.
                return
            with self._lock:
                dirty, self._dirty = self._dirty, False
                snapshot = self._snapshot
            if dirty:
                self.rebuild_menu(snapshot)
            self._check_title_fits()
        except Exception as exc:  # pragma: no cover - defensive
            _log(f"repaint failed: {_describe(exc)}")

    def _uncompacted_title_len(self) -> int:
        saved_c, saved_i = self._auto_compact, getattr(self, "_auto_icon_only", False)
        try:
            self._auto_compact = False
            self._auto_icon_only = False
            return len(self.render_title())
        finally:
            self._auto_compact = saved_c
            self._auto_icon_only = saved_i

    def _check_title_fits(self, hidden: Callable[[], bool | None] | None = None) -> bool:
        """Two-tier notch fallback (full -> compact -> icon-only) with non-oscillating recovery.

        Two hidden readings :data:`TITLE_FIT_CHECK_SECONDS` apart switch this
        run to the compact title; if the compact title is still hidden after a
        15 s settling window, two further hidden readings escalate to icon-only.
        On live WindowServer checks, recovers back to the full title after >=60 s
        only if other status items closed or our uncompacted title shrank.
        """
        settings = self.snapshot().settings
        if str(settings.get("title_view", "")) == "icon_only":
            return False
        user_compact = bool(settings.get("title_compact", False)) or (
            str(settings.get("title_view", "")) == "compact"
        )
        now = time.monotonic()
        live_probe = hidden is None
        win_num: int | None = None
        win_obj: Any = None
        if live_probe:
            if now - self._title_fit_checked_at < TITLE_FIT_CHECK_SECONDS:
                return False
            # Stamped here, before the icon-only and compact early returns below (SPEC-CAPACITY
            # 19.5): each pass past the gate reads the status item's window, and on those two
            # paths it then returned unstamped, so every tick measured again.
            self._title_fit_checked_at = now
            try:
                item = getattr(getattr(self, "_nsapp", None), "nsstatusitem", None)
                btn = item.button() if item is not None and render._responds(item, "button") else None
                win_obj = btn.window() if btn is not None and render._responds(btn, "window") else None
                if win_obj is not None and render._responds(win_obj, "windowNumber"):
                    win_num = int(win_obj.windowNumber())
            except Exception:
                win_num = None
                win_obj = None
            if (self._auto_compact or getattr(self, "_auto_icon_only", False)) and (
                now - getattr(self, "_auto_compact_since", 0.0) >= 60.0
            ):
                others_now = (
                    menubar.onscreen_other_count(win_num, win=win_obj)
                    if win_obj is not None
                    else menubar.onscreen_other_count(win_num)
                )
                trig_others = getattr(self, "_compact_trigger_others", 0)
                trig_len = getattr(self, "_compact_trigger_title_len", 0)
                shrank = trig_len > 0 and self._uncompacted_title_len() <= trig_len - 4
                if (
                    trig_others > 0
                    and others_now is not None
                    and others_now < trig_others
                ) or shrank:
                    self._auto_compact = False
                    self._auto_icon_only = False
                    self._title_hidden_streak = 0
                    self._title_fit_checked_at = now
                    _log("title: menu bar gained room; restoring full title")
                    self.rebuild_menu()
                    return False
            hidden = lambda wn=win_num, wo=win_obj: menubar.own_window_hidden(wn, win=wo)

        if getattr(self, "_auto_icon_only", False):
            return False
        if self._auto_compact and (now - getattr(self, "_auto_compact_since", 0.0) < 15.0):
            return False

        self._title_fit_checked_at = now
        verdict = hidden()
        if verdict is None:
            return False
        self._title_hidden_streak = self._title_hidden_streak + 1 if verdict else 0
        if self._title_hidden_streak < 2:
            return False
        self._title_hidden_streak = 0
        if not self._auto_compact and not user_compact:
            self._compact_trigger_title_len = self._uncompacted_title_len()
            self._compact_trigger_others = (
                (
                    (
                        menubar.onscreen_other_count(win_num, win=win_obj)
                        if win_obj is not None
                        else menubar.onscreen_other_count(win_num)
                    )
                    or 0
                )
                if live_probe
                else 0
            )
            self._auto_compact = True
            self._auto_compact_since = now
            _log("title: status item hidden by a full menu bar; showing the compact title")
        else:
            if not self._auto_compact:
                self._compact_trigger_title_len = self._uncompacted_title_len()
                self._compact_trigger_others = (
                    (
                        (
                            menubar.onscreen_other_count(win_num, win=win_obj)
                            if win_obj is not None
                            else menubar.onscreen_other_count(win_num)
                        )
                        or 0
                    )
                    if live_probe
                    else 0
                )
            self._auto_icon_only = True
            self._auto_compact_since = now
            _log("title: compact title still hidden by a full menu bar; escalating to icon-only")
        self.rebuild_menu()
        return True

    def _desktop_handoff(self, action: str, path: Any) -> bool:
        """Perform ONE hand-off to the desktop. **AppKit thread.**

        The single place this process talks to ``NSWorkspace`` about a file the
        worker produced, and a **seam**: tests replace it on the instance and
        record what they were asked to do, which is how "the worker never calls
        AppKit" is asserted without patching a module function that the
        settings-reveal callbacks also use.

        Both branches honour ``CC_USAGE_WIDGET_NO_REVEAL`` inside the helpers
        themselves, so a test that forgets to install the seam still opens
        nothing.
        """
        if action in (_DESKTOP_OPEN, _DESKTOP_TERMINAL):
            # CX-5: a `.command` opened through NSWorkspace runs in Terminal -
            # the same `openURL:` behind the same CC_USAGE_WIDGET_NO_REVEAL guard.
            return _open_in_browser(path)
        if action == _DESKTOP_REVEAL_SESSION:
            # SPEC-CAPACITY 18.1: the log line names the session by its row name, never the folder.
            folder, name = path
            return _reveal_in_finder(folder, label=f"the folder of session {name}")
        return _reveal_in_finder(path)

    def _drain_desktop_handoffs(self) -> int:
        """Perform every hand-off the worker parked. Returns how many.

        Never raises: a Finder that refuses is a log line, not a dead repaint
        tick - and a dead repaint tick freezes every figure in the menu, which
        is a far worse outcome than an export the user has to find themselves.
        """
        done = 0
        for action, path in self._worker.take_desktop_requests():
            try:
                self._desktop_handoff(action, path)
            except Exception as exc:  # pragma: no cover - defensive
                _log(f"desktop hand-off failed: {_describe(exc)}")
            done += 1
        return done

    MAX_WORKER_RESTARTS = 5
    """Restarts attempted before the widget stops trying and just says so."""

    def _supervise_worker(self) -> None:
        """Restart the worker if it died, and say so in the menu.

        Nothing else notices a dead worker: it publishes nothing, so the icon
        keeps painting the last title with no ``!`` row and every figure freezes
        at its launch value. This is the only liveness check in the program
        (Rule 12: a skipped job must be visible, not silent).
        """
        if not self._running or self._quit_timer is not None:
            return
        if self._worker.alive:
            # A stretch of continuous health earns the restart budget back:
            # without this, 5 crashes spread over months exhaust the counter
            # and the 6th (unrelated) death would strand the app.
            if self._worker_restarts and self._worker_alive_since:
                if time.monotonic() - self._worker_alive_since > 3600.0:
                    _log(
                        f"worker healthy for 1h — resetting restart budget "
                        f"(was {self._worker_restarts}/{self.MAX_WORKER_RESTARTS})"
                    )
                    self._worker_restarts = 0
            if not self._worker_alive_since:
                self._worker_alive_since = time.monotonic()
            return
        self._worker_alive_since = 0.0
        if self._worker_restarts >= self.MAX_WORKER_RESTARTS:
            # Do NOT linger painting stale data forever: exit non-zero so
            # launchd's KeepAlive relaunches the whole process clean. The
            # previous behavior (silent return, menu stuck on "restarting
            # (5/5)") was invisible to both the operator and launchd.
            _log(
                "background worker died "
                f"{self.MAX_WORKER_RESTARTS} times — exiting for a clean "
                "launchd relaunch"
            )
            os._exit(1)
        self._worker_restarts += 1
        message = (
            f"background worker stopped — restarting "
            f"({self._worker_restarts}/{self.MAX_WORKER_RESTARTS})"
        )
        _log(message)
        marker = "background worker stopped"
        with self._lock:
            kept = tuple(
                text for text in self._snapshot.wiring_errors if marker not in text
            )
            self._snapshot = replace(self._snapshot, wiring_errors=kept + (message,))
            self._dirty = True
        self._worker.start()  # idempotent

    # -- title (SPEC 4.1) --------------------------------------------------

    def render_title(self, snapshot: UiSnapshot | None = None) -> str:
        """``"* podol 17% F3% $12/d"`` with each component toggleable.

        Falls back to the icon alone when every component is off or nothing has
        loaded yet, because a status item with an empty title is invisible and
        the user finds this widget by its glyph.
        """
        snapshot = snapshot or self.snapshot()
        # The text is the join of the tokens (design wave 2): the colour pass
        # reads the same tokens, so it can never change a character.
        text = render.join_title_tokens(self.title_tokens(snapshot))
        if text:
            return text
        # Every text component off: with a real NSImage on the status item the
        # right answer is NO text (an icon-only ~33pt item that fits a saturated
        # bar without evicting a neighbour — RCA 2026-08-17). The glyph fallback
        # only guards the case where the image could not be installed, because
        # an item with neither image nor title is zero-width and invisible.
        return "" if getattr(self, "_icon_image_set", False) else TITLE_ICON

    def title_tokens(
        self, snapshot: UiSnapshot | None = None
    ) -> list[list[tuple[str, str | None]]]:
        """The title as tokens of ``(text, colour kind)`` runs (design wave 2).

        :meth:`render_title` is ``render.join_title_tokens`` of this and
        nothing else, so the plain title — the VoiceOver label and the width
        the tests measure — is byte-for-byte what it was; the kinds only feed
        :meth:`_apply_title_attributes`. Kinds: alias/icon/cost ``None``; a
        percentage its :func:`render.severity`; a replacing note, ``C⚠``, the
        bare ``⚠`` and ``⚠N`` ``warn`` (``crit`` when the row's kind is crit);
        the engine verdict ``crit`` for all-exhausted, else ``warn``; a
        ``↺<duration>`` countdown and the fleet suffix ``dim``; ``↺now``
        ``good`` — the one green thing in the bar.
        """
        snapshot = snapshot or self.snapshot()
        settings = snapshot.settings
        view = str(settings.get("title_view", "standard") or "standard")
        if getattr(self, "_auto_icon_only", False) or view == "icon_only":
            return []
        if (
            settings.get("title_compact", False)
            or getattr(self, "_auto_compact", False)
            or view == "compact"
        ):
            return self._compact_tokens(snapshot)
        merge = bool(settings.get("title_merge_alerts", False))
        show_alias = bool(settings.get("title_show_alias", True))
        show_5h = bool(settings.get("title_show_five_hour_pct", True))
        show_7d = bool(settings.get("title_show_seven_day_pct", False))
        show_scoped = bool(settings.get("title_show_scoped_pct", True))
        show_codex = bool(settings.get("title_show_codex_pct", False))
        show_cost = bool(settings.get("title_show_cost", True))
        show_tokens = bool(settings.get("title_show_tokens", False))
        show_companion = bool(settings.get("title_show_companion", False))
        show_coins = bool(settings.get("title_show_coins", False))
        show_boss = bool(settings.get("title_show_boss", False))

        if view == "full":
            show_alias = True
            show_5h = True
            show_7d = True
            show_scoped = True
            show_codex = True
            show_cost = True
        elif view == "companion":
            show_companion = True
            show_alias = False
            show_5h = True
            show_7d = False
            show_scoped = False
            show_codex = False
            show_cost = False
            show_tokens = False
            show_coins = True
            show_boss = False
        elif view == "raid":
            show_boss = True
            show_companion = True
            show_alias = False
            show_5h = True
            show_7d = False
            show_scoped = False
            show_codex = False
            show_cost = False
            show_tokens = False
            show_coins = False
        elif view == "cost":
            show_alias = True
            show_5h = True
            show_7d = False
            show_scoped = False
            show_codex = False
            show_cost = True
            show_tokens = True
            show_companion = False
            show_coins = False
            show_boss = False

        comp = None
        if show_companion or show_coins or show_boss:
            try:
                from .belkins_game import companion_from_snapshot

                comp = companion_from_snapshot(snapshot)
            except Exception:
                comp = None

        parts: list[list[tuple[str, str | None]]] = []
        if settings.get("title_show_icon", True) and not getattr(self, "_icon_image_set", False):
            parts.append([(TITLE_ICON, None)])
        if show_companion and comp is not None:
            short_stage = comp.stage.name.split()[-1]
            parts.append([(f"Lv.{comp.level} {short_stage}", "accent")])
        if show_boss and comp is not None:
            parts.append([(f"{comp.boss.spec.icon}{int(round(comp.boss.hp_pct))}%", "crit")])
        active = snapshot.active
        notes = snapshot.account_notes
        if active is not None:
            if show_alias:
                parts.append([(_title_alias(_display_name(active)), None)])
            note = notes.get(active.slot)
            binding = _binding_window(active, _effective_autoswitch_models(snapshot))
            walled = (
                binding
                if binding is not None
                and binding[0] != "5h"
                and binding[1] >= self._title_threshold(snapshot)
                else None
            )
            if note:
                # A derived state replaces the figures (contract on
                # UiSnapshot.account_notes): "vlad ⚠ relogin", never "vlad 0%".
                parts.append(
                    [(_title_note(note, snapshot.account_note_kinds.get(active.slot, "")), "warn")]
                )
            elif walled is not None:
                # 2026-09-30: "37% … 7d96% 0/4" lit the 5-hour figure that does
                # not bind and dimmed the wall that does. At the wall the
                # binding window REPLACES the 5-hour figure, labelled and in
                # its own colour; _title_fleet then finds it in `base` and
                # leads with the count alone.
                label, pct_text = _binding_token(active, walled)
                parts.append([(label, None), (pct_text, render.severity(walled[1]))])
            else:
                if show_5h and active.five_hour_pct is not None:
                    parts.append(
                        [(_title_pct(active.five_hour_pct), render.severity(active.five_hour_pct))]
                    )
                elif show_5h and not show_7d and binding is not None and binding[0] == "7d":
                    label, pct_text = _binding_token(active, binding)
                    parts.append([(label, None), (pct_text, render.severity(binding[1]))])
                if show_7d and active.seven_day_pct is not None:
                    parts.append(
                        [("7d", None), (_title_pct(active.seven_day_pct), render.severity(active.seven_day_pct))]
                    )
                if show_scoped:
                    window = active.primary_scoped_window
                    if window is not None:
                        name, pct = window
                        parts.append(
                            [(f"{active.scoped_abbrev(name)}{_title_pct(pct)}", render.severity(pct))]
                        )
        if show_codex:
            codex = self._title_vendor_tokens(snapshot, merge=merge)
            if codex:
                parts.append(codex)
        if show_cost and settings.get("cost_tracking_enabled", True):
            cost_part = self._title_cost(snapshot)
            if cost_part:
                parts.append([(cost_part, None)])
        if (
            show_tokens
            and snapshot.cost is not None
            and not snapshot.cost.is_partial
            and snapshot.cost.today.total_tokens > 0
        ):
            parts.append([(format_tokens(snapshot.cost.today.total_tokens), "accent")])
        if show_coins and comp is not None:
            coins_val = int(comp.coins_available)
            coins_str = (
                f"{coins_val / 1000.0:.1f}K"
                if coins_val >= 10_000
                else f"{coins_val:,}"
            )
            parts.append([(f"🪙{coins_str}", "warn")])
        # Standing problems always reach the bar, whatever the toggles say:
        # the engine's verdict first, else a bare "⚠" when a slot other than
        # the active one needs the operator (its note is in the menu).
        #
        # A Codex account that is NOT the active login joins that same bare
        # "⚠" rather than adding a second one (SPEC-CODEX 6): the glyph means
        # "something in the menu needs you", and two of them would say nothing
        # the first did not. The active Codex account is deliberately not
        # counted here - it has its own "C⚠" component above, which names the
        # vendor instead of leaving the user to hunt.
        #
        # `title_merge_alerts` (design wave 2) folds "C⚠" and the bare "⚠"
        # into ONE "⚠N" whose N is the Needs attention row count, so the bar
        # and the menu say the same number. The engine verdict is never merged.
        alert_kind = self._title_alert_kind(snapshot)
        verdict = (
            [(_title_alert(alert_kind), "crit" if alert_kind == ALERT_ALL_EXHAUSTED else "warn")]
            if alert_kind is not None
            else None
        )
        # Capacity counts too (SPEC-CAPACITY 17.3), only while it is on and its reading current:
        # nothing on a calm Mac, so every default title stays byte for byte.
        mac_count, mac_crit = self._capacity_attention(snapshot)
        if merge:
            needs = needs_attention_rows(snapshot)
            if needs or mac_count:
                crit = mac_crit or any(
                    vendor == "codex" and getattr(row, "attention_kind", "") == "crit"
                    for vendor, row in needs
                )
                parts.append([(f"⚠{len(needs) + mac_count}", "crit" if crit else "warn")])
            if verdict is not None:
                parts.append(verdict)
        elif verdict is not None:
            parts.append(verdict)
        else:
            others = [
                row
                for row in self._visible_quota_rows(snapshot)
                if not row.is_active and _quota_alarm(row)
            ]
            if others or mac_count or any(slot != getattr(active, "slot", None) for slot in notes):
                crit = mac_crit or any(getattr(row, "attention_kind", "") == "crit" for row in others)
                parts.append([("⚠", "crit" if crit else "warn")])
        # Last, and only when the active room is full: "is there another room,
        # and when does one open" is the only question left at that point, and
        # answering it at the wall saves opening the menu (2026-09-01: a title
        # reading "main 100% ⛔ exhausted" told the operator nothing about the
        # other three accounts or the 00:00 reset).
        #
        # `parts` first: this is a SUFFIX, not a title. With every text
        # component off the item is deliberately icon-only (RCA 2026-08-17),
        # and a naked "1/2 · next 00:00" with no alias and no glyph is
        # unreadable at the wall — it would defeat that path rather than
        # extend it. The alert block above is the one standing-problem
        # exception, and it is a glyph.
        if parts and settings.get("title_show_fleet", True):
            fleet = self._title_fleet(snapshot, base=render.join_title_tokens(parts))
            if fleet:
                # "0/N" is the one suffix that changes what the operator does
                # next (nowhere to switch), so it is not dimmed like the rest.
                room = _claude_room(snapshot)
                parts.append([(fleet, "warn" if room is not None and room[0] == 0 else "dim")])
        if settings.get("title_show_next_unlock", False):
            unlock_tok = self._title_next_unlock_token(snapshot)
            if unlock_tok:
                parts.append(unlock_tok)
        if settings.get("title_show_antigravity", False):
            agy_tok = self._title_antigravity_token(snapshot)
            if agy_tok:
                parts.append(agy_tok)
        cap_tok: list[tuple[str, str | None]] = []
        if settings.get("title_show_capacity", False):
            cap_tok = self._title_capacity_token(snapshot)
            if cap_tok:
                parts.append(cap_tok)
        if getattr(self, "_running", False) and len(render.join_title_tokens(parts)) > 16:
            slim: list[list[tuple[str, str | None]]] = []
            for idx, group in enumerate(parts):
                if group is cap_tok:
                    # SPEC-CAPACITY 13.6: the slimming never rewrites or drops it.
                    slim.append(group)
                    continue
                if len(group) == 1:
                    txt, knd = group[0]
                    if knd is None and txt.endswith("/d") and txt.startswith("$"):
                        slim.append([(txt[:-2], knd)])
                        continue
                    if knd == "accent" and txt.startswith("Lv.") and " " in txt:
                        slim.append([(txt.split(" ", 1)[0].replace("Lv.", "Lv"), knd)])
                        continue
                    if knd is None and idx <= 2 and len(txt) > 4 and not txt.startswith("$"):
                        slim.append([(txt[:4].rstrip("…"), knd)])
                        continue
                slim.append(group)
            if len(slim) > 2 and len(render.join_title_tokens(slim)) > 18:
                # Never strip `⚠` / `⚠N` standing-problem badges; drop the optional `$cost` chip instead.
                slim = [
                    grp
                    for grp in slim
                    if not (len(grp) == 1 and grp[0][1] is None and grp[0][0].startswith("$"))
                ]
            parts = slim
        return parts

    def _compact_title(self, snapshot: UiSnapshot) -> str:
        """``"V·C 100/100"`` — the narrow-bar title (roadmap item 16).

        A different title, not another component: with ``title_compact`` on,
        every ``title_show_*`` toggle is ignored, because none of those
        components is rendered. What survives the cut is the pair of figures
        the operator actually acts on — how much of the active Claude account's
        5-hour window is gone, and how much of the active Codex account's week
        — under the initials that say whose they are
        (:func:`render.compact_title`).

        The honesty rules do not get compacted with the text. A standing note
        on either row REPLACES that row's number with ``⚠`` rather than
        showing a percentage the account can no longer support (SPEC 4.3, the
        same rule as :func:`_title_note`); the engine's standing verdict keeps
        its glyph, which is the one exception the full title makes too; and an
        unreported window contributes nothing at all rather than a zero. With
        neither figure the item falls back exactly as the full title does — an
        icon-only status item, or the glyph when no image could be installed.

        Width: :data:`render.COMPACT_TITLE_MAX` for the figures, plus the
        standing-problem glyph, which is deliberately outside the budget for
        the same reason it is exempt from the toggles.

        One toggle does reach it: ``title_show_capacity`` (SPEC-CAPACITY 13.6).
        A person who keeps the compact title and switches the figure on must
        see it, so the same token as the full title's (``+N`` in the machine
        half's tone, ``mem!`` when memory is critical, nothing while the machine
        half is unknown or not current) is the last group, after one space. The
        budget grows by exactly that token and its space; with the switch off
        the title is byte for byte what it was.
        """
        title = render.join_title_tokens(self._compact_tokens(snapshot))
        if title:
            return title
        return "" if getattr(self, "_icon_image_set", False) else TITLE_ICON

    def _compact_tokens(self, snapshot: UiSnapshot) -> list[list[tuple[str, str | None]]]:
        """:meth:`_compact_title` as colour tokens; joined, exactly its text.

        ``render.compact_title`` spelled out run by run: the initials, then the
        figures joined by ``/`` — plus, under the ``↺now`` condition, a green
        ``↺`` after the figures and before the alert glyph (design wave 2).
        """
        figures: list[tuple[str, str, str | None]] = []
        active = snapshot.active
        if active is not None:
            # The alias's initial here, unlike `_title_vendor_pct`'s vendor
            # initial: on the Claude side the alias IS what the operator
            # switches between, and it is the only per-account identity the
            # compact title has room for.
            initial = _display_name(active)[:1].upper()
            note = snapshot.account_notes.get(active.slot)
            if note:
                figures.append((initial, COMPACT_ATTENTION, "warn"))
            elif active.five_hour_pct is not None:
                figures.append(
                    (initial, _compact_pct(active.five_hour_pct), render.severity(active.five_hour_pct))
                )
            else:
                binding = _binding_window(
                    active, _effective_autoswitch_models(snapshot)
                ) or _binding_window(active, ("all",))
                if binding is not None:
                    figures.append(
                        (initial, _compact_pct(binding[1]), render.severity(binding[1]))
                    )
        identified = self._active_quota_row(snapshot)
        row = identified or self._transcript_quota_row(snapshot)
        credit = False
        if row is not None:
            initial = vendor_label(row.vendor)[:1].upper()
            if _quota_alarm(row):
                kind = "crit" if getattr(row, "attention_kind", "") == "crit" else "warn"
                figures.append((initial, COMPACT_ATTENTION, kind))
            elif row.seven_day_pct is not None:
                figures.append(
                    (initial, _compact_pct(row.seven_day_pct), render.severity(row.seven_day_pct))
                )
                if identified is not None and self._credit_usable(snapshot, row):
                    expired = "seven_day" in (getattr(row, "expired_windows", ()) or ())
                    credit = (
                        self._title_reset(row, expired=expired, credit=True)
                        == render.TITLE_RESET_NOW
                    )
        pairs = [(initial, figure, kind) for initial, figure, kind in figures if initial and figure]
        tokens: list[list[tuple[str, str | None]]] = []
        if pairs:
            if snapshot.settings.get("title_show_alias", True):
                tokens.append(
                    [(render.COMPACT_TITLE_SEPARATOR.join(initial for initial, _f, _k in pairs), None)]
                )
            values: list[tuple[str, str | None]] = []
            for index, (_initial, figure, kind) in enumerate(pairs):
                if index:
                    values.append(("/", None))
                values.append((figure, kind))
            if credit:
                values.append((render.TITLE_RESET_GLYPH, "good"))
            tokens.append(values)
        alert_kind = self._title_alert_kind(snapshot)
        if alert_kind is not None:
            # The glyph only - `_title_alert` also carries a word, which is
            # wider than everything else in this title put together.
            glyph = _title_alert(alert_kind).split(" ", 1)[0]
            tokens.append([(glyph, "crit" if alert_kind == ALERT_ALL_EXHAUSTED else "warn")])
        if snapshot.settings.get("title_show_capacity", False):
            # The one title_show_* switch the compact title honours (SPEC-CAPACITY 13.6):
            # the very token the full title appends, last, so nothing before it moves.
            cap_tok = self._title_capacity_token(snapshot)
            if cap_tok:
                tokens.append(cap_tok)
        return tokens

    @staticmethod
    def _credit_usable(snapshot: UiSnapshot, row: AccountRow) -> bool:
        """``title_show_reset_credit`` on and *row* reports a usable reset credit.

        ``None`` is unknown and counts as none (never invented as a credit)."""
        if not snapshot.settings.get(
            "title_show_reset_credit", SETTINGS_DEFAULTS["title_show_reset_credit"]
        ):
            return False
        return (getattr(row, "reset_credits_usable", None) or 0) > 0

    def _title_next_unlock_token(
        self, snapshot: UiSnapshot
    ) -> list[tuple[str, str | None]]:
        """Compact ``🔓3h`` / ``🔓45m`` token when a capped Claude Fable or Codex
        seat unlocks within 24 hours (opt-in via ``title_show_next_unlock``).

        Zero I/O, lazy-imports ``cc_usage_widget.resets`` with a safe fallback,
        and never runs when the setting is at its default ``False``.
        """
        try:
            from . import resets as _resets_mod
        except Exception:
            return []
        builder = getattr(_resets_mod, "build_fleet_reset_radar", None)
        if not callable(builder):
            return []
        try:
            radar_kwargs: dict[str, Any] = {
                "account_notes": snapshot.account_notes,
                "now": self._now(),
                "fable_guard": bool(snapshot.settings.get("belkins_fable_guard", True)),
            }
            try:
                sig = inspect.signature(builder)
                if "antigravity" in sig.parameters or any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
                ):
                    radar_kwargs["antigravity"] = snapshot.antigravity
            except (TypeError, ValueError):
                pass
            radar = builder(
                snapshot.accounts,
                self._visible_quota_rows(snapshot),
                **radar_kwargs,
            )
        except Exception:
            return []
        if radar is None:
            return []
        candidates: list[Any] = []
        cap = getattr(radar, "capacity", None)
        if cap is not None:
            for ev in (
                getattr(cap, "claude_next_unlock", None),
                getattr(cap, "codex_next_unlock", None),
            ):
                if ev is not None:
                    candidates.append(ev)
        if not candidates:
            for ev in getattr(radar, "unlocks", ()) or ():
                if getattr(ev, "disabled", False) or getattr(ev, "no_fable", False):
                    continue
                candidates.append(ev)
        valid: list[tuple[float, Any]] = []
        for ev in candidates:
            raw_secs = getattr(ev, "seconds_until", None)
            if raw_secs is None or isinstance(raw_secs, bool):
                continue
            try:
                secs = float(raw_secs)
            except (TypeError, ValueError):
                continue
            if math.isfinite(secs) and 0.0 <= secs <= 86_400.0:
                valid.append((secs, ev))
        if not valid:
            return []
        secs, _soonest = min(valid, key=lambda pair: pair[0])
        if secs < 60.0:
            short = "<1m"
        elif secs < 3_600.0:
            mins = max(1, int(round(secs / 60.0)))
            short = "1h" if mins >= 60 else f"{mins}m"
        else:
            hrs = max(1, int(round(secs / 3_600.0)))
            short = f"{hrs}h"
        kind = "good" if secs <= 3_600.0 else "dim"
        return [(f"🔓{short}", kind)]

    @staticmethod
    def _title_capacity_token(snapshot: UiSnapshot) -> list[tuple[str, str | None]]:
        """``+4`` / ``mem!``: the control room's machine figure (SPEC-CAPACITY 13.6).

        Read from the published room alone (no clock on this thread): nothing at
        all unless :func:`control.machine_current` says the machine half was read
        and is young, because a figure that cannot be vouched for must not stand
        in the bar. ``mem!`` in the critical state, where no number means anything.
        The tone is :func:`control.figure_tone`, the machine half's (review C14):
        ``warn`` for tight, ``crit`` for no, and no tone draws as the quiet ``dim``
        the figure has always had. A full account never paints ``+4`` red: quota
        keeps its own ``0/M`` suffix."""
        from . import control

        room = getattr(snapshot, "control", None)
        if not control.machine_current(room):
            return []
        start = room.start
        if "memory_critical" in start.reasons:
            return [("mem!", "crit")]
        if start.number is None:
            return []
        return [(f"+{int(start.number)}", control.figure_tone(start) or "dim")]

    @staticmethod
    def _title_antigravity_token(
        snapshot: UiSnapshot,
    ) -> list[tuple[str, str | None]]:
        """Compact ``✦G4`` / ``✦G4!`` chip (opt-in via ``title_show_antigravity``).

        Never emitted when ``antigravity_enabled`` is ``False``, when no
        Antigravity snapshot is present, or when ``probe_mode == "disabled"``.
        """
        if not bool(snapshot.settings.get("antigravity_enabled", True)):
            return []
        agy = getattr(snapshot, "antigravity", None)
        if agy is None:
            return []
        if str(getattr(agy, "probe_mode", "") or "").lower() == "disabled":
            return []
        health = getattr(agy, "service_health", None)
        h_status = str(getattr(health, "status", "") or "").lower()
        is_outage = h_status == "outage"
        is_degraded_health = h_status == "degraded"
        api_status = getattr(agy, "api_http_status", None)
        api_bad = api_status in (401, 403, 429) or (
            isinstance(api_status, int) and api_status >= 500
        )
        models = tuple(getattr(agy, "models", ()) or ())
        g4_models = [m for m in models if getattr(m, "family", "") == "gemini-4"]
        check_models = g4_models or list(models)
        any_capped = any(getattr(m, "status", "") == "capped" for m in check_models)
        any_degraded_model = any(getattr(m, "status", "") == "degraded" for m in check_models)
        buckets = tuple(getattr(agy, "quota_buckets", ()) or ())
        any_bucket_capped = any(
            bool(getattr(b, "disabled", False))
            or (getattr(b, "used_pct", None) is not None and float(b.used_pct) >= 100.0)
            for b in buckets
        )
        if (
            is_outage
            or is_degraded_health
            or api_bad
            or any_capped
            or any_degraded_model
            or any_bucket_capped
        ):
            kind = "crit" if (is_outage or any_capped or any_bucket_capped) else "warn"
            return [("✦G4!", kind)]
        return [("✦G4", "accent")]

    @staticmethod
    def _title_threshold(snapshot: UiSnapshot) -> float:
        """claude-swap's threshold, or its documented default when unread."""
        threshold = snapshot.autoswitch_threshold
        return _TITLE_FLEET_THRESHOLD_DEFAULT if threshold is None else threshold

    def _capacity_attention(self, snapshot: UiSnapshot) -> tuple[int, bool]:
        """``(count, crit)``: what Capacity adds to the title's attention badge (SPEC-CAPACITY
        17.3), only while Capacity is on and its reading is current: one for a critical state,
        one when a runaway is listed, one when the panel's own self check is over its cap.
        ``crit`` while the state is critical. ``(0, False)`` otherwise, so a calm Mac and a
        Capacity that is off add nothing."""
        from . import control
        from .capacity import STATE_CRITICAL

        settings = snapshot.settings or {}
        cap = getattr(snapshot, "capacity", None)
        if cap is None or not bool(settings.get("capacity_enabled", True)):
            return 0, False
        worker = getattr(self, "_worker", None)
        read_at = getattr(worker, "_capacity_read_at", None)
        pace = getattr(worker, "_capacity_interval", None)
        try:
            interval = float(pace(settings)) if callable(pace) else float(settings.get("capacity_interval_seconds", 10))
        except (TypeError, ValueError):
            interval = 10.0
        if not control.capacity_is_current(cap, now=time.time(), interval=interval, read_at=read_at):
            return 0, False
        critical = str(getattr(cap, "state", "") or "") == STATE_CRITICAL
        count = int(critical) + int(bool(getattr(cap, "runaways", ()) or ())) + int(bool(getattr(cap, "self_over_cap", False)))
        return count, critical

    def _title_alert_kind(self, snapshot: UiSnapshot) -> str | None:
        """The standing verdict the title badges, or ``None`` (UX-6).

        Every verdict badges, except an external flip onto a slot that does
        not need the operator. With ~22 flips a day (2026-09-24) ``⚠ ext``
        sat on the bar most of the time, including after benign flips to a
        healthy slot, so it stopped meaning anything. It now badges only when
        the slot we were flipped ONTO carries a derived-usage note or its
        binding window (:func:`_binding_window`) is at or over the autoswitch
        threshold. With no active row to judge, it badges as before. The menu
        line and the Recent switches history are unaffected.

        A single ghost flip (``ALERT_GHOST_FLIP``, a config-only rewrite -
        swap-3 now labels most benign flips so; all six on 2026-09-24 were)
        follows the same rule. The standing login fight (3+ flips onto one
        slot in an hour, its line carrying ``accounts.LOGIN_FIGHT_MARK``)
        always badges: that is the operator's to fix.
        """
        if snapshot.alert is None:
            return None
        kind, line = snapshot.alert[0], str(snapshot.alert[1] or "")
        if kind == ALERT_GHOST_FLIP and "login fight:" in line:  # LOGIN_FIGHT_MARK
            return kind
        if kind not in (ALERT_EXTERNAL_SWITCH, ALERT_GHOST_FLIP):
            return kind
        active = snapshot.active
        if active is None or active.slot in snapshot.account_notes:
            return kind
        binding = _binding_window(active, _effective_autoswitch_models(snapshot))
        if binding is not None and binding[1] >= self._title_threshold(snapshot):
            return kind
        return None

    def _title_fleet(
        self,
        snapshot: UiSnapshot,
        *,
        base: str = "",
        now_minutes: int | None = None,
    ) -> str:
        """``"0/4 · next 00:00"`` — rooms with headroom, and when one opens.

        Shown only while there is a decision to make: the active account's
        BINDING window (:func:`_binding_window` — the one the engine decides
        on: max of 5h, 7d and the scoped windows ``autoswitch.models`` names)
        is at or over claude-swap's autoswitch threshold, or the engine's
        standing verdict is one of :data:`_TITLE_FLEET_ALERT_KINDS`. A healthy
        fleet renders nothing at all, so the SPEC 4.1 title is unchanged in
        the steady state. Until 2026-09-25 this read the 5-hour window alone:
        5h 7% / Fable 90% drew nothing while the engine was about to fail
        over, and that flip reached the operator unannounced.

        When the binding window is not the 5-hour one, the suffix is led by it,
        labelled (``F90%``, ``7d92%``), unless the title already shows that
        token — the operator must see WHICH wall is closing.

        Nothing here is derived beyond the rows' own numbers (SPEC 4.3):

        * ``M`` counts the switchable rows already in the snapshot — the same
          fact that makes a row clickable, so the count cannot promise a room
          the menu would refuse to switch to;
        * ``M`` leaves out a ``cswap disable``d slot (``AccountRow.disabled``,
          UX-2): the engine never picks it, so it is not a room;
        * ``N`` counts those whose 5-hour percentage is *known* and whose
          binding window is *trusted* and below the threshold. A row whose window the API did not report is
          not room, and neither is a row carrying an
          :attr:`UiSnapshot.account_notes` entry: that note REPLACES the
          slot's figures everywhere else in the title precisely because the
          stored pct is a last-good value that can be days old and read as
          healthy (2026-08-25: a quarantined account showed ``vlad 0%`` for 39
          hours). Counting one as a free room would advertise a dead login as
          the way out, at the moment the operator is deciding whether to keep
          working. A noted slot stays in ``M``: it exists, it just is not room;
        * ``next`` is one row's BINDING-window reset string reprinted
          VERBATIM — claude-swap already rendered it in local time. Ordering
          uses a clock-only reading of that string; a row whose reset is not a
          plain ``HH:MM`` (a next-day ``"Aug 24 14:50"``) is not a candidate,
          and when none is, the ``next`` half is simply omitted. Noted slots
          are excluded here too — the same untrusted read produced the reset.

        Limits this suffix does NOT show, recorded instead of implied:

        * **Age.** Non-active slots are served from claude-swap's store
          without a fetch while the engine is running, so an ``N`` can be
          built from reads well past ``STALE_USAGE_SECONDS``. A stale-HIGH
          percentage errs safe (it under-counts room); a stale-LOW one
          over-counts, which is exactly what a rival actor burning a slot the
          widget last read as free looks like. There is no room for an age in
          a menu-bar suffix and dropping stale rows would usually zero the
          count outright, so the menu — which does print ``<n>m old`` per row
          (SPEC 4.3) — stays the place to check freshness.
        * **Enablement** (flagged 2026-09-01) is no longer one of them: since
          2026-09-25 ``AccountRow.disabled`` keeps a ``cswap disable``d slot
          out of both numbers.

        ``base`` is the title rendered so far, and ``now_minutes`` (minutes
        since local midnight) exists for tests; both default to the live case.
        """
        active = snapshot.active
        threshold = self._title_threshold(snapshot)
        models = _effective_autoswitch_models(snapshot)
        binding = _binding_window(active, models)
        at_limit = binding is not None and binding[1] >= threshold
        alert_kind = snapshot.alert[0] if snapshot.alert is not None else ""
        # A fleet-wide Fable fallback is itself a standing condition worth the
        # width: the count (by 5h/7d room) says how much rotation is left.
        if (
            not at_limit
            and alert_kind not in _TITLE_FLEET_ALERT_KINDS
            and not _fable_fallback_active(snapshot)
        ):
            return ""

        rows = [
            row
            for row in snapshot.accounts
            if row.switchable and not getattr(row, "disabled", False)
        ]
        counts = _claude_room(snapshot)
        if not rows or counts is None:
            return ""
        count = f"{counts[0]}/{counts[1]}"
        # The binding window, labelled, when it is not the 5-hour one.
        lead = ""
        if at_limit and binding is not None and binding[0] != "5h" and active is not None:
            token = "".join(_binding_token(active, binding))
            if token not in base.split():
                lead = token

        if now_minutes is None:
            local = time.localtime()
            now_minutes = local.tm_hour * 60 + local.tm_min
        # One loop with the control room's sentence (review S4): noted slots, dated
        # resets and rows under the threshold are no candidates there either.
        soonest = _soonest_full_reset(snapshot, now_minutes)
        tail = f" · next {soonest}" if soonest is not None else ""

        # Whatever the rest of the title overshoots the budget by is taken out
        # of this suffix, longest part first: the count is the decision, the
        # time is the detail. Charged against the tail's NOMINAL width, not
        # `len(tail)` — otherwise a title with no usable reset drops its count
        # at an overshoot the same title with a reset survives.
        # The binding label is charged first; if the title cannot afford it
        # the suffix falls back to exactly the unlabelled shedding rule.
        if lead:
            over = len(base) + len(lead) + 1 - _TITLE_FLEET_BASE_BUDGET
            if over <= 0:
                return f"{lead} {count}{tail}"
            if over <= _TITLE_FLEET_TAIL_BUDGET:
                return f"{lead} {count}"
        over = len(base) - _TITLE_FLEET_BASE_BUDGET
        if over <= 0:
            return count + tail
        if over <= _TITLE_FLEET_TAIL_BUDGET:
            return count
        return ""

    @staticmethod
    def _clock_minutes(clock: str | None) -> int | None:
        """``"00:20"`` -> ``20``; anything else -> ``None`` (not a candidate).

        Deliberately strict. claude-swap renders a reset that is not today as
        ``"Aug 24 14:50"``, and a 5-hour window that far out is not the "next
        room" the title is advertising; guessing a date here would be exactly
        the kind of invented figure SPEC 4.3 forbids.
        """
        text = (clock or "").strip()
        if len(text) not in (4, 5) or ":" not in text:
            return None
        hour, _, minute = text.partition(":")
        if not (hour.isdigit() and minute.isdigit() and len(minute) == 2):
            return None
        hours, minutes = int(hour), int(minute)
        if hours > 23 or minutes > 59:
            return None
        return hours * 60 + minutes

    def _title_vendor_pct(self, snapshot: UiSnapshot, *, merge: bool = False) -> str:
        """``"C12%"`` — the ACTIVE Codex account's window in the menu bar.

        Off by default (``title_show_codex_pct``): the title is already five
        components wide and the menu bar is finite. The menu's Codex section is
        **not** gated on this setting.

        **Which row** (SPEC-CODEX 6): the one with ``is_active``, meaning the
        login ``~/.codex`` currently holds — and no other. Four accounts are
        tracked, only one of them is being spent against right now, and the
        title has room for one figure: showing the first row, or the highest,
        or a sum would each be a number the user cannot act on.

        With no identified active row the transcript-derived row (slot
        :data:`CODEX_PSEUDO_ACCOUNT_SLOT`) stands in, because it describes the
        active login too — it is built from the rollouts the active login
        produced, which is the same reasoning
        :func:`~cc_usage_widget.contracts.merge_quota_rows` uses to let a live
        active row displace it. That covers three real states with one rule:
        nothing onboarded yet (today's widget, byte for byte), live quota
        switched off (the rollback switch), and an active login that is not in
        the registry — where the unidentified figure is the ONLY thing that can
        speak for the account being spent against. With neither row the
        component is simply absent; nothing invents a glyph to fill it.

        **What it shows.** A standing warn/crit verdict REPLACES the figure
        with ``C⚠`` — the same rule as ``_title_note`` on the Claude side; the
        menu carries the wording. A stale *live* reading shows nothing at all:
        a figure in the menu bar reads as current, and the honest answer to
        "how much is left" when the last fetch is six hours old is silence, not
        a stale number wearing an age note the bar has no room for. The
        transcript row is exempt from that rule and keeps its pre-SPEC-CODEX-6
        behaviour: its age is the corpus's own mtime, so hours of it are
        ordinary idle time rather than a failed read (the same reason its
        ``stale_after_seconds`` is 2 h and not 5 min). An expired *window*
        still shows its number but never the ``(!)`` — that marker means "you
        are capped NOW", which a window that has already ended cannot prove.
        """
        return render.join_title_tokens([self._title_vendor_tokens(snapshot, merge=merge)])

    def _title_vendor_tokens(
        self, snapshot: UiSnapshot, *, merge: bool = False
    ) -> list[tuple[str, str | None]]:
        """:meth:`_title_vendor_pct` as colour runs (design wave 2).

        *merge* (``title_merge_alerts``) drops the ``C⚠`` alarm form — the
        merged ``⚠N`` counts that row instead; a healthy figure still renders.
        """
        row = self._active_quota_row(snapshot)
        identified = row is not None
        if row is None:
            row = self._transcript_quota_row(snapshot)
        if row is None:
            return []
        # The VENDOR's initial, never the alias's. Before SPEC-CODEX 6 the only
        # quota row was aliased "Codex" and the two were the same letter by
        # accident; with per-account aliases they are not, and a title that
        # read "V19%" today and "G19%" after a `codex login` would be naming
        # something the bar cannot explain. The vendor is the constant, and the
        # menu is where the account is named.
        initial = vendor_label(row.vendor)[:1].upper()
        if _quota_alarm(row):
            if merge:
                return []
            kind = "crit" if getattr(row, "attention_kind", "") == "crit" else "warn"
            return [(f"{initial}⚠", kind)]
        if identified and row.usage_is_stale:
            return []
        windows = _quota_windows(row)
        if not windows:
            return []
        # The plan window (Codex's weekly ``primary``) is the figure that
        # answers "how much of my subscription have I used"; anything else
        # this row happens to report is a fallback, never a substitute.
        if row.seven_day_pct is not None:
            pct = row.seven_day_pct
            expired = "seven_day" in (getattr(row, "expired_windows", ()) or ())
        else:
            _label, pct, _note, expired = windows[0]
        text = format_pct(pct) if expired else _title_pct(pct)
        # ↺now only for the IDENTIFIED active login: the transcript row has no
        # identity, so a credit could not be said to belong to it.
        credit = identified and self._credit_usable(snapshot, row)
        suffix = self._title_reset(row, expired=expired, credit=credit)
        segs: list[tuple[str, str | None]] = [
            (initial, None),
            (text, "dim" if expired else render.severity(pct)),
        ]
        if suffix:
            segs.append((suffix, "good" if suffix == render.TITLE_RESET_NOW else "dim"))
        return segs

    def _title_reset(
        self, row: AccountRow, *, expired: bool, now: float | None = None, credit: bool = False
    ) -> str:
        """``"↺4d"`` on a CAPPED Codex row, else ``""`` (roadmap 4).

        At the wall the only question left is when the room reopens, and it is
        the one question the menu bar can answer in four characters —
        :data:`render.TITLE_RESET_SUFFIX_MAX`, which is the whole width
        budget this component was given. Below the wall it renders nothing: a
        countdown next to ``C19%`` is noise, and the menu already prints the
        reset clock on the row.

        "Capped" is read the way the rest of this file reads it — the ``crit``
        kind (``capped``, ``out of credits``) or a percentage that has reached
        100 — never the wording. An **expired** window is excluded on purpose:
        its reset is in the past, so the honest countdown is none at all, and
        `title_reset_suffix` returns "" for it anyway. A row whose source did
        not carry an epoch (claude-swap, the transcript-derived Codex row)
        leaves ``soonest_reset_at`` ``None`` and gets no suffix — which is what
        keeps a Codex-only machine's title byte-for-byte today's.

        With no *now* the clock is :meth:`_now`, the same seam every menu reset
        mark reads - so a test that pins it pins the title too, and the title
        and the menu can never disagree about whether a reset has passed.
        """
        if expired:
            return ""
        capped = getattr(row, "attention_kind", "") == "crit" or (
            row.seven_day_pct is not None and row.seven_day_pct >= 100.0
        )
        if not capped:
            return ""
        if credit:
            # Design wave 2: capped, and a reset credit could reopen it NOW —
            # the countdown is no longer the answer. *credit* is decided by the
            # caller (setting + usable counter); display only, nothing spends it.
            return render.TITLE_RESET_NOW
        return render.title_reset_suffix(
            getattr(row, "soonest_reset_at", None), self._now() if now is None else now
        )

    def _active_quota_row(self, snapshot: UiSnapshot) -> AccountRow | None:
        """The visible quota row for the login that is active right now."""
        for row in self._visible_quota_rows(snapshot):
            if row.is_active:
                return row
        return None

    def _transcript_quota_row(self, snapshot: UiSnapshot) -> AccountRow | None:
        """The log-derived Codex row, or ``None``.

        Identified by its slot, not by its alias or its position: the alias is
        user-facing text and the order is the registry's (SPEC-CODEX 6 gives
        live rows negative slots precisely so the three kinds of row can be
        told apart without matching on prose).
        """
        for row in self._visible_quota_rows(snapshot):
            if row.vendor != VENDOR_CLAUDE and row.slot == CODEX_PSEUDO_ACCOUNT_SLOT:
                return row
        return None

    def _title_cost(self, snapshot: UiSnapshot) -> str | None:
        """Today's notional cost, or ``$.../d`` while the index is partial.

        Never a partial figure: an in-progress total in the menu bar is the
        exact dishonesty SPEC 4.3 forbids.
        """
        if not self._worker.cost_available:
            return None
        cost = snapshot.cost
        if cost is None or cost.is_partial:
            return "$…/d"
        return _title_usd(cost.today.usd)

    # -- menu (SPEC 4.2) ---------------------------------------------------

    def rebuild_menu(self, snapshot: UiSnapshot | None = None) -> None:
        """Rebuild the whole menu from *snapshot*. Main thread only.

        ``menu_theme`` picks the layout (:meth:`_menu_layout`): one of the
        three native card themes (design 3; blocks from ``themes/`` then the
        common native tail), or the glance / classic text layouts (design wave
        2), which render byte for byte as before. Classic is also chosen
        automatically when there is nothing to summarise. A card theme that
        fails to build falls back to glance for that rebuild. Every builder
        is pure over the snapshot - no I/O on this thread (SPEC 2.3).
        """
        snapshot = snapshot or self.snapshot()
        self._sync_status_icon(snapshot)
        new_title = self.render_title(snapshot)
        if getattr(self, "_running", False) and new_title != getattr(self, "_last_rendered_title", None):
            self._last_rendered_title = new_title
            self._title_fit_checked_at = time.monotonic()
        self.title = new_title
        layout = self._menu_layout(snapshot)
        items = None
        if layout == "classic":
            items = self._rebuild_classic(snapshot)
        elif _themes is not None and layout in _themes.THEMES:
            items = self._rebuild_themed(snapshot, layout)
        if items is None:
            items = self._rebuild_glance(snapshot)
        shown = _menu_natives(self.menu.values())
        self.menu.clear()
        self.menu = _dedupe_titles(items)
        self._menu_layout_shown = layout
        self._install_menu_delegate()
        # rumps never forgets a MenuItem (review appkit-2). Release the menu
        # from the rebuild BEFORE the one just replaced - one rebuild of
        # grace, so a submenu still open from the old menu keeps working -
        # and every item this rebuild made but did not place in the menu.
        new = _menu_natives(self.menu.values())
        registry = _callback_registry()
        known = self.__dict__.get("_known_natives")
        orphans = [] if registry is None or known is None else [k for k in registry if k not in known]
        retiring = (self.__dict__.get("_retiring_menu") or []) + orphans
        self._retiring_menu = shown
        if retiring:
            _retire_natives(retiring, keep=new + shown)
        self._known_natives = set(new) | set(shown)
        # Last: rumps' title setter calls `setTitle_`, which wipes attributes.
        self._apply_title_attributes(snapshot)

    def _status_nsmenu(self) -> Any:
        """The status item's ``NSMenu`` (rumps keeps it as its menu's ``_menu``), or ``None``."""
        try:
            return getattr(self.menu, "_menu", None)
        except Exception:  # noqa: BLE001 - no menu yet
            return None

    def _install_menu_delegate(self) -> None:
        """Give the status menu a delegate once, kept on the app (``NSMenu`` holds its delegate
        weakly), and only when the menu has none: its opening is an opening of the page shown
        (SPEC-CAPACITY 19.3, :meth:`_on_menu_will_open`)."""
        menu = self._status_nsmenu()
        if menu is None or self.__dict__.get("_menu_delegate") is not None:
            return
        try:
            if menu.delegate() is not None:
                return
            delegate = _menu_delegate_class().alloc().init()
            delegate.on_open = self._on_menu_will_open
            menu.setDelegate_(delegate)
            self._menu_delegate = delegate
        except Exception as exc:  # noqa: BLE001 - no delegate: the page asks on its clicks only
            _log(f"menu delegate failed: {type(exc).__name__}")

    def _on_menu_will_open(self) -> None:
        """The status menu opens: the theme of the menu shown counts it (``themes.menu_opened``).
        Never raises into AppKit: a failure is one log line by type."""
        try:
            theme = self.__dict__.get("_menu_layout_shown")
            if _themes is not None and isinstance(theme, str):
                _themes.menu_opened(theme)
        except Exception as exc:  # noqa: BLE001
            _log(f"menu open hook failed: {type(exc).__name__}")

    def _now(self) -> float:
        """The wall clock the menu builders read — one seam, so a test can pin
        the reset marks (``↺ 14:50`` depends on what "today" is)."""
        return time.time()

    def _menu_layout(self, snapshot: UiSnapshot) -> str:
        """``"classic"``, ``"glance"`` or a card theme name for *snapshot*.

        Classic when the operator asked for it (``menu_theme == "classic"``,
        or the older ``menu_layout_classic`` switch, which still means classic
        on its own), OR when the snapshot has no Claude accounts and no LIVE
        Codex row: there is nothing to summarise, and this is what keeps the
        Codex-only features-off machine and the never-onboarded machine
        byte-for-byte (SPEC-CODEX 6 item 4, spec §5.4). A card theme without
        AppKit (or without the themes package) renders as glance.
        """
        theme = self._theme_choice(snapshot.settings)
        if theme == "classic":
            return "classic"
        if not snapshot.accounts and not self._live_quota_rows(snapshot):
            return "classic"
        if (
            _themes is not None
            and _card_base is not None
            and theme in _themes.THEMES
            and _card_base.available()
        ):
            return theme
        return "glance"

    @staticmethod
    def _theme_choice(settings: dict[str, Any]) -> str:
        """The theme the operator chose: ``menu_theme``, except that a true
        ``menu_layout_classic`` (the design-wave-2 rollback) means classic."""
        if settings.get("menu_layout_classic", SETTINGS_DEFAULTS["menu_layout_classic"]):
            return "classic"
        theme = settings.get("menu_theme", SETTINGS_DEFAULTS["menu_theme"])
        return theme if theme in SETTINGS_CHOICES["menu_theme"] else SETTINGS_DEFAULTS["menu_theme"]

    # -- card themes (design 3) ---------------------------------------------

    def _rebuild_themed(self, snapshot: UiSnapshot, theme: str) -> list[Any] | None:
        """The theme's blocks as view items, then the common native tail.

        ``None`` - and one log line per theme and failure type - when AppKit or
        the theme fails; the caller then renders glance for this rebuild, so a
        drawing bug can cost the cards but never the menu.
        """
        try:
            blocks = _themes.build_blocks(theme, snapshot, self._now(), self._theme_actions(snapshot))
            # A tab built only when it is shown gets its submenus as a rebuilt one does.
            _card_base.LAZY_SUBMENUS = _attach_block_submenus
            items: list[Any] = list(_card_base.menu_items_for(blocks))
            _attach_block_submenus(blocks, items)
        except Exception as exc:
            seen = self.__dict__.setdefault("_theme_failures", set())
            key = f"{theme}:{type(exc).__name__}"
            if key not in seen:
                seen.add(key)
                _log(f"menu theme {theme!r} failed, showing glance: {_describe(exc)}")
            return None
        tail = self._card_tail_items(snapshot)
        if items and tail:
            items.append(None)
        items.extend(tail)
        return items

    def _theme_actions(self, snapshot: UiSnapshot) -> Any:
        """:class:`themes.ThemeActions` bound to this app's (enqueueing) callbacks."""
        by_slot = {row.slot: row for row in snapshot.accounts}

        def switch_to(slot: int) -> None:
            # The slot NUMBER, never the alias: a row's alias falls back to its
            # email's local part, so two slots of one login (a personal and a
            # Team org) submit the same name and the click lands on the first.
            row = by_slot.get(slot)
            self._worker.submit(_CMD_SWITCH_TO, str(row.slot if row is not None else slot))

        def codex_login_for(row: AccountRow) -> Callable[[], None] | None:
            callback = self._codex_login_callback(row)
            if callback is None:
                return None
            return lambda: callback(None)

        def codex_login(row: AccountRow) -> bool:
            action = codex_login_for(row)
            if action is None:
                return False
            action()
            return True

        # The glance Needs attention's non-account lines, verbatim (engine
        # verdict, external-switch alert, switch note): the SAME slice, except
        # that an external-switch / ghost-flip alert is kept even while it is
        # the newest journal line - glance drops it then because its inline
        # Recent-switches line says it, and no card theme draws that line.
        extras = tuple(
            str(getattr(item, "title", ""))
            for item in self._alert_items(snapshot, inline_recent=False)[len(snapshot.account_notes):]
        )
        def switch_codex(target: str) -> None:
            if target:
                self._worker.submit(_CMD_SWITCH_CODEX, str(target))

        def toggle_slot_disabled(slot: int) -> None:
            live_rows = {r.slot: r for r in self.snapshot().accounts}
            row = live_rows.get(slot) or by_slot.get(slot)
            subcmd = "enable" if (row is not None and getattr(row, "disabled", False)) else "disable"
            if os.environ.get(_NO_REVEAL_ENV):
                self._worker.submit(_CMD_REFRESH, None)
                return

            def _run_toggle() -> None:
                bswap_bin = Path.home() / ".local" / "bin" / "bswap"
                cli = str(bswap_bin) if bswap_bin.is_file() else (shutil.which("bswap") or shutil.which("cswap") or "bswap")
                try:
                    spawn_run(
                        [cli, subcmd, str(slot)],
                        timeout=10.0,
                        check=False,
                    )
                except Exception:
                    pass
                self._worker.submit(_CMD_REFRESH, None)

            threading.Thread(target=_run_toggle, daemon=True).start()

        def claude_relogin(slot: int | str | None = None) -> None:
            if self.snapshot().unmanaged_login:
                self._worker.submit(_CMD_ADD_LOGIN, None)
                return
            if os.environ.get(_NO_REVEAL_ENV):
                return
            try:
                script = _build_claude_relogin_script(slot=slot)
                cmd_file = _write_claude_relogin_command(script)
                _open_in_browser(cmd_file)
            except Exception as exc:
                _log(f"claude_relogin launcher failed: {exc!r}")

        def codex_new_login() -> None:
            self._worker.submit(_CMD_CODEX_LOGIN, None)

        def update_app() -> None:
            _launch_update_app()

        def check_updates_from_theme() -> None:
            self._worker.submit(_CMD_CHECK_UPDATE, None)

        def toggle_autoswitch_from_theme() -> None:
            target = not bool(self.snapshot().autoswitch_enabled)
            with self._lock:
                self._snapshot = replace(self._snapshot, autoswitch_enabled=target)
            self._sync_status_icon(self._snapshot)
            self.title = self.render_title(self._snapshot)
            self._apply_title_attributes(self._snapshot)
            self._worker.submit(_CMD_SET_AUTOSWITCH, target)

        def set_autoswitch_threshold_from_theme(pct: float) -> None:
            val = float(pct)
            with self._lock:
                self._snapshot = replace(self._snapshot, autoswitch_threshold=val)
            self._sync_status_icon(self._snapshot)
            self.title = self.render_title(self._snapshot)
            self._apply_title_attributes(self._snapshot)
            self._worker.submit(_CMD_SET_AUTOSWITCH_THRESHOLD, val)

        def set_autoswitch_strategy_from_theme(strategy: str) -> None:
            val = str(strategy or "").strip().lower()
            if val not in ("best", "weekly-first", "consume-first", "priority-consume-first"):
                return
            with self._lock:
                self._snapshot = replace(self._snapshot, autoswitch_strategy=val)
            self._worker.submit(_CMD_SET_AUTOSWITCH_STRATEGY, val)

        def open_antigravity_app_from_theme() -> None:
            if os.environ.get(_NO_REVEAL_ENV):
                _open_antigravity_app()
                return
            threading.Thread(
                target=_open_antigravity_app,
                name="cc-usage-open-agy",
                daemon=True,
            ).start()

        def refresh_antigravity_from_theme() -> None:
            self._worker.submit(_CMD_REFRESH_ANTIGRAVITY, None)

        def pin_session_dir_from_theme(cwd: str, slot: int) -> None:
            if cwd and os.path.isabs(cwd):
                self._worker.submit(_CMD_MAP_DIR, (str(cwd), int(slot)))

        def unpin_session_dir_from_theme(cwd: str) -> None:
            if cwd and os.path.isabs(cwd):
                self._worker.submit(_CMD_UNMAP_DIR, str(cwd))

        return _themes.ThemeActions(
            switch_to=switch_to,
            switch_best=lambda: self._on_switch_best(None),
            switch_codex=switch_codex,
            toggle_slot_disabled=toggle_slot_disabled,
            claude_relogin=claude_relogin,
            codex_new_login=codex_new_login,
            codex_login=codex_login,
            codex_login_for=codex_login_for,
            open_url=_open_web_url,
            refresh=lambda: self._on_refresh_now(None),
            open_dashboard=lambda: self._on_open_dashboard(None),
            set_setting=lambda k, v: self._set_setting_from_theme(k, v),
            toggle_autoswitch=toggle_autoswitch_from_theme,
            set_autoswitch_threshold=set_autoswitch_threshold_from_theme,
            set_autoswitch_strategy=set_autoswitch_strategy_from_theme,
            open_antigravity_app=open_antigravity_app_from_theme,
            refresh_antigravity=refresh_antigravity_from_theme,
            open_activity_monitor=_open_activity_monitor_async,
            capacity_stop=lambda lefts: self._after_menu(lambda: self._on_capacity_stop(tuple(lefts))),
            capacity_force_stop=lambda left: self._after_menu(lambda: self._on_capacity_force_stop(left)),
            worktree_trash=lambda rows: self._after_menu(lambda: self._on_worktree_trash(tuple(rows))),
            worktree_trash_tier=lambda tier, rows: self._after_menu(
                lambda: self._on_worktree_trash_tier(str(tier), tuple(rows))),
            worktree_trash_one=lambda row: self._after_menu(lambda: self._on_worktree_trash_one(row)),
            # No sheet, so nothing waits for the menu to close: the page keeps the menu open.
            worktree_trash_stop=lambda: self._on_worktree_trash_stop(),
            worktree_put_back=lambda item: self._after_menu(lambda: self._on_worktree_put_back(item)),
            worktree_reveal=lambda row: self._on_worktree_reveal(row),
            session_end=lambda line: self._after_menu(lambda: self._on_session_end(line)),
            session_open_folder=lambda line: self._on_session_open_folder(line),
            # A modal panel waits for the menu to close, as a sheet does.
            pick_worktree_root=lambda: self._after_menu(lambda: self._on_pick_worktree_root()),
            app_quit=lambda offer: self._after_menu(lambda: self._on_app_quit(offer)),
            app_restart=lambda offer: self._after_menu(lambda: self._on_app_restart(offer)),
            containers_read=lambda: self._worker.submit(_CMD_CONTAINERS_READ, None),
            app_open=lambda offer: self._after_menu(lambda: self._on_app_open(offer)),
            pin_session_dir=pin_session_dir_from_theme,
            unpin_session_dir=unpin_session_dir_from_theme,
            export_csv=lambda: self._on_export_csv(None),
            update_app=update_app,
            check_updates=check_updates_from_theme,
            quit_app=lambda: self._on_quit(None),
            render_live_title=lambda: self.render_title(self.snapshot()),
            attention_extras=extras,
        )

    def _card_tail_items(self, snapshot: UiSnapshot) -> list[Any]:
        """The native NSMenuItems under every card theme (design2-spec §7),
        one per :func:`themes.tail_rows` row, in that order."""
        problems = [str(item.title) for item in self._problem_items(snapshot)]
        items: list[Any] = []
        for row in _themes.tail_rows(snapshot, problems=problems):
            if row is None:
                items.append(None)
                continue
            item = self._card_tail_item(snapshot, row)
            if item is not None:
                items.append(item)
        return items

    def _card_tail_item(self, snapshot: UiSnapshot, row: dict[str, Any]) -> Any:
        kind = row["id"]
        title = row["title"]
        detail = row.get("detail") or ""
        if kind == "problem":
            item = _info(title)
            full = row.get("tooltip") or ""
            if full and full != title:
                item._menuitem.setToolTip_(_ns(full))
            return item
        if kind == "update_ready":
            item = rumps.MenuItem(title, callback=lambda _sender: _launch_update_app())
            full = row.get("tooltip") or ""
            if full:
                try:
                    item._menuitem.setToolTip_(_ns(full))
                except Exception:
                    pass
            if detail and _card_base is not None:
                _card_base.apply_native_title(item, [(title, "label"), (f"  {detail}", "secondary")])
            return item
        if kind == "cost":
            return _submenu(title, self._cost_items(snapshot)[1:])
        if kind == "best":
            # The glance item itself, so the no-target dimming is the same.
            return self._switch_items(snapshot)[2]
        if kind == "sessions":
            item = _submenu(title, self._session_items(snapshot))
        elif kind == "capacity":
            item = _submenu(title, self._capacity_items(snapshot, widget=True))
            if row.get("tooltip"):
                item._menuitem.setToolTip_(_ns(row["tooltip"]))
        elif kind == "recent":
            recent = self._recent_switch_items(snapshot)
            item = recent[1] if len(recent) > 1 else _submenu(title, [])
        elif kind == "autoswitch":
            item = _check(
                rumps.MenuItem(title, callback=self._on_toggle_autoswitch),
                bool(row.get("check")),
            )
        elif kind == "cost_tracking":
            item = _check(
                rumps.MenuItem(title, callback=self._on_toggle_cost_tracking),
                bool(row.get("check")),
            )
        elif kind == "switch":
            return self._switch_account_submenu(snapshot, reset_style="mark")
        elif kind == "add_login":
            return self._add_login_item(snapshot)
        elif kind == "all":
            return _submenu(title, self._all_windows_items(snapshot))
        elif kind == "refresh":
            return rumps.MenuItem(title, callback=self._on_refresh_now, key="r")
        elif kind == "settings":
            return self._settings_submenu(snapshot)
        elif kind == "quit":
            return rumps.MenuItem(title, callback=self._on_quit, key="q")
        else:  # pragma: no cover - tail_rows and this map are one contract
            return None
        if detail and _card_base is not None:
            _card_base.apply_native_title(item, [(title, "label"), (f"  {detail}", "secondary")])
        return item

    def _all_windows_items(self, snapshot: UiSnapshot) -> list[Any]:
        """``All windows & resets ▸``: every Claude bar and window (noted slots
        included, dim) then every Codex row - the glance menu's two ``All …
        bars`` submenus in one."""
        items: list[Any] = []
        claude = [
            item
            for item in self._account_items(snapshot, reset_style="mark")
            if str(getattr(item, "title", "")) != "Accounts"
        ]
        if claude:
            items.append(render.section_header("Claude"))
            items.extend(claude)
        codex = self._quota_items(snapshot, reset_style="mark", plan_style="label")
        if codex:
            if items:
                items.append(None)
            items.extend(codex)
        if not items:
            items.append(_info("No accounts"))
        return items

    def _live_quota_rows(self, snapshot: UiSnapshot) -> tuple[AccountRow, ...]:
        """Visible per-account Codex rows (negative slots), in row order."""
        return tuple(
            row
            for row in self._visible_quota_rows(snapshot)
            if row.vendor != VENDOR_CLAUDE and row.slot < 0
        )

    def _rebuild_classic(self, snapshot: UiSnapshot) -> list[Any]:
        """Today's menu, verbatim: every builder at its classic defaults."""
        items: list[Any] = [self._header_item(snapshot)]
        items.extend(self._alert_items(snapshot))
        items.append(None)
        items.extend(self._switch_items(snapshot))
        # Sections, each preceded by its own separator and each free to be
        # empty. A Claude-only machine yields exactly the pre-Codex layout
        # (accounts, cost); a Codex-only one drops the accounts section rather
        # than showing an empty one (SPEC-CODEX 5.5). Recent switches sit
        # BELOW the account and quota blocks (UX-6): they are forensics, and
        # five of them above Accounts pushed the figures the menu is opened for
        # off the first screen.
        for section in (
            self._account_items(snapshot),
            self._quota_items(snapshot),
            self._recent_switch_items(snapshot),
            self._cost_items(snapshot),
            self._session_items(snapshot),  # W3
            self._capacity_items(snapshot),  # SPEC-CAPACITY 4.13
        ):
            if section:
                items.append(None)
                items.extend(section)
        problems = self._problem_items(snapshot)
        if problems:
            items.append(None)
            items.extend(problems)
        items.append(None)
        items.append(self._switch_account_submenu(snapshot))
        add_login = self._add_login_item(snapshot)
        if add_login is not None:
            items.append(add_login)
        items.append(rumps.MenuItem("Refresh now", callback=self._on_refresh_now))
        items.append(self._settings_submenu(snapshot))
        items.append(rumps.MenuItem("Quit", callback=self._on_quit))
        return items

    # -- glance layout (design wave 2) --------------------------------------

    def _rebuild_glance(self, snapshot: UiSnapshot) -> list[Any]:
        """The glance layout: cards, then one separator before each group."""
        items: list[Any] = []
        for _name, section in self._glance_sections(snapshot):
            if items:
                items.append(None)
            items.extend(section)
        return items

    def _glance_sections(self, snapshot: UiSnapshot) -> list[tuple[str, list[Any]]]:
        """``(name, items)`` per non-empty group, in menu order (spec §5.2).

        ``cards, needs, claude, codex, activity, capacity, problems, tools``;
        a group with nothing to say is ABSENT, never an empty heading. Named so
        tests can assert the order without AppKit.
        """
        sections: list[tuple[str, list[Any]]] = []
        for name, builder in (
            ("cards", self._glance_cards),
            ("needs", self._needs_attention_items),
            ("claude", self._claude_section),
            ("codex", self._codex_section),
            ("activity", self._activity_items),
            ("capacity", self._capacity_items),
            ("problems", self._problem_items),
            ("tools", self._tools_items),
        ):
            items = builder(snapshot)
            if items:
                sections.append((name, items))
        return sections

    def _two_line_item(
        self,
        line1: list[tuple[str, str | None]],
        line2: list[tuple[str, str | None]] | None = None,
        *,
        callback: Callable[[Any], None] | None = None,
        badge: str = "",
        alerts: int = 0,
        symbol: tuple[str, str] | None = None,
        tooltip: str = "",
        plain: str = "",
    ) -> rumps.MenuItem:
        """One menu item whose attributed title is *line1* + ``\n`` + *line2*.

        The plain title — VoiceOver's label and the fallback — is the same
        words on one line joined by `` · ``, with the badge text appended, so
        a machine where the badge API is absent still says the count. Native
        polish (badge, SF Symbol, tooltip) is best-effort; when the badge does
        not take, its text is drawn as a dim run instead. *plain*, when given,
        replaces the joined lines as the plain title (the badge text is still
        appended).
        """
        text1 = "".join(text for text, _kind in line1).strip()
        text2 = "".join(text for text, _kind in (line2 or ())).strip()
        badge_text = badge or (render.alert_badge_text(alerts) if alerts > 0 else "")
        plain = " · ".join(part for part in (plain or text1, "" if plain else text2, badge_text) if part)
        item = rumps.MenuItem(plain, callback=callback)
        took = False
        if badge:
            took = render.set_badge(item, badge)
        elif alerts > 0:
            took = render.set_alert_badge(item, alerts)
        if symbol is not None:
            render.set_symbol(item, symbol[0], symbol[1])
        if tooltip:
            render.set_tooltip(item, tooltip)
        segments = list(line1)
        if badge_text and not took:
            segments.append((f" · {badge_text}", "dim"))
        if line2:
            segments.append(("\n", None))
            segments.extend(line2)
        render.apply_attributed(item, segments)
        return item

    @staticmethod
    def _joined(parts: Sequence[list[tuple[str, str | None]]]) -> list[tuple[str, str | None]]:
        """A card's second line: ``  a · b · c`` from runs, or ``[]``."""
        out: list[tuple[str, str | None]] = []
        for part in parts:
            if not part:
                continue
            out.append(("  " if not out else " · ", "dim"))
            out.extend(part)
        return out

    def _scoped_headings(self, snapshot: UiSnapshot, now: float) -> list[str]:
        """Each scoped window's fleet heading (F4), in first-seen order."""
        names: list[str] = []
        for row in snapshot.accounts:
            for name, _pct in row.scoped_windows:
                if name not in names:
                    names.append(name)
        headings = [
            _scoped_fleet_heading(
                snapshot.accounts, name=name, now=now, notes=snapshot.account_notes
            )
            for name in names
        ]
        return [heading for heading in headings if heading]

    def _glance_cards(self, snapshot: UiSnapshot) -> list[rumps.MenuItem]:
        """L1 (Claude) and L2 (Codex): the four at-a-glance answers (spec §5.2)."""
        now = self._now()
        cards: list[rumps.MenuItem] = []
        if snapshot.accounts:
            line1, line2 = self._claude_card_lines(snapshot, now)
            cards.append(
                self._two_line_item(
                    line1,
                    line2,
                    alerts=len(snapshot.account_notes),
                    symbol=("person.crop.circle", "Claude"),
                )
            )
        live = self._live_quota_rows(snapshot)
        if live:
            line1, line2 = self._codex_card_lines(snapshot, now)
            active = self._active_quota_row(snapshot)
            usable = (getattr(active, "reset_credits_usable", None) or 0) if active else 0
            alarmed = sum(1 for row in self._visible_quota_rows(snapshot) if _quota_alarm(row))
            cards.append(
                self._two_line_item(
                    line1,
                    line2,
                    badge=_reset_badge_text(usable, "usable") if usable > 0 else "",
                    alerts=0 if usable > 0 else alarmed,
                    symbol=("terminal", "Codex"),
                )
            )
        return cards

    def _claude_card_lines(
        self, snapshot: UiSnapshot, now: float
    ) -> tuple[list[tuple[str, str | None]], list[tuple[str, str | None]]]:
        """L1: which Claude account, how close to its BINDING window, what next."""
        models = _effective_autoswitch_models(snapshot)
        notes = snapshot.account_notes
        active = snapshot.active
        line1: list[tuple[str, str | None]] = [("Claude · ", "dim")]
        if active is None:
            line1.append(("no active account", "dim"))
        else:
            line1.append((_display_name(active), "accent"))
            note = notes.get(active.slot)
            if note:
                # A note REPLACES the figures (SPEC 4.3): the status, no pct.
                status = _account_status_note(
                    active, note, snapshot.account_note_kinds.get(active.slot, "")
                )
                line1.append((f"  {status}", "warn"))
            else:
                binding = _binding_window(active, models)
                if binding is None:
                    line1.append(("  no window reported", "dim"))
                else:
                    label, pct = binding
                    line1.append((f"  {label} ", "dim"))
                    line1.append((format_pct(pct), render.severity(pct)))
                    if pct >= ATTENTION_PCT:
                        line1.append(("  (!)", "crit"))
                    mark = _reset_mark_text(_window_reset(active, label), now)
                    if mark:
                        line1.append((f"  {mark}", "dim"))
                if active.usage_is_stale:
                    line1.append((f" · usage {_age_label(active.usage_age_seconds)} old", "dim"))
        parts: list[list[tuple[str, str | None]]] = []
        target = next(
            (
                row
                for row in _switch_targets(snapshot.accounts)
                if not getattr(row, "disabled", False) and row.slot not in notes
            ),
            None,
        )
        if target is not None:
            window = _binding_window(target, models)
            text = f"next: {_display_name(target)}"
            if window is not None:
                text = f"{text} {window[0]} {format_pct(window[1])}"
            parts.append([(text, None)])
        room = _claude_room(snapshot)
        if room is not None:
            parts.append([(f"{room[0]}/{room[1]} room", None)])
        if snapshot.settings.get("scoped_fleet_line_enabled", True):
            parts.extend([(heading, None)] for heading in self._scoped_headings(snapshot, now))
        spend = _spend_pct(active) if active is not None else None
        if spend is not None and spend >= render.WARN_PCT:
            parts.append([(f"extra {format_pct(spend)}", render.severity(spend))])
        return line1, self._joined(parts)

    def _codex_card_lines(
        self, snapshot: UiSnapshot, now: float
    ) -> tuple[list[tuple[str, str | None]], list[tuple[str, str | None]]]:
        """L2: is Codex usable, on which account, and is a reset usable now."""
        active = self._active_quota_row(snapshot)
        line1: list[tuple[str, str | None]] = [("Codex · ", "dim")]
        if active is None:
            line1.append(("active login not identified", "dim"))
        else:
            line1.append((_quota_head(active), None))
            if _quota_alarm(active):
                kind = "crit" if getattr(active, "attention_kind", "") == "crit" else "warn"
                line1.append((f"  ⚠ {active.attention_note}", kind))
            else:
                window = _plan_window(active)
                if window is None:
                    # A withheld reading (stale past expiry) or an info
                    # sentinel: its one note, never a figure beside it.
                    note, note_kind = _quota_note(active)
                    if note:
                        line1.append((f" · {note}", render.NOTE_KIND_COLORS.get(note_kind, "dim")))
                else:
                    _label, pct, expired = window
                    line1.append(("  ", None))
                    line1.append((format_pct(pct), "dim" if expired else render.severity(pct)))
                    if not expired and pct is not None and pct >= ATTENTION_PCT:
                        line1.append(("  (!)", "crit"))
                    mark = _quota_reset_mark(active, now)
                    if mark:
                        line1.append((f"  {mark}", "dim"))
        parts: list[list[tuple[str, str | None]]] = []
        if active is not None and (getattr(active, "reset_credits_usable", None) or 0) > 0:
            notes = tuple(getattr(active, "info_notes", ()) or ())
            if notes:
                # The source leads the notes with the usable-credit line
                # (codex_accounts.info_notes); verbatim, and green.
                parts.append([(notes[0], "good")])
        live = self._live_quota_rows(snapshot)
        best = best_codex_row(live) if best_codex_row is not None else None
        if best is not None and best is not active:
            parts.append([(f"best: {_quota_alias(best)} {format_pct(best.seven_day_pct)}", None)])
        if snapshot.settings.get("codex_fleet_line_enabled", True):
            fleet_parts = _codex_fleet_parts(self._visible_quota_rows(snapshot), now=now)
            if fleet_parts is not None:
                parts.append([(f"{fleet_parts.room}/{fleet_parts.total} room", None)])
                mark = render.reset_mark(fleet_parts.next_at, now)
                if mark:
                    parts.append([(f"next {mark} ({fleet_parts.next_alias})", None)])
                if fleet_parts.resets:
                    parts.append([(fleet_parts.resets, None)])
        return line1, self._joined(parts)

    def _codex_login_callback(self, row: AccountRow) -> Callable[[Any], None] | None:
        """CX-5: a dead login's click is ``Log in again…``, never a switch."""
        if _codex_login is not None and row.slot < 0 and _codex_login.needs_login(row):
            return self._make_codex_login(
                _codex_login.account_id_for_slot(self._worker.codex_accounts, row.slot)
            )
        return None

    def _needs_attention_items(self, snapshot: UiSnapshot) -> list[rumps.MenuItem]:
        """``Needs attention``: every row that is waiting on the operator.

        Noted Claude slots (the verbatim remedy as a dim second line and the
        tooltip), alarmed Codex rows, then today's non-slot alert lines
        verbatim. ABSENT when nothing needs the operator (spec §5.2).
        """
        rows = needs_attention_rows(snapshot)
        # `_alert_items` lists one line per noted slot first; the rest (the
        # engine verdict, the switch note) is carried over unchanged.
        extra = self._alert_items(snapshot)[len(snapshot.account_notes):]
        if not rows and not extra:
            return []
        items: list[Any] = [render.section_header("Needs attention")]
        by_slot = {row.slot: row for row in snapshot.accounts}
        for vendor, key in rows:
            if vendor == "claude":
                slot = key
                row = by_slot.get(slot)
                note = snapshot.account_notes[slot]
                kind = snapshot.account_note_kinds.get(slot, "")
                name = _display_name(row) if row is not None else f"slot {slot}"
                status = (
                    _account_status_note(row, note, kind)
                    if row is not None
                    else _title_note(note, kind)
                )
                if status.startswith("⚠ "):
                    status = status[2:]
                # The whole note, wrapped onto dim lines rather than cut at
                # MAX_ERROR_CHARS (which dropped the cold-429 remedy); a note
                # that fits is the one dim line it always was.
                detail: list[tuple[str, str | None]] = []
                for text in render.wrap_note(note, MAX_ERROR_CHARS):
                    if detail:
                        detail.append(("\n", None))
                    detail.append((f"  {text}", "dim"))
                callback = (
                    None
                    if row is None or row.is_active or not getattr(row, "switchable", True)
                    else self._make_switch_callback(row)
                )
                head = f"⚠ {name} ({slot}) · Claude · {status}"
                items.append(
                    self._two_line_item(
                        [(head, "warn")],
                        detail,
                        callback=callback,
                        tooltip=note,
                        plain=f"{head} · {note.strip()}" if note.strip() else head,
                    )
                )
            else:
                row = key
                kind = "crit" if getattr(row, "attention_kind", "") == "crit" else "warn"
                tail = " · active" if row.is_active else ""
                detail = _codex_login.relogin_detail(row) if _codex_login is not None else ""
                if not detail and row.usage_age_seconds is not None:
                    detail = f"{_age_label(row.usage_age_seconds)} old"
                items.append(
                    self._two_line_item(
                        [(f"⚠ {_quota_head(row)} · Codex · {row.attention_note}{tail}", kind)],
                        [(f"  {detail}", "dim")] if detail else None,
                        callback=self._codex_login_callback(row),
                        tooltip=detail,
                    )
                )
        items.extend(extra)
        return items

    def _claude_section(self, snapshot: UiSnapshot) -> list[Any]:
        """``Claude · 4/5 room``: the active block, then one line per room.

        One-line rows follow ``_switch_targets`` (headroom first, disabled
        last) and skip noted slots — they live in Needs attention, and their
        dim bars stay inside ``All Claude bars ▸``. Absent with no accounts.
        """
        if not snapshot.accounts:
            return []
        now = self._now()
        models = _effective_autoswitch_models(snapshot)
        notes = snapshot.account_notes
        room = _claude_room(snapshot)
        header = "Claude" + (f" · {room[0]}/{room[1]} room" if room is not None else "")
        items: list[Any] = [render.section_header(header)]
        active = next((row for row in snapshot.accounts if row.is_active), None)
        if active is not None:
            note = notes.get(active.slot, "")
            note_kind = snapshot.account_note_kinds.get(active.slot, "")
            width = max((len(_display_name(row)) for row in snapshot.accounts), default=8)
            item = rumps.MenuItem(
                "  "
                + _account_row_label(
                    active,
                    name_width=min(width, 16),
                    status=_account_status_note(active, note, note_kind),
                    noted=bool(note),
                    reset_style="mark",
                    now=now,
                ),
                callback=None,
            )
            self._decorate_account_item(
                item,
                active,
                label_width=_window_label_width(
                    snapshot.accounts, self._visible_quota_rows(snapshot)
                ),
                note=note,
                note_kind=note_kind,
                reset_style="mark",
                now=now,
            )
            _check(item, True)
            items.append(item)
        rows = [row for row in _switch_targets(snapshot.accounts) if row.slot not in notes]
        name_width = min(max((len(_display_name(row)) for row in rows), default=8), 16)
        for row in rows:
            disabled = bool(getattr(row, "disabled", False))
            binding = _binding_window(row, models)
            tail = ""
            if row.usage_is_stale:
                tail += f" · {_age_label(row.usage_age_seconds)} old"
            if disabled:
                tail += " · disabled"
            item = rumps.MenuItem(
                _account_row_label(
                    row,
                    status=_account_status_note(row),
                    reset_style="mark",
                    now=now,
                ),
                callback=self._make_switch_callback(row),
            )
            render.apply_attributed(
                item,
                render.account_line(
                    row.slot,
                    _display_name(row),
                    name_width=name_width,
                    label=binding[0] if binding is not None else None,
                    pct=binding[1] if binding is not None else None,
                    reset=(
                        _reset_mark_text(_window_reset(row, binding[0]), now)
                        if binding is not None
                        else ""
                    ),
                    tail=tail,
                    disabled=disabled,
                ),
            )
            items.append(item)
        items.append(self._switch_items(snapshot)[2])  # Switch to best now
        # Every bar, every window, noted slots included - one submenu away.
        # The classic section's "Accounts" heading is dropped: the parent names it.
        bars = [
            item
            for item in self._account_items(snapshot, reset_style="mark")
            if str(getattr(item, "title", "")) != "Accounts"
        ]
        items.append(_submenu("All Claude bars", bars))
        return items

    def _codex_section(self, snapshot: UiSnapshot) -> list[Any]:
        """``Codex · 2/4 room · next ↺ Thu 20:25 (gmail) · 1 reset banked``.

        Active row first, then row order; alarmed rows are skipped (they are
        in Needs attention). Each row is one line plus at most ONE fact line,
        with a reset-credit badge where one is held. Absent with no rows.
        """
        rows = self._visible_quota_rows(snapshot)
        if not rows:
            return []
        now = self._now()
        header = vendor_label(rows[0].vendor)
        if snapshot.settings.get("codex_fleet_line_enabled", True):
            parts = _codex_fleet_parts(rows, now=now)
            if parts is not None:
                header = f"{header} · {parts.room}/{parts.total} room"
                mark = render.reset_mark(parts.next_at, now)
                if mark:
                    header = f"{header} · next {mark} ({parts.next_alias})"
                if parts.resets:
                    header = f"{header} · {parts.resets}"
        items: list[Any] = [render.section_header(header)]
        ordered = [row for row in rows if row.is_active] + [
            row for row in rows if not row.is_active
        ]
        shown = [row for row in ordered if not _quota_alarm(row)]
        head_width = max((len(_quota_head(row)) for row in shown), default=0)
        for row in shown:
            window = _plan_window(row)
            if window is None:
                note, note_kind = _quota_note(row)
                line1 = render.quota_line(
                    _quota_head(row),
                    head_width=head_width,
                    active=bool(row.is_active),
                    label=None,
                    note=note,
                    note_kind=note_kind,
                )
            else:
                label, pct, expired = window
                line1 = render.quota_line(
                    _quota_head(row),
                    head_width=head_width,
                    active=bool(row.is_active),
                    label=label,
                    pct=pct,
                    reset=_quota_reset_mark(row, now),
                    expired=expired,
                )
            fact = _codex_fact_line(row)
            usable = getattr(row, "reset_credits_usable", None) or 0
            held = getattr(row, "reset_credits_available", None) or 0
            badge = (
                _reset_badge_text(usable, "usable")
                if usable > 0
                else (_reset_badge_text(held) if held > 0 else "")
            )
            full = _quota_row_label(row, reset_style="mark", plan_style="label", now=now)
            item = self._two_line_item(
                line1,
                [(f"  {fact[0]}", fact[1])] if fact is not None else None,
                callback=self._codex_login_callback(row),
                badge=badge,
                tooltip=full,
                # The plain title is the full sentence (every figure and note)
                # plus the badge's words: the fallback says what the block draws.
                plain=full,
            )
            items.append(item)
        items.append(
            _submenu(
                "All Codex bars",
                self._quota_items(snapshot, reset_style="mark", plan_style="label"),
            )
        )
        return items

    def _activity_items(self, snapshot: UiSnapshot) -> list[Any]:
        """Recent switches, ``Cost (notional, API list prices) ▸``, sessions."""
        items: list[Any] = list(self._recent_switch_items(snapshot))
        cost = self._cost_items(snapshot)
        if len(cost) > 1:
            items.append(_submenu(str(cost[0].title), cost[1:]))
        items.extend(self._session_items(snapshot))
        return items

    def _tools_items(self, snapshot: UiSnapshot) -> list[Any]:
        """The two one-click switches, then Switch account (and ``Add … to the
        pool`` while a signed-in login is in no slot), Refresh, Settings, Quit."""
        add_login = self._add_login_item(snapshot)
        return [
            *self._switch_items(snapshot)[:2],
            self._switch_account_submenu(snapshot, reset_style="mark"),
            *([add_login] if add_login is not None else []),
            rumps.MenuItem("Refresh now", callback=self._on_refresh_now),
            self._settings_submenu(snapshot),
            rumps.MenuItem("Quit", callback=self._on_quit),
        ]

    def _apply_title_attributes(self, snapshot: UiSnapshot | None = None) -> bool:
        """Colour the status-item title run by run (spec §2.3). ``True`` if applied.

        Sets ``button().setAttributedTitle_`` with the menu-bar font on every
        run, from the same tokens the plain title is joined from — and only
        when the join equals the title just set, so the attributed text can
        never say something the plain title (the VoiceOver label) does not.
        Any missing attribute or exception leaves the plain title.
        """
        try:
            item = getattr(getattr(self, "_nsapp", None), "nsstatusitem", None)
            if item is None:
                return False
            snapshot = snapshot or self.snapshot()
            tokens = self.title_tokens(snapshot)
            text = render.join_title_tokens(tokens)
            if not text or text != self.render_title(snapshot):
                return False
            button = item.button() if render._responds(item, "button") else None
            if button is None or not render._responds(button, "setAttributedTitle:"):
                return False
            # Recolour the plain title the button already drew (same 13 pt
            # font and paragraph style, so the same width); rebuild only if
            # the button has no attributed plain title to start from.
            plain = button.attributedTitle() if render._responds(button, "attributedTitle") else None
            string = render.title_recolored(plain, tokens)
            if string is None:
                string = render.title_attributed(tokens)
            if string is None:
                return False
            button.setAttributedTitle_(string)
            return True
        except Exception:
            return False

    def _alert_items(self, snapshot: UiSnapshot, *, inline_recent: bool = True) -> list[rumps.MenuItem]:
        """Standing problems that need the operator, right under the header.

        One line per slot with a derived usage state (verbatim claude-swap
        note, so the remedy — ``cswap add``, a re-login — is in the text) and
        one for the engine's current verdict. Before 2026-08-25 both were
        computed and then dropped: the adapter's ``sentinels()`` had no reader
        and autoswitch events went only to the log.
        """
        items: list[rumps.MenuItem] = []
        names = {row.slot: _display_name(row) for row in snapshot.accounts}
        for slot in sorted(snapshot.account_notes):
            note = snapshot.account_notes[slot]
            line = f"⚠ {names.get(slot, f'slot {slot}')} ({slot}): {note}"
            if len(note) <= MAX_ERROR_CHARS:
                items.append(_info(line))
                continue
            # Wrapped, never sliced: a cut at MAX_ERROR_CHARS took the SMC-4
            # cold-429 note's remedy (`cswap add` / `cswap remove N`) with it.
            # Still ONE item per slot - `_needs_attention_items` counts on it.
            first, *more = render.wrap_note(line, MAX_ERROR_CHARS)
            rest: list[tuple[str, str | None]] = []
            for text in more:
                if rest:
                    rest.append(("\n", None))
                rest.append((f"  {text}", "dim"))
            items.append(self._two_line_item([(first, None)], rest, tooltip=note, plain=line))
        if snapshot.alert is not None:
            kind, line = snapshot.alert
            # Upstream writes the earliest reset as an ISO-UTC instant; the
            # operator acts on a wall clock (2026-09-01: seven hours out).
            line = _localize_instants(line)[:MAX_ERROR_CHARS]
            if kind == ALERT_ACCOUNT_CHOICE:
                # Fixed wording: upstream's line may name an account or folder.
                items.append(_info(_account_choice_menu_line(snapshot.alert[1])))
            elif kind in (ALERT_EXTERNAL_SWITCH, ALERT_GHOST_FLIP, ALERT_UNMANAGED_LOGIN):
                # Not prefixed "autoswitch:" — attributing it to the engine is
                # the opposite of what this verdict says (an unmanaged login is
                # the widget's own reading too). Skipped while it IS
                # the newest journal line (the adapter writes both from one
                # string): the Recent switches line already says it, and the
                # same sentence twice read as two flips (UX-6). A layout with
                # no inline Recent line (the card themes) passes
                # inline_recent=False and always keeps it.
                newest = snapshot.recent_events[-1] if snapshot.recent_events else None
                if not inline_recent or newest != snapshot.alert[1]:
                    items.append(_info(f"⚠ {line}"))
            else:
                glyph = "⛔" if kind == ALERT_ALL_EXHAUSTED else "⚠"
                items.append(_info(f"{glyph} autoswitch: {line}"))
        if snapshot.switch_note:
            # Why the widget is sitting still, from claude-swap's own state.
            items.append(_info(snapshot.switch_note[:MAX_ERROR_CHARS]))
        return items

    def _recent_switch_items(self, snapshot: UiSnapshot) -> list[rumps.MenuItem]:
        """The newest switch/verdict line, then ``Recent switches ▸``.

        A forensic block, not a status one: on 2026-09-01 the active login
        flipped 5→1 three times and every trace of it lived in a deque with no
        reader and a log file nobody had open. That purpose stands — who moved
        the login, and when — but since 2026-09-25 (UX-6) the history is one
        inline line (the newest) plus a submenu holding the last
        :data:`RECENT_SWITCH_LINES` newest-first, placed under the account and
        quota blocks instead of five lines above them. Empty until something
        happens, so a quiet machine renders exactly the pre-2026-09-01 menu.
        """
        lines = tuple(snapshot.recent_events)[-RECENT_SWITCH_LINES:]
        if not lines:
            return []
        shown = [_localize_instants(line)[:MAX_ERROR_CHARS] for line in reversed(lines)]
        return [
            _info(shown[0]),
            _submenu("Recent switches", [_info(line) for line in shown]),
        ]

    def _header_item(self, snapshot: UiSnapshot) -> rumps.MenuItem:
        active = snapshot.active
        if active is None:
            return _info("No active account")
        text = f"{_display_name(active)} ({active.email}) — active"
        if active.usage_is_stale:
            text = f"{text} · usage {_age_label(active.usage_age_seconds)} old"
        return _info(text)

    def _switch_items(self, snapshot: UiSnapshot) -> list[rumps.MenuItem]:
        """The two top-level on/off switches, plus the one-click best switch.

        The switches are deliberately *not* inside Settings: it is an explicit
        product requirement that both are reachable in a single click
        (SPEC 4.2). ``Switch to best now`` joins them because the moment it is
        for - the active account at its limit - is the moment nobody wants to
        walk a submenu comparing four sets of percentages.

        With no other switchable account the item is rendered without a
        callback, which AppKit greys out: the click had nowhere to go, and a
        live-looking item that silently does nothing is worse than a dim one.
        """
        autoswitch_on = bool(snapshot.autoswitch_enabled)
        cost_on = bool(snapshot.settings.get("cost_tracking_enabled", True))
        has_target = bool(_switch_targets(snapshot.accounts))
        return [
            _check(
                rumps.MenuItem(
                    self._switch_label("Auto-switch", autoswitch_on),
                    callback=self._on_toggle_autoswitch,
                ),
                autoswitch_on,
            ),
            _check(
                rumps.MenuItem(
                    self._switch_label("Cost tracking", cost_on),
                    callback=self._on_toggle_cost_tracking,
                ),
                cost_on,
            ),
            rumps.MenuItem(
                "Switch to best now",
                callback=self._on_switch_best if has_target else None,
            ),
        ]

    @staticmethod
    def _switch_label(name: str, on: bool) -> str:
        """``"Auto-switch:      ON"`` - state is in the text, not only in the
        checkmark, so it reads correctly at a glance."""
        return f"{name + ':':<18}{'ON' if on else 'OFF'}"

    def _sync_status_icon(self, snapshot: UiSnapshot | None = None) -> None:
        """Keep the status item's NSImage in sync with ``title_show_icon`` and ``title_icon_style``.

        Deferred until ``applicationDidFinishLaunching_`` creates ``nsstatusitem``.
        Supports SF Symbol styles (``bolt``, ``flame``, ``crown``, ``bars``, etc.),
        the live 12x12 pixel-art Companion sprite (``companion`` in color or
        ``companion_mono`` template), or hiding the icon (``none`` / ``title_show_icon=False``).
        """
        snapshot = snapshot or self.snapshot()
        settings = snapshot.settings
        show_icon = bool(settings.get("title_show_icon", True))
        style = str(settings.get("title_icon_style", "bolt") or "bolt")
        stage_num = 1
        if show_icon and style in ("companion", "companion_mono"):
            try:
                from .belkins_game import companion_from_snapshot

                stage_num = companion_from_snapshot(snapshot).stage.stage
            except Exception:
                stage_num = 1
        target_key = ("none", 0) if (not show_icon or style == "none") else (style, stage_num)
        try:
            item = getattr(getattr(self, "_nsapp", None), "nsstatusitem", None)
            if item is None:
                self._icon_installed = False
                return
            self._icon_installed = True
            if getattr(self, "_last_icon_key", None) == target_key:
                return
            if target_key[0] == "none":
                item.setImage_(None)
                self._icon_image_set = False
                self._last_icon_key = target_key
                return
            image = render.status_icon_for_style(style, stage_num=stage_num)
            if image is not None:
                item.setImage_(image)
                self._icon_image_set = True
                self._last_icon_key = target_key
            else:
                item.setImage_(None)
                self._icon_image_set = False
                self._last_icon_key = ("none", 0)
        except Exception:
            pass

    def _install_icon_once(self) -> None:
        """Backwards-compatible alias for :meth:`_sync_status_icon`."""
        self._sync_status_icon()

    def _account_items(
        self, snapshot: UiSnapshot, *, reset_style: str = "classic"
    ) -> list[rumps.MenuItem]:
        """The claude-swap accounts section, or ``[]`` when there is none.

        Empty only in the one case that is not a failure: no claude-swap
        accounts *and* another vendor did report a quota. A Codex-only machine
        then shows no Accounts heading at all rather than an empty one
        (SPEC-CODEX 5.5), while a Claude machine whose backend broke keeps
        today's ``none found`` line plus its ``!`` diagnosis.
        """
        if not snapshot.accounts and self._visible_quota_rows(snapshot):
            return []
        items: list[rumps.MenuItem] = [_info("Accounts")]
        if not snapshot.accounts:
            # ``accounts_at`` is the last read that succeeded: a first read that failed leaves it
            # at zero, and its error is what says it is no longer loading.
            loading = snapshot.accounts_at == 0 and not snapshot.accounts_error
            items.append(_info("  " + ("loading…" if loading else "none found")))
            return items
        now = self._now()
        if snapshot.settings.get("scoped_fleet_line_enabled", True):
            # One heading per scoped window the slots report (F4), in the order
            # they first appear: nothing hardcodes that "Fable" is the only one.
            names: list[str] = []
            for row in snapshot.accounts:
                for name, _pct in row.scoped_windows:
                    if name not in names:
                        names.append(name)
            for name in names:
                heading = _scoped_fleet_heading(
                    snapshot.accounts, name=name, now=now, notes=snapshot.account_notes
                )
                if heading:
                    items.append(_info(heading))
        width = max((len(_display_name(row)) for row in snapshot.accounts), default=8)
        # One vertical edge for the whole menu: the widest window name and the
        # widest (!)-adjusted gap across EVERY block, accounts and quota alike,
        # not per block.
        label_width = _window_label_width(snapshot.accounts, self._visible_quota_rows(snapshot))
        for row in snapshot.accounts:
            # Plain label first: it is what shows if attributed rendering is
            # unavailable, and it is what VoiceOver reads. A note is in its
            # short form + age here, as on the header (UX-4); the full remedy
            # prose is printed once, in the alert line at the top.
            note = snapshot.account_notes.get(row.slot, "")
            note_kind = snapshot.account_note_kinds.get(row.slot, "")
            label = "  " + _account_row_label(
                row,
                name_width=min(width, 16),
                status=_account_status_note(row, note, note_kind),
                noted=bool(note),
                reset_style=reset_style,
                now=now,
            )
            item = rumps.MenuItem(
                label,
                # `switchable` gates the click, not the vendor: a read-only row
                # must never acquire a switch callback (contract, AccountRow).
                callback=(
                    None
                    if row.is_active or not getattr(row, "switchable", True)
                    else self._make_switch_callback(row)
                ),
            )
            self._decorate_account_item(
                item,
                row,
                label_width=label_width,
                note=note,
                note_kind=note_kind,
                reset_style=reset_style,
                now=now,
            )
            _check(item, row.is_active)
            items.append(item)
        return items

    def _visible_quota_rows(self, snapshot: UiSnapshot) -> tuple[AccountRow, ...]:
        """Pseudo-accounts worth drawing (SPEC-CODEX 5.1, 5.5).

        Dropped: a vendor the user switched off, and a row that reports no
        percentage at all. The second is the "no data" half of requirement 3 -
        a source that exists but has learned nothing yet renders **nothing**,
        not a heading over an empty bar.

        **Except when the row has something to say** (SPEC-CODEX 6). A live
        per-account row whose credential is dead, whose endpoint is refusing
        us, or which has not had its first reading yet carries an
        ``attention_note`` and no windows at all — and dropping it would hide
        exactly the account the user needs to act on, leaving a menu that looks
        complete while one of four accounts has silently fallen out of it. Such
        a row renders as a header plus its note, with no bar line: a sentinel
        REPLACES a figure, it never sits beside an invented one.
        """
        return _visible_quota_rows_of(snapshot)

    def _quota_items(
        self,
        snapshot: UiSnapshot,
        *,
        reset_style: str = "classic",
        plan_style: str = "raw",
    ) -> list[rumps.MenuItem]:
        """The Codex (and any future read-only vendor) quota section.

        One item per vendor carrying a heading plus one bar line per reported
        window - the same object shape as an account block, minus the callback.
        Absent vendor, absent section: no heading, no placeholder, no error
        (SPEC-CODEX 5.5).
        """
        rows = self._visible_quota_rows(snapshot)
        if not rows:
            return []
        label_width = _window_label_width(snapshot.accounts, rows)
        now = self._now()
        items: list[rumps.MenuItem] = []
        # The fleet line, when there is a fleet to describe (roadmap 4). It is
        # a heading, so it goes above the rows, and it is absent - not empty -
        # whenever the setting is off or no live row exists, which keeps the
        # pre-roadmap block byte-for-byte.
        if snapshot.settings.get("codex_fleet_line_enabled", True):
            heading = _codex_fleet_heading(rows, now=now)
            if heading:
                items.append(_info(heading))
        for row in rows:
            # `callback=None` is what makes AppKit render it disabled, which is
            # the requirement: a Codex quota must not look clickable, because
            # there is nothing to switch to. The one exception (CX-5): a dead
            # login, whose click is `Log in again…`, never a switch.
            callback = None
            if _codex_login is not None and row.slot < 0 and _codex_login.needs_login(row):
                callback = self._make_codex_login(
                    _codex_login.account_id_for_slot(self._worker.codex_accounts, row.slot)
                )
            item = rumps.MenuItem(
                "  "
                + _quota_row_label(row, reset_style=reset_style, plan_style=plan_style, now=now),
                callback=callback,
            )
            self._decorate_quota_item(
                item,
                row,
                label_width=label_width,
                reset_style=reset_style,
                plan_style=plan_style,
                now=now,
            )
            items.append(item)
        return items

    def _decorate_quota_item(
        self,
        item: rumps.MenuItem,
        row: AccountRow,
        *,
        label_width: int = 6,
        reset_style: str = "classic",
        plan_style: str = "raw",
        now: float | None = None,
    ) -> None:
        """Upgrade a quota row to the same bar block the accounts use.

        Deliberately built from :func:`render.window_line` - the identical bar
        geometry, the identical 70/90 severity palette and the identical
        ``(!)`` marker as a Claude window. A second bar renderer here would be
        two things to keep in sync and one of them would eventually be wrong.

        The header carries the ``· active`` marker and **one** note, chosen by
        :func:`_quota_note` (a standing verdict outranks an age; they are never
        both shown). A row with no windows therefore renders as a single
        header line and nothing else.
        """
        try:
            note, note_kind = _quota_note(row)
            segments = render.quota_header(
                row.alias or vendor_label(row.vendor),
                plan=(plan_label(row.plan_type) if plan_style == "label" else row.plan_type) or "",
                note=note,
                active=bool(row.is_active),
                note_kind=note_kind,
            )
            pace = dict(getattr(row, "pace_ahead", ()) or ())
            for label, pct, note, expired in _quota_windows(row, reset_style=reset_style, now=now):
                segments.append(("\n", None))
                segments.extend(
                    render.window_line(
                        label,
                        pct,
                        note,
                        label_width=label_width,
                        note_column=5,
                        ahead=pace.get(label),
                        expired=expired,
                    )
                )
            # Facts read at the same instant as the bars, under them
            # (roadmap 10/11/12): a credit balance, when a blocked model
            # returns, where the burn rate is heading. Dim and unmarked - they
            # are not verdicts, and the header's one note stays the headline.
            # Indented to the bars' own column so the block reads as one thing.
            detail = _codex_login.relogin_detail(row) if _codex_login is not None else ""
            if detail:  # CX-7b: `token expired Sep 20 11:13 · Log in again…`
                segments.append(("\n", None))
                segments.append((f"   {detail}", "dim"))
            for line in getattr(row, "info_notes", ()) or ():
                segments.append(("\n", None))
                segments.append((f"   {line}", "dim"))
            render.apply_attributed(item, segments)
        except Exception:
            pass  # plain label stands

    def _decorate_account_item(
        self,
        item: rumps.MenuItem,
        row: AccountRow,
        *,
        label_width: int = 5,
        note: str = "",
        note_kind: str = "",
        reset_style: str = "classic",
        now: float | None = None,
    ) -> None:
        """Upgrade one account row to a multi-line bar block (`cswap watch` look).

        One NSMenuItem carrying a 4-line attributed title, rather than four
        items: fewer objects, and clicking anywhere in the block switches to
        that account. Falls back silently to the plain label already set.

        Honesty on the bars (2026-09-25): a window in ``expired_windows`` has
        ENDED and is drawn dim with no ``(!)`` (UX-3); a slot with a
        derived-usage *note* draws EVERY window that way and with no pace
        verdict, because its figures are a last-good read of unknown truth
        (UX-4). The header then carries the note's short form and the read's
        age (:func:`_account_status_note`) — on the active slot too.
        """
        try:
            status = _account_status_note(row, note, note_kind)
            # A derived state outranks staleness on the header line: the note
            # says WHY the figures below cannot be current, and carries the
            # age itself. The active slot never showed a bare age here.
            age = (
                f"{_age_label(row.usage_age_seconds)} old"
                if row.usage_is_stale and not note and not row.is_active
                else ""
            )
            segments = render.account_header(
                row.slot,
                _display_name(row),
                row.email,
                row.is_active,
                age_note=" · ".join(part for part in (status, age) if part),
            )
            expired = set(getattr(row, "expired_windows", ()) or ())
            windows: list[tuple[str, float | None, str]] = [
                ("5h", row.five_hour_pct, _reset_note(row, "five_hour", reset_style, now)),
                ("7d", row.seven_day_pct, _reset_note(row, "seven_day", reset_style, now)),
            ]
            for name, pct in row.scoped_windows:
                windows.append((name, pct, _reset_note(row, name, reset_style, now)))
            # 5 == len("  (!)"): reserve the marker's width on every row so the
            # reset notes form one column whether or not a window is exhausted.
            pace = dict(getattr(row, "pace_ahead", ()) or ())
            for name, pct, reset_note in windows:
                key = _WINDOW_KEYS.get(name, name)
                dead = bool(note) or key in expired
                segments.append(("\n", None))
                segments.extend(
                    render.window_line(
                        name,
                        pct,
                        reset_note,
                        label_width=label_width,
                        note_column=5,
                        # Keyed "five_hour"/"seven_day"/scoped-name; the 5h row
                        # never has a verdict, so it never gets a note.
                        ahead=None if dead else pace.get(key),
                        expired=dead,
                    )
                )
            spend = _spend_of(row)
            if spend is not None:
                # F2b: REAL extra-usage money, not a notional figure.
                used, limit, currency = spend
                pct = _spend_pct(row)
                kind = render.severity(pct)
                segments.append(("\n", None))
                segments.append((f"   {'extra':<{label_width}} ", "dim"))
                segments.append((f"{_money(used, currency)} / {_money(limit, currency)}", kind))
                if pct is not None:
                    segments.append((f"  {format_pct(pct)}", kind))
                    if pct >= ATTENTION_PCT:
                        segments.append(("  (!)", "crit"))
                reset = _spend_reset_label(getattr(row, "spend_resets_at", None))
                if reset and reset_style == "mark":
                    segments.append((f"  {_reset_mark_text(reset, now)}", "dim"))
                elif reset:
                    segments.append((f"  resets {reset}", "dim"))
            render.apply_attributed(item, segments)
        except Exception:
            pass  # plain label stands

    def _cost_items(self, snapshot: UiSnapshot) -> list[rumps.MenuItem]:
        """The Cost section. Always carries the notional label (SPEC 4.3)."""
        header = _info(f"Cost ({NOTIONAL_LABEL})")
        if not snapshot.settings.get("cost_tracking_enabled", True):
            return [header, _info("  tracking is off")]
        if not self._worker.cost_available:
            return [header, _info("  unavailable — cost modules are not wired")]

        cost = snapshot.cost
        progress = cost.progress if cost is not None else snapshot.progress
        if cost is None or cost.is_partial:
            # Honesty rule: no dollar figures until the first index finishes.
            rows = [_info(_cost_row_label(label, "indexing…")) for label in ("Today", "Last 7d", "Last 30d")]
            return [header, *rows, _info(f"  {_progress_label(progress) or 'indexing…'}")]

        def _usd_label(window: WindowCost) -> str:
            # A "+" suffix marks a FLOOR: the window holds tokens whose model
            # has no published rate, so the true figure is at least this.
            text = format_usd(window.usd)
            return f"{text}+" if window.unpriced_tokens else text

        items = [
            header,
            _info(_cost_row_label(cost.today.label or "Today", _usd_label(cost.today))),
            _info(
                _cost_row_label(
                    cost.last_7d.label or "Last 7d",
                    _usd_label(cost.last_7d),
                    extra=f"({format_usd(cost.last_7d_avg_per_day)}/day avg)",
                )
            ),
            _info(_cost_row_label(cost.last_30d.label or "Last 30d", _usd_label(cost.last_30d))),
        ]
        items.extend(self._real_spend_items(snapshot))
        items.extend(self._model_items(cost, snapshot.settings))
        items.extend(self._unpriced_items(cost))
        items.extend(self._attribution_items(snapshot))
        if snapshot.audit_note:
            # The daily integrity tick found the store disagreeing with the
            # corpus, or could not check. Money that drifted belongs next to
            # the money, not buried in Settings (roadmap item 2).
            items.append(_info(f"! {snapshot.audit_note}"))
        items.extend(self._dashboard_items(snapshot))
        items.extend(self._export_items(snapshot))
        return items

    def _real_spend_items(self, snapshot: UiSnapshot) -> list[rumps.MenuItem]:
        """``Real spend (extra usage)  $480.00 / $500.00 · real, not notional``.

        F2b: the one dollar figure in this section that is money actually
        billed — claude-swap's extra-usage spend against its limit, summed
        over the Claude slots that report one, one line per currency (never
        converted, never a ``$`` we were not given). Absent — no line at all —
        when no slot reports a limit, so the section is otherwise unchanged.
        """
        totals: dict[str, list[float]] = {}
        order: list[str] = []
        for row in snapshot.accounts:
            spend = _spend_of(row)
            if spend is None:
                continue
            used, limit, currency = spend
            code = currency or ""
            if code not in totals:
                totals[code] = [0.0, 0.0]
                order.append(code)
            totals[code][0] += used
            totals[code][1] += limit
        return [
            _info(
                f"  Real spend (extra usage)  {_money(totals[code][0], code)} / "
                f"{_money(totals[code][1], code)} · real, not notional"
            )
            for code in order
        ]

    def _attribution_items(self, snapshot: UiSnapshot) -> list[rumps.MenuItem]:
        """``Today by project`` and ``Most expensive sessions today`` (item 6).

        **Byte-for-byte absent** in three situations, which is the whole
        contract of the off switch: the setting is off, the store holds nothing
        for today (a fresh install, a machine that has not worked today), or the
        attribution module could not be built. No empty heading, no "no data"
        line - the Cost section a Claude-only machine with the feature off draws
        is character-identical to the one it drew before this feature existed.

        The rows are read off the worker, which computed them on its own thread
        while it had the store open (SPEC 2.3): the AppKit thread does not open
        a cache to draw a menu.
        """
        if not snapshot.settings.get("cost_by_project_enabled", True):
            return []
        items: list[rumps.MenuItem] = []
        sessions = self._worker.cost_session_rows
        for heading, rows in (
            ("today by project", self._worker.cost_project_rows),
            ("today's top sessions", sessions),
            # F1: the worker's session rows carry the same day's runs
            # (attribution.SessionRows); absent - byte-for-byte - without one.
            ("today's top workflow runs", getattr(sessions, "workflow_runs", ())),
        ):
            if not rows:
                continue
            items.append(
                _info(_attribution_group_label(heading, sum(row.usd for row in rows)))
            )
            for row in rows:
                items.append(
                    _info(
                        _attribution_row_label(row.label, row.total_tokens, row.usd)
                    )
                )
        return items

    @staticmethod
    def _unpriced_line(tokens: int, names: Sequence[str], *, prefix: str = "") -> str:
        """One ``unpriced at $0`` line: magnitude and names, never a dollar.

        SPEC 3.3 trap 5 requires the *actual* unrecognised names, and the 2026-08-25
        incident requires the magnitude beside them - the ``+`` on the window
        totals says "this is a floor" and this line says by how much.
        """
        shown = ", ".join(names[:3])
        if len(names) > 3:
            shown = f"{shown}, +{len(names) - 3} more"
        scale = f" ({format_tokens(tokens)} tok/30d)" if tokens else ""
        suffix = f": {shown}" if shown else ""
        return f"  {prefix}unpriced at $0{scale}{suffix}"

    def _unpriced_items(self, cost: CostBreakdown) -> list[rumps.MenuItem]:
        """The unpriced-volume line(s) (roadmap item 3).

        ``codex-auto-review`` is 916M tokens a week that OpenAI publishes no
        rate for; at $0 and unnamed it hid a fifth of the Codex corpus behind a
        clean-looking total. The names have been here since the incident - what
        this adds is **whose** they are.

        With one vendor in the 30-day window the line is unchanged, byte for
        byte: a Claude-only or Codex-only machine has nothing to attribute and
        a prefix would only be noise. With both, one line per vendor that has
        unpriced tokens, so the magnitude sits under the section whose section
        it is.
        """
        window = cost.last_30d
        if not (cost.unknown_models or window.unpriced_tokens):
            return []
        vendors = tuple(vendor for vendor, _usd in window.vendor_usd)
        if len(vendors) <= 1 or not window.vendor_unpriced:
            return [_info(self._unpriced_line(window.unpriced_tokens, cost.unknown_models))]
        return [
            _info(
                self._unpriced_line(
                    tokens,
                    cost.unknown_models_for_vendor(vendor),
                    prefix=f"{vendor_label(vendor)} ",
                )
            )
            for vendor, tokens in window.vendor_unpriced
        ]

    def _export_items(self, snapshot: UiSnapshot) -> list[rumps.MenuItem]:
        """``Export usage (CSV/JSON)…`` (roadmap item 8), when there is usage.

        Enabled callbacks, not info lines: they are the only two clickable
        items in the Cost section, and they enqueue - the sqlite read and the
        file write happen on the worker (SPEC 2.3).

        Three states, and only the first offers a click:

        * the mirror holds cells -> the two items;
        * ``history_enabled`` is **off** -> nothing at all. Off means the file
          is never opened or created, so the Cost section is byte-for-byte the
          one this widget drew before roadmap item 8 existed - the same
          contract ``_dashboard_items`` and ``_attribution_items`` keep;
        * on, but the mirror is empty (a fresh install, or the first cost job
          has not finished) -> one ``!`` line saying so. Offering the export
          here wrote a header-only CSV to ``~/Downloads`` and revealed it in
          Finder: a file with no rows is not an empty answer, it is a wrong
          one, and SPEC 4.3 would rather say "nothing recorded yet".
        """
        if not snapshot.settings.get("history_enabled", True):
            return []
        if not self._worker.history_rows:
            return [_info(f"! history: {_HISTORY_EMPTY_NOTE}")]
        return [
            rumps.MenuItem("Export usage (CSV)…", callback=self._on_export_csv),
            rumps.MenuItem("Export usage (JSON)…", callback=self._on_export_json),
        ]

    def _dashboard_items(self, snapshot: UiSnapshot) -> list[rumps.MenuItem]:
        """``Open dashboard`` (roadmap item 9), or nothing at all when off.

        Nothing at all, rather than a greyed line: with ``dashboard_enabled``
        false the Cost section must be byte-for-byte what it was before this
        feature existed, which a disabled placeholder would not be.
        """
        if not snapshot.settings.get("dashboard_enabled", True):
            return []
        return [rumps.MenuItem("Open dashboard", callback=self._on_open_dashboard)]

    def _model_items(
        self, cost: CostBreakdown, settings: dict[str, Any] | None = None
    ) -> list[rumps.MenuItem]:
        """Today's per-model rows, grouped by vendor when there is more than one.

        With one vendor this is byte-for-byte the pre-Codex section: a single
        ``── by model ──`` rule and the rows under it. With two, the rule
        becomes one rule *per vendor* carrying that vendor's subtotal, which is
        how ``Opus 5`` and ``gpt-5.6-sol`` become attributable at a glance
        (SPEC-CODEX 5.2) for the cost of one extra line rather than a wider tag
        on every row - the dropdown is already dense.

        The window totals above are untouched and still span both vendors: the
        groups are a breakdown *of* today's figure, never a replacement for it.
        """
        if not cost.by_model:
            return [_info("  no usage today")]
        vendors = cost.vendors
        if len(vendors) <= 1:
            items = [_info("  ── by model ──────────")]
            items.extend(
                _info(_model_row_label(row.display_name, row.total_tokens, row.usd))
                for row in cost.by_model
            )
            return items
        items = []
        for vendor in vendors:
            rows = cost.rows_for_vendor(vendor)
            if not rows:
                continue
            group = cost.vendor_row(vendor)
            subtotal = group.usd if group is not None else sum(row.usd for row in rows)
            name = vendor_label(vendor)
            if vendor == VENDOR_CODEX:
                # Roadmap 11: the heading, not the figure. `pricing.py` holds
                # OpenAI's standard rates only, so on any other tier this says
                # the rows below are not that tier's rather than re-scaling
                # them by a multiplier nobody measured.
                name = f"{name} {_pricing_tier_note(settings)}".strip()
            items.append(_info(_vendor_group_label(name, subtotal)))
            items.extend(
                _info(_model_row_label(row.display_name, row.total_tokens, row.usd))
                for row in rows
            )
        return items

    def _session_items(self, snapshot: UiSnapshot) -> list[rumps.MenuItem]:
        """The fleet: who is running, and on whose login (W3).

        Absent fleet, absent section - a machine with no live session shows no
        heading rather than an empty one, the same rule the Codex quota block
        follows (SPEC-CODEX 5.5). A note (unreadable records, a scan that could
        not run) is enough to draw the section on its own: "we could not tell"
        must never render as "nobody is running".
        """
        rows = snapshot.sessions
        if not rows and not snapshot.fleet_notes:
            return []
        names = {row.slot: _display_name(row) for row in snapshot.accounts}
        items: list[rumps.MenuItem] = [
            _info(_fleet_heading(rows, names, scanned=snapshot.fleet_scanned))
        ]
        room = getattr(snapshot, "control", None)
        if room is None:
            # SPEC-CAPACITY 13.7: the rows below are the registry's alone.
            items.append(_info(f"  ! {_CONTROL_UNREAD}"))
            for row in rows:
                items.append(self._pin_submenu(row, snapshot, names))
        else:
            items.extend(self._control_sentence_items(room, "  ", getattr(snapshot, "needs", None)))
            by_key = {(int(row.pid), str(getattr(row, "session_id", "") or "")): row for row in rows}
            joined = {(line.pid, line.session_id) for line in (*room.sessions, *room.helpers)}
            # The model's order (stopped, waiting, then by memory), the pin choices kept
            # under each row; helpers are folded into the helpers line (SPEC 13.3).
            for line in room.sessions:
                row = by_key.get((line.pid, line.session_id))
                item = self._pin_submenu(row, snapshot, names) if row is not None else _info("")
                _control_row_dress(item, line, room, "  ")
                items.append(item)
            for key, row in by_key.items():
                if key not in joined:  # a registry row the room does not hold yet
                    items.append(self._pin_submenu(row, snapshot, names))
            items.extend(self._control_tail_items(room, "  "))
        for note in snapshot.fleet_notes:
            items.append(_info(f"  ! {note[:MAX_ERROR_CHARS]}"))
        items.append(_info(f"  {fleet.PIN_HINT}"))
        return _dedupe_titles(items)

    def _capacity_items(self, snapshot: UiSnapshot, *, detail: bool = False, widget: bool = False) -> list[Any]:
        """The Mac section (SPEC-CAPACITY 3.1, 4.13): how full this Mac is and who holds it.

        Absent snapshot, absent section - the rule :meth:`_session_items`
        follows. Pure over ``snapshot.capacity`` (built on the worker): it runs
        on the AppKit thread and reads no process, no file, no clock.

        Inline: the headline, the machine lines, runaways, the panel's own
        footprint and any note. Sessions, AI tools and other heavy apps are
        submenus whose parent says the count and the total, so the glance menu
        stays a glance. ``detail=True`` is every group inline, plus the busiest
        processes. ``widget=True`` (the common tail's ``Mac ▸`` submenu) is that detail
        led by :meth:`_mac_widget_items`, which says what the Mac tab says (SPEC-CAPACITY
        15.8): the answer, memory, idle sessions with End…, the worktree tiers with the
        safe group's Move, and the low-memory notice switch.

        A failed pass draws its notes and no figure (SPEC 3.3). Every title
        goes through :func:`_capacity_title`, so a long session name can
        neither widen the menu nor collide with another row's rumps key.
        """
        from .capacity import fmt_size
        from .themes import CAPACITY_GROUP_TITLES, CAPACITY_SECTION_GROUPS, capacity_view

        detail = detail or widget
        cap = getattr(snapshot, "capacity", None)
        view = capacity_view(cap)
        if view is None:
            # Worktrees keep their submenu with Capacity off (SPEC-CAPACITY 14.8). With no
            # headline to lead, the widget's own answer words lead.
            lead = [*self._mac_widget_items(snapshot, answer=True), None] if widget else []
            return _dedupe_titles(lead + self._worktree_items(snapshot, "" if detail else "  "))
        indent = "" if detail else "  "
        head = _info(_capacity_title(view.headline if detail else f"Mac  {view.headline}"))
        _capacity_tint(head, "label" if not view.ok else _CAPACITY_TEXT_ROLE.get(view.severity, "label"))
        head._menuitem.setToolTip_(_ns(view.tooltip))
        items: list[Any] = [head]
        room = getattr(snapshot, "control", None)
        if room is not None:
            items.extend(self._control_sentence_items(room, indent, getattr(snapshot, "needs", None)))
        if widget:
            # The headline and the sentence are the answer, as every layout words it (SPEC 3.1,
            # 13.7): the widget's lines follow them rather than saying the answer a second time.
            items += [*self._mac_widget_items(snapshot, answer=False), None]
        if not view.ok:
            items.extend(_info(_capacity_title(f"{indent}! {row.left}")) for row in view.rows)
            if room is not None:
                items.extend(self._control_room_items(room, indent, detail=detail))
        else:
            groups = CAPACITY_SECTION_GROUPS + (("busy",) if detail else ())
            folded = {"sessions": cap.sessions, "tools": cap.tools, "apps": cap.other_apps}
            for name in groups:
                if name == "sessions" and room is not None:
                    # SPEC-CAPACITY 13.7: the joined rows of the control room, the
                    # same rows every surface lists, in place of Capacity's own.
                    items.extend(self._control_room_items(room, indent, detail=detail))
                    continue
                rows = view.group(name)
                if not rows:
                    continue
                if name == "leftovers":
                    items.append(_info(_capacity_title(f"{indent}{CAPACITY_GROUP_TITLES[name]}")))
                    items.extend(self._capacity_leftover_items(rows, indent + "  "))
                    continue
                if name in folded and not detail:
                    pool = tuple(folded[name] or ())
                    summary = f"{len(pool)} · {fmt_size(sum(int(p.footprint) for p in pool))}" if pool else "none"
                    children = [item for row in rows for item in _capacity_row_items(row, "")]
                    items.append(_submenu(_capacity_title(f"{indent}{CAPACITY_GROUP_TITLES[name]}  {summary}"),
                                          children))
                    continue
                pad = indent
                if name in CAPACITY_GROUP_TITLES and name != "machine":
                    items.append(_info(_capacity_title(f"{indent}{CAPACITY_GROUP_TITLES[name]}")))
                    pad = indent + "  "
                items.extend(item for row in rows for item in _capacity_row_items(row, pad))
        items.extend(self._worktree_items(snapshot, indent))
        items.append(rumps.MenuItem(_capacity_title(f"{indent}Open Activity Monitor"),
                                    callback=self._on_open_activity_monitor))
        return _dedupe_titles(items)

    def _mac_widget_items(self, snapshot: UiSnapshot, *, answer: bool = True) -> list[Any]:
        """What the Mac tab says, as native rows (SPEC-CAPACITY 15.8, widget-words): the answer
        in its large words and the model's sentence; the memory line, with the compressed-memory
        line from 80% of what macOS allows; the heavy checks; the idle sessions, each with an
        ``End…`` only where the row's ``can_end`` is true; the worktree tiers, each a submenu of
        its rows with its count and size (a row click shows its folder), the safe group's
        ``Move N to the Trash…`` (or ``Moving 4 of 10`` and ``Stop`` while a batch runs); and
        ``Notify me when memory runs low`` with its check. Pure over the snapshot: no folder,
        process or clock is read, and every action asks first on the same handlers the tab uses."""
        from . import control, heavy_queue
        from .capacity import WALL_AT, WALL_NEAR, fmt_gb, fmt_size, wall_pct, wall_share

        room = getattr(snapshot, "control", None)
        cap = getattr(snapshot, "capacity", None)
        start = getattr(room, "start", None)
        items: list[Any] = []

        # 1. The answer (widget-words, the hero): the verdict words of themes.mac_answer, the one
        # model the Mac tab's answer card draws, so the two can never give different answers to
        # "can I start another" for one snapshot. Left to the caller when it already leads with
        # the headline and the sentence (answer=False).
        if answer:
            from .themes import mac_answer, needs_count, needs_sentence

            said = mac_answer(room, cap)
            role = _CONTROL_TONE_ROLE.get(said.tone, "label")
            head = _info(_capacity_title(said.words))
            _capacity_tint(head, role)
            items.append(head)
            sentence = str(getattr(start, "sentence", "") or "")
            if sentence:
                items.extend(_capacity_wrapped_items(sentence, "  ", role))
            # The needs-you sentence and its tone through the readers the widget draws with, so
            # the three surfaces cannot drift and a count that is not a whole number is plain.
            needs = getattr(snapshot, "needs", None)
            said = needs_sentence(needs)
            if said:
                items.extend(_capacity_wrapped_items(said, "  ", "warn_text" if needs_count(needs) > 0 else "label"))

        # 2. Memory: one line of facts; the wall only from 80%, in the state's colour.
        machine = getattr(cap, "machine", None) if cap is not None and getattr(cap, "ok", False) else None
        if machine is not None and int(getattr(machine, "ram_total", 0) or 0) > 0:
            line = (f"Memory {int(machine.wanted) / (1024 ** 3):.1f} of {fmt_gb(machine.ram_total)}"
                    f" · Swap {fmt_size(int(machine.swap_used or 0))}")
        else:
            line = "Memory not read"
        items.append(_info(_capacity_title(line)))
        share = wall_share(machine)
        if share is not None and share >= WALL_NEAR:
            items.extend(_capacity_wrapped_items(f"Compressed memory {wall_pct(share)}% of what macOS allows", "",
                                                 "crit_text" if share >= WALL_AT else "warn_text"))
        queue = getattr(snapshot, "queue", None)
        if queue is not None:
            items.append(_info(_capacity_pair_title("", "Heavy checks", heavy_queue.queue_words(queue))))

        # 3. Idle sessions, each with End… only where the model offers it.
        idle = [line for line in (getattr(room, "sessions", ()) or ()) if str(getattr(line, "state", "")) == "idle"]
        if idle:
            items += [None, _info(_capacity_title(f"Idle sessions  {len(idle)}"))]
            for line in idle:
                row = _info("")
                _control_row_dress(row, line, room, "  ")
                note = str(getattr(line, "end_note", "") or "")
                if not bool(getattr(line, "can_end", False)) and note:
                    try:
                        row._menuitem.setToolTip_(_ns(f"{control.row_tip(line, at=room.built_at)}\n"
                                                      f"Not offered here: {note}"))
                    except Exception:
                        pass
                items.append(row)
                if bool(getattr(line, "can_end", False)):
                    name = " ".join(str(getattr(line, "name", "") or "").split()) or "this session"
                    end = rumps.MenuItem(_capacity_title(f"    End {name}…"),
                                         callback=lambda _sender, ln=line: self._on_session_end(ln))
                    try:
                        end._menuitem.setToolTip_(_ns("Asks first. Its conversation is saved."))
                    except Exception:
                        pass
                    items.append(end)

        # 4. The worktree tiers, the order of SPEC 15.2.
        items += self._mac_tier_items(getattr(snapshot, "worktrees", None))

        # 5. The notice switch (the existing capacity_notifications_enabled).
        key = "capacity_notifications_enabled"
        on = bool(snapshot.settings.get(key, SETTINGS_DEFAULTS.get(key, True)))
        items += [None, _check(rumps.MenuItem("Notify me when memory runs low",
                                              callback=self._make_setting_toggle(key)), on)]
        return items

    def _mac_tier_items(self, wt: Any) -> list[Any]:
        """The worktree groups by tier (SPEC-CAPACITY 15.2), each ``Can go  32`` over ``at least
        6.4 GB``, opening to its rows largest first; the safe group's one move; ``Moving 4 of 10``
        and ``Stop`` while a batch runs, under the group that batch moves (``moving_tier``). The
        groups, their titles, plain lines, row order and sizes are :func:`themes.worktree_tiers`,
        the model the Mac tab draws, so the two surfaces cannot drift apart. Nothing while no
        complete-or-partial read exists. An ignored file's name never appears here (15.2: only a
        single folder's sheet shows those)."""
        from .themes import worktree_tiers, wt_can_reveal, wt_name, wt_row_line, wt_size
        from .worktrees import WORKTREE_TIERS

        # The kept rows (the theme's "Stay") have no action and stay in the Worktrees submenu.
        groups = [g for g in worktree_tiers(wt) or () if g.tier in WORKTREE_TIERS]
        moving = getattr(wt, "moving", None) if groups else None
        if not groups:
            return []
        # The batch's group travels in data (WorktreeSnapshot.moving_tier). A batch with no tier
        # said (a snapshot from before the field) is shown on Can go, as the widget shows it.
        moving_tier = str(getattr(wt, "moving_tier", "") or "") or "safe"
        if moving is not None and moving_tier not in {g.tier for g in groups}:
            # Its group has no row left (the batch moved them all): the progress and its Stop
            # still show, after the last group, rather than vanish while the batch runs.
            moving_tier = groups[-1].tier
        items: list[Any] = [None]
        for group in groups:
            children: list[Any] = [_info(_capacity_title(group.line)), None]
            for row in group.rows:
                figure = wt_size(row)
                count = getattr(row, "local_count", 0)
                if group.tier == "local" and isinstance(count, int) and count > 0:
                    figure = f"{count} local {'file' if count == 1 else 'files'} · {figure}"
                left = wt_name(row)
                if wt_can_reveal(row):
                    child = rumps.MenuItem(_capacity_pair_title("", left, figure, WORKTREE_ROW_TITLE_W),
                                           callback=lambda _sender, r=row: self._on_worktree_reveal(r))
                else:
                    child = _info(_capacity_pair_title("", left, figure, WORKTREE_ROW_TITLE_W))
                try:
                    child._menuitem.setToolTip_(_ns(wt_row_line(row)))
                except Exception:
                    pass
                children.append(child)
            # Two lines, as an offered row's are: the group and its count, then its size. On one
            # line the longest title and a size passed the menu's 270 pt and lost the title's end.
            size = group.size_text
            parent = _submenu(_capacity_title(f"{group.title}  {group.count}"), children)
            try:
                parent._menuitem.setToolTip_(_ns(f"{group.line}\n{size}"))
            except Exception:
                pass
            items += [parent, _info(_capacity_title(f"  {size}"))]
            if moving is not None and group.tier == moving_tier:
                done, total = moving
                items.append(_info(_capacity_title(f"  Moving {int(done)} of {int(total)}")))
                stop = rumps.MenuItem(_capacity_title("  Stop"), callback=lambda _sender: self._on_worktree_trash_stop())
                try:
                    stop._menuitem.setToolTip_(_ns("Stop ends it after the folder in hand."))
                except Exception:
                    pass
                items.append(stop)
            elif group.tier == "safe":
                safe = tuple(group.rows)
                label = _capacity_title(f"  Move {len(safe)} to the Trash…")
                if moving is not None:
                    # Another group's batch runs: one batch at a time, so this move is dimmed.
                    items.append(_info(label))
                else:
                    items.append(rumps.MenuItem(
                        label, callback=lambda _sender, rows=safe: self._on_worktree_trash_tier("safe", rows)))
        return items

    def _worktree_items(self, snapshot: UiSnapshot, indent: str) -> list[Any]:
        """One ``Worktrees`` submenu (SPEC-CAPACITY 14.8) for Glance, Classic and the tail's Mac
        submenu, from :func:`themes.worktrees_view`, the model the Mac tab draws: the groups that
        could lose work (each a submenu of its rows, a click revealing the folder), Can go with
        a Move per row and one for all, In the Trash with Put back, and the rest. Absent while
        the worker publishes no snapshot. Pure over the snapshot: no folder is read here."""
        from .themes import wt_can_reveal, wt_clock, wt_name, wt_row_line, wt_row_parts, wt_size, worktrees_view

        view = worktrees_view(getattr(snapshot, "worktrees", None))
        if view is None:
            return []

        def row_item(row: Any) -> Any:
            line = wt_row_line(row)
            title = _capacity_pair_title("", *wt_row_parts(row), WORKTREE_ROW_TITLE_W)
            if wt_can_reveal(row):
                item = rumps.MenuItem(title, callback=lambda _sender, r=row: self._on_worktree_reveal(r))
            else:
                item = _info(title)
            try:
                item._menuitem.setToolTip_(_ns(line))
            except Exception:
                pass
            return item

        children: list[Any] = []
        children += _capacity_wrapped_items(view.header, "", "label" if view.ok else "warn_text")
        children += _capacity_wrapped_items(view.scope, "")
        children += [_info(_capacity_title(f"! {note}")) for note in view.notes]
        if view.ok:
            children.append(None)
            for group in view.lost:
                sub = _submenu(_capacity_title(group.line), [row_item(r) for r in group.rows])
                _capacity_tint(sub, "warn_text")
                sub._menuitem.setToolTip_(_ns(f"{group.title}: {group.count} with {group.what}, {group.oldest}"))
                children.append(sub)
            if view.lost_none:
                children.append(_info(_capacity_title(view.lost_none[0].upper() + view.lost_none[1:])))
            if view.offered:
                children += [None, _info(_capacity_title(view.offered_title))]
                for row in view.offered:
                    # Two lines, as a leftover's are: the verb and the names, then the size.
                    item = rumps.MenuItem(_capacity_title(f"  Move {wt_name(row)}"),
                                          callback=lambda _sender, r=row: self._on_worktree_trash((r,)))
                    item._menuitem.setToolTip_(_ns(f"{wt_row_line(row)}\nYou are asked first."))
                    children += [item, _info(_capacity_title(f"    {wt_size(row)}"))]
                if len(view.offered) > 1:
                    every = tuple(view.offered)
                    children.append(rumps.MenuItem(
                        _capacity_title(f"  Move all {len(every)} to the Trash"),
                        callback=lambda _sender: self._on_worktree_trash(every)))
                children += _capacity_wrapped_items(view.size_line, "  ")
            elif view.offered_none:
                children += [None, *_capacity_wrapped_items(view.offered_none, "")]
            if view.trashed:
                children += [None, _info(_capacity_title(view.trashed_title))]
                for trashed in view.trashed:
                    children += [rumps.MenuItem(_capacity_title(f"  Put back {wt_name(trashed)}"),
                                                callback=lambda _sender, t=trashed: self._on_worktree_put_back(t)),
                                 _info(_capacity_title(f"    moved {wt_clock(trashed.moved_at)}"))]
            if view.rest is not None:
                children.append(None)
                rest = _submenu(_capacity_title(f"Also  {view.rest.count}"),
                                [*_capacity_wrapped_items(view.rest.what, ""), *[row_item(r) for r in view.rest.rows]])
                rest._menuitem.setToolTip_(_ns(view.rest.what))
                children.append(rest)
        detail = "not read" if view.count is None else str(view.count) + (" · still reading" if view.partial else "")
        parent = _submenu(_capacity_title(f"{indent}Worktrees  {detail}"), children)
        parent._menuitem.setToolTip_(_ns(view.tooltip))
        return [parent]

    def _control_sentence_items(self, room: Any, pad: str, needs: Any = None) -> list[Any]:
        """The start-another sentence (SPEC-CAPACITY 13.4), the model's own words,
        in the model's own tone (:func:`control.sentence_tone`, the one every surface
        reads: review C14); no tone is the menu's plain text. A native title is at
        most 270 pt, which cut most sentences mid-word, so it is wrapped at a space
        onto a second line (the words are not changed, only where the line breaks)
        and kept whole in the tooltip.

        Under it, above the session rows, the needs-you sentence (SPEC-CAPACITY 17.1), wrapped
        the same way, in the warn tone while something needs the person now and plain when only
        blocked sessions are left; nothing when it is empty."""
        from . import control
        from .themes import needs_count, needs_sentence

        start = room.start
        role = _CONTROL_TONE_ROLE.get(control.sentence_tone(start), "label")
        items = _capacity_wrapped_items(str(start.sentence), pad, role)
        said = needs_sentence(needs)
        if said:
            items += _capacity_wrapped_items(said, pad, "warn_text" if needs_count(needs) > 0 else "label")
        return items

    def _control_row_items(self, room: Any, pad: str) -> list[Any]:
        """One line per joined session row: :func:`control.row_cells` through the
        Capacity title fitting (the name is cut first, the figures kept), with
        :func:`control.row_tip` as the tooltip. No row offers a stop (SPEC 13.5)."""
        items: list[Any] = []
        for line in room.sessions:
            item = _info("")
            _control_row_dress(item, line, room, pad)
            items.append(item)
        return items

    def _control_tail_items(self, room: Any, pad: str) -> list[Any]:
        """The helpers folded into one line, then the room's notes (why a cell is a dash)."""
        from . import control

        items: list[Any] = []
        helpers = control.helpers_line(room)
        if helpers:
            items.extend(_capacity_wrapped_items(helpers, pad))
        for note in room.notes:
            items.extend(_capacity_wrapped_items(note, pad))
        return items

    def _control_room_items(self, room: Any, indent: str, *, detail: bool) -> list[Any]:
        """The joined rows for the Mac section: a submenu headed ``Sessions · N`` in a
        glance menu, the rows inline under that heading in the tail's ``Mac`` submenu."""
        from . import control

        heading = control.sessions_heading(room)
        if detail:
            return [_info(_capacity_title(f"{indent}{heading}")),
                    *self._control_row_items(room, indent + "  "),
                    *self._control_tail_items(room, indent + "  ")]
        children = [*self._control_row_items(room, ""), *self._control_tail_items(room, "")]
        if not children:
            children = [_info("No live Claude Code session")]
        return [_submenu(_capacity_title(f"{indent}{heading}"), children)]

    def _capacity_leftover_items(self, rows: Sequence[Any], pad: str) -> list[Any]:
        """The ``Leftovers`` group (SPEC-CAPACITY 12.5): one row per leftover that asks and
        then stops it (``Stop node vitest  1.2 GB``), or force stops it once it is still
        running after a Stop, or reads ``stopping…`` with nothing to click; under each, quieter,
        its evidence (``its session ended 14:02``); and ``Stop all left behind (N)`` when more
        than one proven one waits for a Stop. The class word is in the row's tooltip: the
        first line, with the verb, the label and the size, already fills the 270 pt a native
        title may take, and the evidence fills the second. Built from the rows' Leftovers alone: no
        process is read here, and the worker judges each identity again before any signal."""
        from .capacity import LEFTOVER_PROVEN, fmt_size

        items: list[Any] = []
        proven: list[Any] = []
        for row in rows:
            left = row.leftover
            act = _themes.leftover_action(left)
            if act == "stop":
                verb = "Stop "
                callback: Any = lambda _sender, left=left: self._on_capacity_stop((left,))  # noqa: E731
            elif act == "force":
                verb = "Force stop "
                callback = lambda _sender, left=left: self._on_capacity_force_stop(left)  # noqa: E731
            else:
                verb, callback = "", None
            size = "stopping…" if not act else fmt_size(int(left.footprint or 0))
            item = rumps.MenuItem(_capacity_pair_title(pad, f"{verb}{row.left}", size), callback=callback)
            if row.tip:
                try:
                    item._menuitem.setToolTip_(_ns(row.tip))
                except Exception:
                    pass
            _capacity_tint(item, _CAPACITY_TEXT_ROLE.get(row.tone, "label"))
            items.append(item)
            # The evidence alone. With the class word after it the line passed the menu's width
            # and ended in "· l…"; the word is in the row's tooltip, and the evidence says it
            # anyway ("left by …", "folder deleted", "detached, 79 h").
            parts = [row.note] if row.note else []
            if act == "force":
                parts.insert(0, "still running")  # first: a cut at the menu's width takes the evidence's end
            why = " · ".join(parts)
            if why:
                items.append(_info(_capacity_title(f"{pad}  {why}")))
            if str(left.klass) == LEFTOVER_PROVEN and act == "stop":
                proven.append(left)
        if len(proven) > 1:
            everyone = tuple(proven)
            items.append(rumps.MenuItem(
                _capacity_title(f"{pad}Stop all left behind ({len(everyone)})"),
                callback=lambda _sender: self._on_capacity_stop(everyone),
            ))
        return items

    def _on_capacity_stop(self, leftovers: Sequence[Any]) -> bool:
        """Ask, then hand the identities to the worker (SPEC-CAPACITY 12.4).

        The sheet is built from the Leftovers of the snapshot that drew the row: the AppKit
        thread reads no process. The worker takes a fresh verdict for each identity before it
        signals, so a row drawn a minute ago can name a process that has since gone or changed
        and nothing wrong is stopped. One that a Stop is already under way for is not sent
        again, and several at once are only ever the proven ones ("Stop all", SPEC 4.10): a
        likely, big or detached one is stopped row by row, each with its own sheet. A "no"
        sends nothing. Returns whether the command was sent."""
        from .capacity import LEFTOVER_PROVEN

        lefts = tuple(left for left in leftovers if _themes.leftover_action(left) == "stop")
        if len(lefts) > 1:
            lefts = tuple(left for left in lefts if str(left.klass) == LEFTOVER_PROVEN)
        if not lefts:
            return False
        if len(lefts) == 1:
            title, message, ok = _themes.capacity_stop_sheet(lefts[0])
        else:
            title, message, ok = _themes.capacity_stop_all_sheet(lefts)
        if not self._confirm_cb(title, message, ok):
            _log(f"capacity stop declined: {_themes.capacity_name(lefts[0].label)}"
                 + (f" and {len(lefts) - 1} more" if len(lefts) > 1 else ""))
            return False
        self._worker.submit(_CMD_CAPACITY_STOP, tuple((int(left.pid), int(left.start_us)) for left in lefts))
        return True

    def _on_capacity_force_stop(self, leftover: Any) -> bool:
        """Ask, then hand one identity to the worker for a force stop. Offered only for a
        leftover still running after a Stop: Force stop is the second, separately confirmed
        step (SPEC-CAPACITY 4.10), never the first. Returns whether the command was sent."""
        if leftover is None or _themes.leftover_action(leftover) != "force":
            return False
        title, message, ok = _themes.capacity_force_stop_sheet(leftover)
        if not self._confirm_cb(title, message, ok):
            _log(f"capacity force stop declined: {_themes.capacity_name(leftover.label)}")
            return False
        self._worker.submit(_CMD_CAPACITY_FORCE_STOP, (int(leftover.pid), int(leftover.start_us)))
        return True

    def _on_session_end(self, line: Any) -> bool:
        """Ask, then hand one idle session's identity to the worker (SPEC-CAPACITY 15.6).

        Offered only for a row of the published room whose ``can_end`` is true, with a known
        identity. The sheet is built from that row alone: the AppKit thread reads no process
        and no file. The worker reads the registry and the process table again before the one
        SIGTERM, so a row drawn a minute ago that has since started working is refused. A "no"
        sends nothing and writes one line with no name. Returns whether the command was sent."""
        if line is None or not bool(getattr(line, "can_end", False)):
            return False
        ident = _session_end_identity((getattr(line, "pid", None), getattr(line, "start_us", None)))
        if ident is None:
            return False
        room = self.snapshot().control
        at = getattr(room, "built_at", None) if room is not None else None
        title, message, ok = _themes.session_end_sheet(line, at=at)
        if not self._confirm_cb(title, message, ok):
            _log("session end declined")
            return False
        self._worker.submit(_CMD_SESSION_END, ident)
        return True

    def _on_session_open_folder(self, line: Any) -> bool:
        """Send one session row's identity to the worker to show its folder (SPEC-CAPACITY 18.1).

        Asks nothing (it moves and sends nothing). Only ``(pid, start_us, session_id)`` goes:
        the AppKit thread reads no file, and the row holds no path to send. A row with no
        session id sends nothing, since nothing would tie the click to one session. The worker
        reads the registry again and shows nothing for a session that ended or changed.
        Returns whether the command was sent."""
        if line is None:
            return False
        ident = _session_open_identity((getattr(line, "pid", None), getattr(line, "start_us", None),
                                        getattr(line, "session_id", None)))
        if ident is None:
            return False
        self._worker.submit(_CMD_SESSION_OPEN_FOLDER, ident)
        return True

    def _on_pick_worktree_root(self) -> bool:
        """Choose the worktree search root with the system's folder picker (SPEC-CAPACITY 18.2).
        **AppKit thread.** The picker is :attr:`_folder_picker` (a seam tests replace). A
        cancel, or anything but an absolute path, changes nothing. A choice is stored as
        ``worktree_root``, exactly as the picker gave it (a trailing space is part of a macOS
        folder name), through :meth:`_set_setting_from_theme`, the writer every Settings
        control uses, and the worker's ``worktree_root`` change starts the worktrees read again.
        Its log line names the folder by its own name. Returns whether a choice was stored."""
        picker = getattr(self, "_folder_picker", None) or _pick_folder
        try:
            chosen = picker()
        except Exception as exc:
            _log(f"worktree root: the picker failed ({type(exc).__name__})")
            return False
        # Stored exactly as chosen, never stripped: macOS allows a folder name that ends in a
        # space, and a strip would store its sibling, which the worktrees read then walks.
        if not isinstance(chosen, str) or not chosen or not os.path.isabs(chosen):
            _log("worktree root: nothing chosen")
            return False
        from .capacity import place_for

        self._set_setting_from_theme("worktree_root", chosen)
        _log(f"worktree root: chose {place_for(chosen)}")
        return True

    def _on_app_action(self, offer: Any, kind: str) -> bool:
        """Ask, then hand one app's identity to the worker (SPEC-CAPACITY 16.3).

        Offered only for an offer of the published snapshot whose ``can_quit`` (or
        ``can_restart``) is true and whose identity is whole. The sheet is built from that offer
        alone: the AppKit thread lists no app and reads no process. The worker lists the
        running apps again before anything is sent, so an app that restarted since the row was
        drawn is refused. A "no" sends nothing and writes one line with no name."""
        restart = kind == "restart"
        if offer is None or not bool(getattr(offer, "can_restart" if restart else "can_quit", False)):
            return False
        ident = _app_identity((getattr(offer, "bundle_id", None), getattr(offer, "pid", None),
                               getattr(offer, "launched_at", None)))
        if ident is None:
            return False
        sheet = _themes.app_restart_sheet if restart else _themes.app_quit_sheet
        title, message, ok = sheet(offer)
        if not self._confirm_cb(title, message, ok):
            _log(f"app {kind} declined")
            return False
        self._worker.submit(_CMD_APP_RESTART if restart else _CMD_APP_QUIT, ident)
        return True

    def _on_app_quit(self, offer: Any) -> bool:
        return self._on_app_action(offer, "quit")

    def _on_app_restart(self, offer: Any) -> bool:
        return self._on_app_action(offer, "restart")

    def _on_app_open(self, offer: Any) -> bool:
        """Send one offer's bundle id to the worker to open that app (SPEC-CAPACITY 19.3). Asks
        nothing: opening an app ends nothing. Only the bundle id goes, never a path; the worker
        opens it only while a published offer names it and it is running. Returns whether the
        command was sent."""
        bundle = _app_open_bundle(getattr(offer, "bundle_id", None))
        if bundle is None:
            return False
        self._worker.submit(_CMD_APP_OPEN, bundle)
        return True

    def _on_worktree_trash(self, rows: Sequence[Any]) -> bool:
        """Ask, then hand the tokens to the worker (SPEC-CAPACITY 14.5).

        The sheet is built from the rows of the snapshot that drew them: the AppKit thread reads
        no folder. Only offered rows are sent, each once, and exactly those the sheet named; the
        worker judges each folder again before it moves, so a row drawn a minute ago that has
        since changed is kept. A "no" sends nothing and writes one short line. Returns whether
        the command was sent."""
        seen: set[str] = set()
        offered: list[Any] = []
        for row in rows:
            token = str(getattr(row, "token", "") or "")
            if bool(getattr(row, "offered", False)) and token.startswith("wt:") and token not in seen:
                seen.add(token)
                offered.append(row)
        if not offered:
            return False
        if len(offered) == 1:
            title, message, ok = _themes.worktree_trash_sheet(offered[0])
        else:
            title, message, ok = _themes.worktree_trash_all_sheet(offered)
        if not self._confirm_cb(title, message, ok):
            _log(f"worktrees: move declined: {_themes.wt_name(offered[0])}"
                 + (f" and {len(offered) - 1} more" if len(offered) > 1 else ""))
            return False
        self._worker.submit(_CMD_WORKTREE_TRASH, tuple(str(row.token) for row in offered))
        return True

    def _on_worktree_trash_tier(self, tier: str, rows: Sequence[Any]) -> bool:
        """Ask, then hand one tier's tokens to the worker (SPEC-CAPACITY 15.2, 15.4).

        Only the rows whose own tier is *tier* are kept, each token once and only one of the
        shape :func:`worktrees.token_for` gives; the sheet is built from exactly those rows and,
        on yes, exactly their tokens go in a ``TrashAsk`` that allows *tier* alone. So a row of
        another tier that rode along in *rows* can neither be named in the sheet nor moved, and
        the worker refuses ``tier_changed`` for one whose tier moved since the snapshot. An
        empty or unknown tier is refused, and so is ``work`` for more than one row: a folder
        that holds work goes one at a time, after a sheet about that folder. A "no" sends
        nothing and writes one short line. Returns whether the command was sent."""
        from .worktrees import WORKTREE_TIERS
        from .worktrees_job import TrashAsk

        tier = str(tier or "")
        if tier not in WORKTREE_TIERS:
            return False
        seen: set[str] = set()
        chosen: list[Any] = []
        for row in rows:
            token = str(getattr(row, "token", "") or "")
            if str(getattr(row, "tier", "") or "") != tier or token in seen:
                continue
            if not _worktree_token_ok(token):
                continue
            seen.add(token)
            chosen.append(row)
        if not chosen or (tier == "work" and len(chosen) != 1):
            return False
        if tier == "work":
            title, message, ok = _themes.worktree_trash_one_sheet(chosen[0])
        else:
            title, message, ok = _themes.worktree_trash_tier_sheet(tier, chosen)
        if not self._confirm_cb(title, message, ok):
            _log(f"worktrees: move of {len(chosen)} {tier} declined")
            return False
        tokens = tuple(str(row.token) for row in chosen)
        if len(chosen) == 1:
            # One folder's Move carries the stamp of the row that was drawn (its creation time):
            # git reuses the token's admin folder for the next worktree of that name, and only
            # the stamp tells that folder from the one the person agreed to. A row with no stamp
            # sends None, which the move refuses.
            ask = TrashAsk(tokens, allow=(tier,), expect_created=getattr(chosen[0], "created", None))
        else:
            ask = TrashAsk(tokens, allow=(tier,))
        self._worker.submit(_CMD_WORKTREE_TRASH, ask)
        return True

    def _on_worktree_trash_one(self, row: Any) -> bool:
        """Ask, then hand one row's token to the worker with its own tier as the only one
        allowed: :func:`themes.worktree_trash_one_sheet` says what that folder holds (for a
        ``work`` row, what exists only there). A row in no tier (kept) is refused. Returns
        whether the command was sent."""
        tier = str(getattr(row, "tier", "") or "") if row is not None else ""
        if not tier:
            return False
        return self._on_worktree_trash_tier(tier, (row,))

    def _on_worktree_trash_stop(self) -> bool:
        """End the batch that is moving, after the folder in hand. No sheet: a stop moves
        nothing, and every folder already moved keeps its Put back. Returns True (sent)."""
        self._worker.submit(_CMD_WORKTREE_TRASH_STOP, None)
        return True

    def _on_worktree_put_back(self, item: Any) -> bool:
        """Ask, then hand one trashed worktree's token to the worker, which checks that the Trash
        still holds it, that git still lists it and that its old place is free before it moves
        it back. Returns whether the command was sent."""
        token = str(getattr(item, "token", "") or "")
        if not token.startswith("wt:"):
            return False
        title, message, ok = _themes.worktree_put_back_sheet(item)
        if not self._confirm_cb(title, message, ok):
            _log(f"worktrees: put back declined: {_themes.wt_name(item)}")
            return False
        self._worker.submit(_CMD_WORKTREE_PUT_BACK, token)
        return True

    def _on_worktree_reveal(self, row: Any) -> bool:
        """Show one row's folder in Finder through the worker, by its token. It changes nothing,
        so nothing is asked; a row whose folder is gone has nothing to show."""
        if not _themes.wt_can_reveal(row):
            return False
        self._worker.submit(_CMD_WORKTREE_REVEAL, str(row.token))
        return True

    def _after_menu(self, fn: Callable[[], Any]) -> None:
        """Run *fn* once the open menu has closed.

        A theme block's action runs inside the menu's tracking loop; a modal sheet there would
        sit on top of a menu that is still open. A rumps timer is scheduled in the default run
        loop mode only, which does not run while a menu tracks, so it fires right after the
        menu closes. A test replaces this with an immediate call."""
        pending: list[Any] = getattr(self, "_after_menu_pending", None) or []
        self._after_menu_pending = pending  # a reference, so the timer lives until it fires

        def fire(timer: Any) -> None:
            timer.stop()
            if timer in pending:
                pending.remove(timer)
            fn()

        timer = rumps.Timer(fire, 0.05)
        pending.append(timer)
        timer.start()

    def _on_open_activity_monitor(self, _sender: Any) -> None:
        _open_activity_monitor_async()

    def _pin_submenu(
        self,
        row: "fleet.SessionRow",
        snapshot: UiSnapshot,
        names: dict[int, str],
    ) -> rumps.MenuItem:
        """One session row, as a submenu that can pin its directory.

        The pin targets the DIRECTORY, not the process: nothing here can move a
        running session onto another account (that needs a relaunch), and the
        submenu says which account each choice would take effect for.
        """
        children: list[Any] = [_info(row.cwd or "(no directory reported)")]
        if not row.cwd:
            # Nothing to pin: a pin needs the directory the session reported.
            children.append(_info("Pin directory to   (no directory reported)"))
            children.append(_info("Unpin directory   (not pinned)"))
            return _submenu(_session_row_label(row, names), children)
        targets = [
            account
            for account in snapshot.accounts
            if account.vendor == VENDOR_CLAUDE and getattr(account, "switchable", True)
        ]
        pin_children: list[Any] = []
        for account in targets:
            label = f"{account.slot} {_display_name(account)}"
            if account.is_active:
                # `cswap run N` on the account that is already the default
                # login execs plain `claude` on the default profile: the pin is
                # real, the isolation is not, until the login moves.
                label = f"{label}   (default login — launches unpinned)"
            pin_children.append(
                rumps.MenuItem(label, callback=self._make_pin_callback(row.cwd, account.slot))
            )
        if not pin_children:
            pin_children.append(_info("No switchable accounts"))
        children.append(_submenu("Pin directory to", pin_children))
        # `pinned_here` was decided on the worker: resolving a path is a
        # syscall, and this runs on the AppKit main thread (SPEC 2.3).
        if row.pinned_here:
            children.append(
                rumps.MenuItem("Unpin directory", callback=self._make_unpin_callback(row.cwd))
            )
        else:
            children.append(_info("Unpin directory   (not pinned)"))
        return _submenu(_session_row_label(row, names), children)

    def _make_pin_callback(self, cwd: str, slot: int) -> Callable[[Any], None]:
        def callback(_sender: Any) -> None:
            self._worker.submit(_CMD_MAP_DIR, (cwd, slot))

        return callback

    def _make_unpin_callback(self, cwd: str) -> Callable[[Any], None]:
        def callback(_sender: Any) -> None:
            self._worker.submit(_CMD_UNMAP_DIR, cwd)

        return callback

    def _problem_items(self, snapshot: UiSnapshot) -> list[rumps.MenuItem]:
        """Background failures as menu lines - never a crash, never silence."""
        items: list[rumps.MenuItem] = []
        for text in snapshot.wiring_errors:
            items.append(_info(f"! {text[:MAX_ERROR_CHARS]}"))
        # A vendor module that is *absent* is silent (a Claude-only install is
        # not broken); one that imported and then failed to yield a source is
        # a broken feature and says so.
        for text in self._worker.source_errors:
            items.append(_info(f"! {text[:MAX_ERROR_CHARS]}"))
        if snapshot.accounts_error:
            items.append(_info(f"! accounts: {snapshot.accounts_error}"))
        if snapshot.cost_error:
            items.append(_info(f"! cost: {snapshot.cost_error}"))
        # The history mirror is a feature, not the widget: its failures are
        # lines here, never an exception in the cost job (roadmap item 8).
        for text in self._worker.history_errors:
            items.append(_info(f"! {text[:MAX_ERROR_CHARS]}"))
        # Same rule for the dashboard: a page the user asked for and did not
        # get says why (roadmap item 9).
        if self._worker.dashboard_error:
            items.append(_info(f"! {self._worker.dashboard_error[:MAX_ERROR_CHARS]}"))
        return items

    def _switch_account_submenu(
        self, snapshot: UiSnapshot, *, reset_style: str = "classic"
    ) -> rumps.MenuItem:
        """``Switch account ▸`` - every target, with what to choose by.

        Pseudo-accounts live in `quota_rows` and never reach here; the
        `switchable` test inside :func:`_switch_targets` is the belt to that
        structural braces.
        """
        targets = _switch_targets(snapshot.accounts)
        width = min(max((len(_display_name(row)) for row in targets), default=8), 16)
        now = self._now()
        children: list[Any] = [
            rumps.MenuItem(
                _switch_target_label(row, name_width=width, reset_style=reset_style, now=now),
                callback=self._make_switch_callback(row),
            )
            for row in targets
        ]
        if not children:
            children.append(_info("No other accounts"))
        return _submenu("Switch account", children)

    def _settings_submenu(self, snapshot: UiSnapshot) -> rumps.MenuItem:
        settings = snapshot.settings
        # A vendor with nothing to show contributes no settings either: a
        # Claude-only machine sees the pre-Codex Settings menu exactly.
        # Availability, NOT existence of the source object - `__main__.build()`
        # constructs a CodexIndexer unconditionally, so `extra_sources` is
        # non-empty even where there is no ~/.codex, and the machine that has
        # no Codex was being offered a "Codex tracking" switch, a "Codex weekly
        # percentage" title toggle and a diagnostics path that does not exist.
        has_vendors = bool(snapshot.quota_rows) or bool(self._worker.available_vendors)
        compact_on = bool(settings.get("title_compact", SETTINGS_DEFAULTS["title_compact"]))
        title_children: list[Any] = [
            # First, and separated from the component list below it, because it
            # is not a component: with compact on, every one of those toggles
            # is inert (roadmap item 16).
            _check(
                rumps.MenuItem(
                    _COMPACT_TITLE_LABEL
                    + (_AUTO_COMPACT_SUFFIX if self._auto_compact and not compact_on else ""),
                    callback=self._make_setting_toggle("title_compact"),
                ),
                compact_on,
            ),
            self._header_view_submenu(settings, label="Header View"),
            self._header_icon_submenu(settings, label="Header Icon"),
            None,
        ]
        title_children += [
            _check(
                rumps.MenuItem(label, callback=self._make_setting_toggle(key)),
                bool(settings.get(key, SETTINGS_DEFAULTS.get(key, True))),
            )
            for key, label in _TITLE_TOGGLES
            if has_vendors or key not in _VENDOR_TITLE_TOGGLES
        ]
        children: list[Any] = [
            _submenu("Title", title_children),
            None,
            _submenu(
                f"Lookback: {settings['lookback_days']} days",
                [
                    _check(
                        rumps.MenuItem(
                            f"{days} days", callback=self._make_setting_value("lookback_days", days)
                        ),
                        settings["lookback_days"] == days,
                    )
                    for days in _LOOKBACK_CHOICES
                ],
            ),
            _submenu(
                f"Account refresh: {_duration_label(int(settings['ui_interval_seconds']))}",
                [
                    _check(
                        rumps.MenuItem(
                            _duration_label(secs),
                            callback=self._make_setting_value("ui_interval_seconds", secs),
                        ),
                        int(settings["ui_interval_seconds"]) == secs,
                    )
                    for secs in _UI_INTERVAL_CHOICES
                ],
            ),
            _submenu(
                f"Cost scan: {_duration_label(int(settings['cost_interval_seconds']))}",
                [
                    _check(
                        rumps.MenuItem(
                            _duration_label(secs),
                            callback=self._make_setting_value("cost_interval_seconds", secs),
                        ),
                        int(settings["cost_interval_seconds"]) == secs,
                    )
                    for secs in _COST_INTERVAL_CHOICES
                ],
            ),
            None,
        ]
        codex_children: list[Any] = []
        if has_vendors:
            codex_on = bool(settings.get("codex_tracking_enabled", True))
            codex_children.append(
                _check(
                    rumps.MenuItem(
                        self._switch_label(f"{vendor_label(VENDOR_CODEX)} tracking", codex_on),
                        callback=self._make_setting_toggle("codex_tracking_enabled"),
                    ),
                    codex_on,
                )
            )
            codex_children.append(self._codex_tier_submenu(settings))
        # The live per-account controls (SPEC-CODEX 6) appear once the registry
        # file exists - i.e. once `codex_accounts adopt` has run. Before that
        # there is nothing for them to act on: a "Codex live quota" switch with
        # no credential behind it would be a control that cannot change
        # anything, and an accounts submenu would be empty. A machine that
        # never onboards sees the pre-SPEC-CODEX-6 Settings menu, byte for byte.
        #
        # Gated on the registry ALONE, not on `has_vendors`: that flag answers
        # "is there a Codex corpus / are there rows", and the live source is
        # unavailable until this very switch is turned on. Requiring it would
        # have made the switch its own precondition - the only way to enable
        # live quota on a machine with credentials but no ~/.codex/sessions
        # would have been to hand-edit settings.json.
        if _codex_registry_present():
            live_on = bool(settings.get("codex_live_quota_enabled", False))
            codex_children.append(
                _check(
                    rumps.MenuItem(
                        self._switch_label(f"{vendor_label(VENDOR_CODEX)} live quota", live_on),
                        callback=self._make_setting_toggle("codex_live_quota_enabled"),
                    ),
                    live_on,
                )
            )
            if live_on:
                # CX-4: the only control over OAuth refresh used to be a
                # hand-edit, and its off default let every widget token lapse.
                refresh_on = bool(
                    settings.get(
                        "codex_refresh_enabled", SETTINGS_DEFAULTS["codex_refresh_enabled"]
                    )
                )
                codex_children.append(
                    _check(
                        rumps.MenuItem(
                            "Refresh Codex logins automatically",
                            callback=self._make_setting_toggle("codex_refresh_enabled"),
                        ),
                        refresh_on,
                    )
                )
            fleet_on = bool(
                settings.get(
                    "codex_fleet_line_enabled", SETTINGS_DEFAULTS["codex_fleet_line_enabled"]
                )
            )
            codex_children.append(
                _check(
                    rumps.MenuItem(
                        self._switch_label("Codex fleet line", fleet_on),
                        callback=self._make_setting_toggle("codex_fleet_line_enabled"),
                    ),
                    fleet_on,
                )
            )
            pace_on = bool(
                settings.get(
                    "codex_pace_forecast_enabled",
                    SETTINGS_DEFAULTS["codex_pace_forecast_enabled"],
                )
            )
            codex_children.append(
                _check(
                    rumps.MenuItem(
                        self._switch_label("Codex pace forecast", pace_on),
                        callback=self._make_setting_toggle("codex_pace_forecast_enabled"),
                    ),
                    pace_on,
                )
            )
            extra_limits_on = bool(
                settings.get(
                    "codex_show_extra_limits",
                    SETTINGS_DEFAULTS["codex_show_extra_limits"],
                )
            )
            codex_children.append(
                _check(
                    rumps.MenuItem(
                        self._switch_label("Codex extra rate limits", extra_limits_on),
                        callback=self._make_setting_toggle("codex_show_extra_limits"),
                    ),
                    extra_limits_on,
                )
            )
            codex_children.append(self._codex_accounts_submenu(snapshot))
        # The Accounts block's per-model fleet line (F4) had only a hand-edit of
        # settings.json as its off switch. Drawn only while some claude-swap
        # slot reports a scoped window - the only case in which the line can
        # appear - and named after that window when there is exactly one.
        scoped_names = list(
            dict.fromkeys(name for row in snapshot.accounts for name, _pct in row.scoped_windows)
        )
        if scoped_names:
            scoped_on = bool(
                settings.get(
                    "scoped_fleet_line_enabled", SETTINGS_DEFAULTS["scoped_fleet_line_enabled"]
                )
            )
            scoped_label = (
                f"{scoped_names[0]} fleet line" if len(scoped_names) == 1 else "Model fleet line"
            )
            codex_children.insert(
                0,
                _check(
                    rumps.MenuItem(
                        self._switch_label(scoped_label, scoped_on),
                        callback=self._make_setting_toggle("scoped_fleet_line_enabled"),
                    ),
                    scoped_on,
                ),
            )
        # Directly under `Title`, where the vendor switch has always been.
        children[1:1] = codex_children
        # Design 3: Theme sits right under Title - it is the other "how does
        # the menu look" control, and it replaces design wave 2's classic
        # toggle (Classic is one of its five choices).
        children.insert(1, self._theme_submenu(settings))
        children.insert(2, self._header_view_submenu(settings))
        children.insert(3, self._header_icon_submenu(settings))
        children.insert(4, self._belkins_submenu(snapshot))
        autoswitch_on = bool(snapshot.autoswitch_enabled)
        children.append(
            _check(
                rumps.MenuItem(
                    self._switch_label("Auto-switch", autoswitch_on),
                    callback=self._on_toggle_autoswitch,
                ),
                autoswitch_on,
            )
        )
        cost_on = bool(settings.get("cost_tracking_enabled", True))
        children.append(
            _check(
                rumps.MenuItem(
                    self._switch_label("Cost tracking", cost_on),
                    callback=self._on_toggle_cost_tracking,
                ),
                cost_on,
            )
        )
        audit_on = bool(
            settings.get("self_audit_enabled", SETTINGS_DEFAULTS["self_audit_enabled"])
        )
        children.append(
            _check(
                rumps.MenuItem(
                    self._switch_label("Self-audit", audit_on),
                    callback=self._make_setting_toggle("self_audit_enabled"),
                ),
                audit_on,
            )
        )
        # Worker-cached, never a disk read on the AppKit thread (SPEC 2.3), and
        # absent until an audit has actually run - a line claiming an audit that
        # never happened would be worse than no line.
        audit_status = self._worker.audit_status_label()
        if audit_status:
            children.append(_info(f"  {audit_status}"))
        # Roadmap item 6. This one is a PRIVACY control, not a convenience: it
        # is the only feature that writes a name out of a transcript (one path
        # component) to disk, and a default-on switch a user can only reach by
        # hand-editing settings.json is not a switch they have.
        by_project_on = bool(
            settings.get(
                "cost_by_project_enabled", SETTINGS_DEFAULTS["cost_by_project_enabled"]
            )
        )
        children.append(
            _check(
                rumps.MenuItem(
                    self._switch_label("Cost by project", by_project_on),
                    callback=self._make_setting_toggle("cost_by_project_enabled"),
                ),
                by_project_on,
            )
        )
        # Next to Self-audit because it is the other cost-side switch, and
        # gated on the same thing the Export items are: with no scanner, store
        # or price table there is nothing to mirror, and a machine that shows
        # "cost modules are not wired" must not also offer to switch off a
        # mirror of them (roadmap item 8's off switch, given a control).
        if self._worker.cost_available:
            history_on = bool(
                settings.get("history_enabled", SETTINGS_DEFAULTS["history_enabled"])
            )
            children.append(
                _check(
                    rumps.MenuItem(
                        self._switch_label("History (beyond lookback)", history_on),
                        callback=self._make_setting_toggle("history_enabled"),
                    ),
                    history_on,
                )
            )
        dash_on = bool(settings.get("dashboard_enabled", SETTINGS_DEFAULTS["dashboard_enabled"]))
        children.append(
            _check(
                rumps.MenuItem(
                    self._switch_label("HTML dashboard", dash_on),
                    callback=self._make_setting_toggle("dashboard_enabled"),
                ),
                dash_on,
            )
        )
        upd_chk_on = bool(
            settings.get("update_check_enabled", SETTINGS_DEFAULTS["update_check_enabled"])
        )
        children.append(
            _check(
                rumps.MenuItem(
                    self._switch_label("Auto-check updates", upd_chk_on),
                    callback=self._make_setting_toggle("update_check_enabled"),
                ),
                upd_chk_on,
            )
        )
        unpriced_min = int(
            settings.get(
                "unpriced_alert_min_tokens",
                SETTINGS_DEFAULTS["unpriced_alert_min_tokens"],
            )
        )
        children.append(
            _submenu(
                f"Unpriced alert min: {format_tokens(unpriced_min)} tok",
                [
                    _check(
                        rumps.MenuItem(
                            f"{tok:,} tokens",
                            callback=self._make_setting_value("unpriced_alert_min_tokens", tok),
                        ),
                        unpriced_min == tok,
                    )
                    for tok in _UNPRICED_ALERT_CHOICES
                ],
            )
        )
        children.append(self._notifications_submenu(snapshot))
        if self._worker.supports_index_rebuild():
            children.append(rumps.MenuItem("Rebuild cost index", callback=self._on_rebuild_index))
        # Only with a backup on disk to restore (roadmap item 17). The answer
        # comes from the worker's cache, never from a directory listing on the
        # AppKit thread, and an item that cannot act is not drawn at all - the
        # menu's standing rule.
        if self._worker.last_state_backup is not None:
            children.append(
                rumps.MenuItem(_RESTORE_BACKUP_LABEL, callback=self._on_restore_backup)
            )
        children.append(rumps.MenuItem("Reveal settings.json", callback=self._on_reveal_settings))
        children.append(None)
        children.extend(self._diagnostic_items(snapshot))
        return _submenu("Settings", children)

    def _header_view_submenu(
        self, settings: dict[str, Any], *, label: str = "Header View"
    ) -> rumps.MenuItem:
        """``Header View ▸`` — choose a rich menu-bar preset or custom toggles."""
        compact_on = bool(settings.get("title_compact", False))
        current = str(settings.get("title_view", "standard") or "standard")
        if compact_on and current == "standard":
            current = "compact"
        return _submenu(
            label,
            [
                _check(
                    rumps.MenuItem(
                        _HEADER_VIEW_LABELS.get(view, view),
                        callback=self._make_header_view_choice(view),
                    ),
                    current == view,
                )
                for view in SETTINGS_CHOICES["title_view"]
            ],
        )

    def _make_header_view_choice(self, view: str) -> Callable[[Any], None]:
        """Switch ``title_view`` preset and sync matching ``title_show_*`` flags."""

        def callback(_sender: Any) -> None:
            self._apply_header_view_choice(view, rebuild=True)

        return callback

    def _apply_header_view_choice(self, view: str, *, rebuild: bool = True) -> None:
        self._auto_compact = False
        self._auto_icon_only = False
        self._title_hidden_streak = 0
        snapshot = self.snapshot()
        updates: dict[str, Any] = {
            "title_view": view,
            "title_compact": (view == "compact"),
        }
        if view == "full":
            updates.update(
                {
                    "title_show_alias": True,
                    "title_show_five_hour_pct": True,
                    "title_show_seven_day_pct": True,
                    "title_show_scoped_pct": True,
                    "title_show_codex_pct": True,
                    "title_show_cost": True,
                    "title_show_tokens": False,
                    "title_show_companion": False,
                    "title_show_coins": False,
                    "title_show_boss": False,
                }
            )
        elif view == "companion":
            updates.update(
                {
                    "title_show_alias": False,
                    "title_show_five_hour_pct": True,
                    "title_show_seven_day_pct": False,
                    "title_show_scoped_pct": False,
                    "title_show_codex_pct": False,
                    "title_show_cost": False,
                    "title_show_tokens": False,
                    "title_show_companion": True,
                    "title_show_coins": True,
                    "title_show_boss": False,
                }
            )
        elif view == "raid":
            updates.update(
                {
                    "title_show_alias": False,
                    "title_show_five_hour_pct": True,
                    "title_show_seven_day_pct": False,
                    "title_show_scoped_pct": False,
                    "title_show_codex_pct": False,
                    "title_show_cost": False,
                    "title_show_tokens": False,
                    "title_show_companion": True,
                    "title_show_coins": False,
                    "title_show_boss": True,
                }
            )
        elif view == "cost":
            updates.update(
                {
                    "title_show_alias": True,
                    "title_show_five_hour_pct": True,
                    "title_show_seven_day_pct": False,
                    "title_show_scoped_pct": False,
                    "title_show_codex_pct": False,
                    "title_show_cost": True,
                    "title_show_tokens": True,
                    "title_show_companion": False,
                    "title_show_coins": False,
                    "title_show_boss": False,
                }
            )
        new_settings = normalize_settings({**snapshot.settings, **updates})
        if rebuild:
            self._optimistic(settings=new_settings)
        else:
            snapshot.settings.update(new_settings)
            with self._lock:
                self._snapshot = replace(self._snapshot, settings=snapshot.settings)
            self._sync_status_icon(self._snapshot)
            self.title = self.render_title(self._snapshot)
            self._apply_title_attributes(self._snapshot)
        for k, v in updates.items():
            self._worker.submit(_CMD_SET_SETTING, (k, v))

    def _header_icon_submenu(
        self, settings: dict[str, Any], *, label: str = "Header Icon"
    ) -> rumps.MenuItem:
        """``Header Icon ▸`` — pick menu-bar icon (Lightning, Companion Sprite, Crown, etc.)."""
        show_icon = bool(settings.get("title_show_icon", True))
        current = str(settings.get("title_icon_style", "bolt") or "bolt")
        if not show_icon:
            current = "none"
        return _submenu(
            label,
            [
                _check(
                    rumps.MenuItem(
                        _HEADER_ICON_LABELS.get(style, style),
                        callback=self._make_header_icon_choice(style),
                    ),
                    current == style,
                )
                for style in SETTINGS_CHOICES["title_icon_style"]
            ],
        )

    def _make_header_icon_choice(self, style: str) -> Callable[[Any], None]:
        def callback(_sender: Any) -> None:
            self._apply_header_icon_choice(style, rebuild=True)

        return callback

    def _apply_header_icon_choice(self, style: str, *, rebuild: bool = True) -> None:
        self._auto_compact = False
        self._auto_icon_only = False
        self._title_hidden_streak = 0
        snapshot = self.snapshot()
        show_icon = style != "none"
        updates: dict[str, Any] = {
            "title_icon_style": style,
            "title_show_icon": show_icon,
        }
        new_settings = normalize_settings({**snapshot.settings, **updates})
        if rebuild:
            self._optimistic(settings=new_settings)
        else:
            snapshot.settings.update(new_settings)
            with self._lock:
                self._snapshot = replace(self._snapshot, settings=snapshot.settings)
            self._sync_status_icon(self._snapshot)
            self.title = self.render_title(self._snapshot)
            self._apply_title_attributes(self._snapshot)
        for k, v in updates.items():
            self._worker.submit(_CMD_SET_SETTING, (k, v))

    def _belkins_submenu(self, snapshot: UiSnapshot) -> rumps.MenuItem:
        """``Belkins Cyber-Forge ▸`` — Hub View Style, Companion animations, stage morphing, Vault relics, and Boss strike."""
        settings = snapshot.settings
        cur_hub = str(settings.get("belkins_hub_view", "luxury") or "luxury")
        hub_labels = {
            "luxury": "✨ Luxury Minimal (Default)",
            "detailed": "⚡ Full Party (Detailed 2-Line)",
            "bento": "⊞ 2×2 Bento Tiles (Compact)",
            "cleanmymac": "🛡️ CleanMyMac Indigo Glass",
        }
        hub_items = [
            _check(
                rumps.MenuItem(
                    hub_labels.get(mode, mode),
                    callback=self._make_setting_value("belkins_hub_view", mode),
                ),
                cur_hub == mode,
            )
            for mode in SETTINGS_CHOICES.get("belkins_hub_view", ("luxury", "detailed", "bento", "cleanmymac"))
        ]
        anim_on = bool(
            settings.get("belkins_animations_enabled", SETTINGS_DEFAULTS["belkins_animations_enabled"])
        )
        tail_on = bool(
            settings.get("belkins_native_tail", SETTINGS_DEFAULTS["belkins_native_tail"])
        )
        slim_on = bool(
            settings.get("belkins_slim_hero", SETTINGS_DEFAULTS["belkins_slim_hero"])
        )
        hotkeys_on = bool(
            settings.get("global_hotkeys_enabled", SETTINGS_DEFAULTS["global_hotkeys_enabled"])
        )
        children: list[Any] = [
            _submenu(f"Hub View: {hub_labels.get(cur_hub, cur_hub)}", hub_items),
            _check(
                rumps.MenuItem(
                    self._switch_label("Slim Hero banner", slim_on),
                    callback=self._make_setting_toggle("belkins_slim_hero"),
                ),
                slim_on,
            ),
            _check(
                rumps.MenuItem(
                    self._switch_label("Classic menu tail", tail_on),
                    callback=self._make_setting_toggle("belkins_native_tail"),
                ),
                tail_on,
            ),
            _check(
                rumps.MenuItem(
                    self._switch_label("Idle animations", anim_on),
                    callback=self._make_setting_toggle("belkins_animations_enabled"),
                ),
                anim_on,
            ),
            _check(
                rumps.MenuItem(
                    self._switch_label("Global hotkeys (⌃⌥B / ⌃⌥U)", hotkeys_on),
                    callback=self._make_setting_toggle("global_hotkeys_enabled"),
                ),
                hotkeys_on,
            ),
        ]
        try:
            from .belkins_game import (
                EVOLUTION_LINE,
                SHOP_CATALOG,
                companion_from_snapshot,
                select_companion_stage,
                strike_raid_boss,
                toggle_or_buy_shop_item,
            )

            comp = companion_from_snapshot(snapshot)
            stage_items: list[Any] = []
            for st in EVOLUTION_LINE:
                unlocked = comp.level >= st.min_level
                active_st = comp.stage.stage == st.stage
                lbl = f"Stage {st.stage}: {st.name} ({st.passive})"
                if not unlocked:
                    lbl += f" — unlocks Lv.{st.min_level}"

                def _morph_cb(_sender: Any, s_num: int = st.stage, lvl: int = comp.level) -> None:
                    select_companion_stage(s_num, lvl)
                    self.rebuild_menu()

                stage_items.append(
                    _check(
                        rumps.MenuItem(lbl, callback=_morph_cb if unlocked else None),
                        active_st,
                    )
                )
            children.append(_submenu(f"Companion Form: {comp.stage.name}", stage_items))

            vault_items: list[Any] = []
            owned_slugs = {it.slug for it in comp.shop_items if it.owned}
            eq_slugs = set(comp.equipped_items)
            for item_spec in SHOP_CATALOG:
                is_eq = item_spec.slug in eq_slugs
                is_own = item_spec.slug in owned_slugs
                status_tag = "EQUIPPED" if is_eq else ("OWNED" if is_own else f"🪙 {item_spec.price}")

                def _vault_cb(_sender: Any, slug: str = item_spec.slug, earned: int = comp.coins_earned) -> None:
                    toggle_or_buy_shop_item(slug, earned)
                    self.rebuild_menu()

                vault_items.append(
                    _check(
                        rumps.MenuItem(
                            f"{item_spec.icon} {item_spec.name} ({status_tag})",
                            callback=_vault_cb,
                        ),
                        is_eq,
                    )
                )
            children.append(_submenu(f"Spark Vault (🪙 {comp.coins_available:,})", vault_items))

            def _strike_cb(_sender: Any) -> None:
                live = companion_from_snapshot(self.snapshot())
                strike_raid_boss(live)
                self.rebuild_menu()

            children.append(
                rumps.MenuItem(
                    f"⚔️ Strike Boss: {comp.boss.spec.name} ({comp.boss.hp_current:,}/{comp.boss.hp_max:,} HP)",
                    callback=_strike_cb,
                )
            )
        except Exception:
            pass
        return _submenu("Belkins Cyber-Forge", children)

    def _theme_submenu(self, settings: dict[str, Any]) -> rumps.MenuItem:
        """``Theme ▸ Apple / Dense / Cards / Glance (text) / Classic (text)``.

        A checkmark on the current choice; a click applies at once (an
        optimistic repaint) and the worker persists it.
        """
        current = self._theme_choice(settings)
        return _submenu(
            _THEME_MENU_LABEL,
            [
                _check(
                    rumps.MenuItem(_THEME_LABELS.get(theme, theme), callback=self._make_theme_choice(theme)),
                    current == theme,
                )
                for theme in SETTINGS_CHOICES["menu_theme"]
            ],
        )

    def _make_theme_choice(self, theme: str) -> Callable[[Any], None]:
        """Apply *theme*: ``menu_theme`` = *theme* and ``menu_layout_classic``
        kept equal to ``theme == "classic"``, so the older switch never
        overrides a newer choice. Two worker commands, theme first: every
        intermediate publish shows either the old or the new menu."""

        def callback(_sender: Any) -> None:
            snapshot = self.snapshot()
            classic = theme == "classic"
            self._optimistic(
                settings=normalize_settings(
                    {**snapshot.settings, "menu_theme": theme, "menu_layout_classic": classic}
                )
            )
            self._worker.submit(_CMD_SET_SETTING, ("menu_theme", theme))
            self._worker.submit(_CMD_SET_SETTING, ("menu_layout_classic", classic))

        return callback

    def _codex_tier_submenu(self, settings: dict[str, Any]) -> rumps.MenuItem:
        """``Pricing tier ▸ standard / fast / batch`` (roadmap item 11).

        The one setting in this menu that changes no number anywhere. A rollout
        does not record which tier ran and ``pricing.py`` carries OpenAI's
        standard rates only, so picking ``fast`` cannot re-scale a figure -
        what it does is make the Codex cost heading say the rates below are not
        this tier's (:func:`codex_accounts.pricing_tier_note`). That is the
        honest half of the feature, and the reason the choices are an enum in
        :data:`SETTINGS_CHOICES` rather than free text.
        """
        current = settings.get("codex_pricing_tier", SETTINGS_DEFAULTS["codex_pricing_tier"])
        choices = SETTINGS_CHOICES.get("codex_pricing_tier", ("standard",))
        return _submenu(
            f"Pricing tier: {current}",
            [
                _check(
                    rumps.MenuItem(
                        tier, callback=self._make_setting_value("codex_pricing_tier", tier)
                    ),
                    current == tier,
                )
                for tier in choices
            ],
        )

    def _notifications_submenu(self, snapshot: UiSnapshot) -> rumps.MenuItem:
        """``Notifications ▸`` — the master switch and the Telegram switch.

        The Telegram item is **greyed** (``callback=None``) rather than hidden
        when ``notify.json`` is absent: hiding it would make an unconfigured
        machine look like a build without the feature, and the line itself is
        the instruction for how to configure it.
        """
        settings = snapshot.settings
        on = bool(settings.get("notifications_enabled", SETTINGS_DEFAULTS["notifications_enabled"]))
        children: list[Any] = [
            _check(
                rumps.MenuItem(
                    self._switch_label("Notifications", on),
                    callback=self._make_setting_toggle("notifications_enabled"),
                ),
                on,
            )
        ]
        telegram_on = bool(
            settings.get(
                "telegram_notifications_enabled",
                SETTINGS_DEFAULTS["telegram_notifications_enabled"],
            )
        )
        if _telegram_credentials_present():
            children.append(
                _check(
                    rumps.MenuItem(
                        self._switch_label("Telegram", telegram_on),
                        callback=self._make_setting_toggle("telegram_notifications_enabled"),
                    ),
                    telegram_on,
                )
            )
            tg_cmds_on = bool(
                settings.get(
                    "telegram_commands_enabled",
                    SETTINGS_DEFAULTS["telegram_commands_enabled"],
                )
            )
            children.append(
                _check(
                    rumps.MenuItem(
                        self._switch_label("Telegram commands (/status, /best)", tg_cmds_on),
                        callback=self._make_setting_toggle("telegram_commands_enabled"),
                    ),
                    tg_cmds_on,
                )
            )
        else:
            children.append(_info("Telegram: run `notify setup` (no notify.json)"))
        exp_quota_on = bool(
            settings.get(
                "expiring_quota_alert_enabled",
                SETTINGS_DEFAULTS["expiring_quota_alert_enabled"],
            )
        )
        children.append(
            _check(
                rumps.MenuItem(
                    self._switch_label("Expiring weekly quota reminder", exp_quota_on),
                    callback=self._make_setting_toggle("expiring_quota_alert_enabled"),
                ),
                exp_quota_on,
            )
        )
        imminent_on = bool(
            settings.get(
                "reset_imminent_alert_enabled",
                SETTINGS_DEFAULTS["reset_imminent_alert_enabled"],
            )
        )
        children.append(
            _check(
                rumps.MenuItem(
                    self._switch_label("Imminent unlock & reset-credit alerts", imminent_on),
                    callback=self._make_setting_toggle("reset_imminent_alert_enabled"),
                ),
                imminent_on,
            )
        )
        thresh = int(
            settings.get(
                "notification_threshold_pct",
                SETTINGS_DEFAULTS["notification_threshold_pct"],
            )
        )
        children.append(
            _submenu(
                f"Alert threshold: {thresh}%",
                [
                    _check(
                        rumps.MenuItem(
                            f"{pct}%",
                            callback=self._make_setting_value("notification_threshold_pct", pct),
                        ),
                        thresh == pct,
                    )
                    for pct in _NOTIFICATION_THRESHOLD_CHOICES
                ],
            )
        )
        return _submenu("Notifications", children)

    def _codex_accounts_submenu(self, snapshot: UiSnapshot) -> rumps.MenuItem:
        """``Codex accounts ▸`` - one checkbox per tracked account, plus the
        registry file and the poll period (SPEC-CODEX 6).

        The checkboxes are built from the tuple the worker cached on its last
        quota tick, never from a read of ``codex_accounts.json`` here: the menu
        is assembled on the AppKit thread, which does no I/O (SPEC 2.3). A
        click goes back to the worker as a command for the same reason - the
        registry is one atomic file with one writer.

        An account with no alias is listed by the first 8 characters of its id.
        That is not a fabricated name: it is the account's own identifier,
        shortened, and it is what the onboarding CLI prints. No email is shown
        here - the endpoint's email is the account's, not ours to display in a
        surface that is screen-shared.
        """
        children: list[Any] = []
        for account_id, alias, enabled in self._worker.codex_accounts:
            children.append(
                _check(
                    rumps.MenuItem(
                        alias or account_id[:8],
                        callback=self._make_codex_account_toggle(account_id, enabled),
                    ),
                    enabled,
                )
            )
        if not children:
            children.append(_info("No accounts adopted yet"))
        if _codex_login is not None:  # CX-5
            children.append(
                rumps.MenuItem(_codex_login.ADD_ACCOUNT_LABEL, callback=self._make_codex_login(None))
            )
        children.append(None)
        interval = int(
            snapshot.settings.get(
                "codex_quota_interval_seconds",
                SETTINGS_DEFAULTS["codex_quota_interval_seconds"],
            )
        )
        children.append(
            _submenu(
                f"Poll every: {_duration_label(interval)}",
                [
                    _check(
                        rumps.MenuItem(
                            _duration_label(secs),
                            callback=self._make_setting_value(
                                "codex_quota_interval_seconds", secs
                            ),
                        ),
                        interval == secs,
                    )
                    for secs in _CODEX_QUOTA_INTERVAL_CHOICES
                ],
            )
        )
        children.append(
            rumps.MenuItem("Reveal codex_accounts.json", callback=self._on_reveal_codex_accounts)
        )
        return _submenu(f"{vendor_label(VENDOR_CODEX)} accounts", children)

    def _diagnostic_items(self, snapshot: UiSnapshot) -> list[rumps.MenuItem]:
        """Evidence for the SPEC 2.1 budget, visible without a debugger."""
        items = [_info(f"Last scan: {snapshot.scan_note}" if snapshot.scan_note else "Last scan: —")]
        if snapshot.accounts_at:
            items.append(_info(f"Accounts read: {_age_label(time.time() - snapshot.accounts_at)} ago"))
        if snapshot.cost_at:
            items.append(_info(f"Cost read: {_age_label(time.time() - snapshot.cost_at)} ago"))
        items.append(_info(f"Transcripts: {PROJECTS_DIR}"))
        # Extra corpora, named by their own source rather than by a constant,
        # so the line cannot claim a root the source is not actually reading.
        for label, root in self._worker.source_roots():
            items.append(_info(f"{label}: {root}"))
        # What the live quota source is doing, in its own words (SPEC-CODEX 6):
        # credential count, poll state, last status per account. Read from the
        # worker's cache - the source produced these lines on its own thread,
        # and a diagnostics line must never be the thing that stats a
        # credential directory from the AppKit thread.
        # Gated again at render time (the worker gates at read time): the
        # cache may predate a registry that was removed - or, in a test, a
        # path that was redirected - and the menu must describe the machine
        # as it is now, not as it was on the last tick.
        if _codex_registry_present():
            for line in self._worker.source_diagnostics:
                items.append(_info(line))
        items.append(_info(f"State: {SCAN_STATE_PATH.parent}"))
        note = self._worker.history_note
        if note:
            items.append(_info(note))
        dashboard_note = self._worker.dashboard_note
        if dashboard_note:
            items.append(_info(dashboard_note))
        # A restore leaves this process deliberately frozen (roadmap item 17),
        # and a widget that has stopped indexing must say so where the rest of
        # the evidence is - a silent freeze reads as "nothing is happening".
        restored = self._worker.restore_note
        if restored:
            items.append(_info(f"! {restored}"))
        return items

    # -- callbacks (main thread; they only enqueue work) -------------------

    def _optimistic(self, **changes: Any) -> None:
        """Repaint immediately with an assumed result (deferred if ``NSMenu`` is tracking).

        The worker publishes the truth a moment later - including on failure,
        where it republishes the real value - so an optimistic label can never
        stick around as a lie. Calling ``menu.clear()`` synchronously during
        live ``NSMenu`` tracking breaks AppKit mouseUp/tracking state, so when
        tracking is active we update the snapshot/title immediately and defer
        ``rebuild_menu()`` until tracking finishes.
        """
        tracking = self._is_menu_tracking()
        with self._lock:
            self._snapshot = replace(self._snapshot, **changes)
            snapshot = self._snapshot
            if tracking:
                self._dirty = True
                schedule_fast = not getattr(self, "_fast_repaint_pending", False)
                if schedule_fast:
                    self._fast_repaint_pending = True
            else:
                self._dirty = False
                schedule_fast = False
        if tracking:
            self._sync_status_icon(snapshot)
            self.title = self.render_title(snapshot)
            self._apply_title_attributes(snapshot)
            if schedule_fast:
                if getattr(self, "_running", False):
                    self._schedule_main_repaint(default_mode_only=True)
                else:
                    with self._lock:
                        self._fast_repaint_pending = False
            return
        self.rebuild_menu(snapshot)

    def _on_toggle_autoswitch(self, _sender: Any) -> None:
        target = not bool(self.snapshot().autoswitch_enabled)
        self._optimistic(autoswitch_enabled=target)
        self._worker.submit(_CMD_SET_AUTOSWITCH, target)

    def _on_toggle_cost_tracking(self, _sender: Any) -> None:
        snapshot = self.snapshot()
        target = not bool(snapshot.settings.get("cost_tracking_enabled", True))
        settings = normalize_settings({**snapshot.settings, "cost_tracking_enabled": target})
        self._optimistic(settings=settings, cost=None if not target else snapshot.cost)
        self._worker.submit(_CMD_SET_SETTING, ("cost_tracking_enabled", target))

    def _make_setting_toggle(self, key: str) -> Callable[[Any], None]:
        def callback(_sender: Any) -> None:
            snapshot = self.snapshot()
            default_val = bool(SETTINGS_DEFAULTS.get(key, True))
            target = not bool(snapshot.settings.get(key, default_val))
            updates: dict[str, Any] = {key: target}
            if key.startswith("title_"):
                self._auto_compact = False
                self._auto_icon_only = False
                self._title_hidden_streak = 0
            # The compact title draws none of the other parts, so switching one turns it
            # standard. It does draw the Capacity figure (SPEC-CAPACITY 13.6): that one stays.
            if key not in ("title_compact", "title_show_capacity") and key in dict(_TITLE_TOGGLES):
                if bool(snapshot.settings.get("title_compact", False)):
                    updates["title_compact"] = False
                if str(snapshot.settings.get("title_view", "standard") or "standard") != "standard":
                    updates["title_view"] = "standard"
                if (
                    key == "title_show_icon"
                    and target
                    and snapshot.settings.get("title_icon_style") == "none"
                ):
                    updates["title_icon_style"] = "bolt"
            elif key == "title_compact":
                if str(snapshot.settings.get("title_view", "standard") or "standard") != "standard":
                    updates["title_view"] = "compact" if target else "standard"
            new_settings = normalize_settings({**snapshot.settings, **updates})
            self._optimistic(settings=new_settings)
            if key == "global_hotkeys_enabled":
                self._sync_global_hotkeys(bool(new_settings.get("global_hotkeys_enabled", False)))
            for k, v in updates.items():
                self._worker.submit(_CMD_SET_SETTING, (k, v))

        return callback

    def _make_setting_value(self, key: str, value: Any) -> Callable[[Any], None]:
        def callback(_sender: Any) -> None:
            snapshot = self.snapshot()
            self._optimistic(settings=normalize_settings({**snapshot.settings, key: value}))
            self._worker.submit(_CMD_SET_SETTING, (key, value))

        return callback

    def _set_setting_from_theme(self, key: str, value: Any) -> None:
        """Apply a setting change triggered from an in-card theme control (``keep_open=True``).

        Only a key of :data:`SETTINGS_DEFAULTS` is applied: that is the list ``settings.json``
        keeps (:func:`normalize_settings` drops any other), so a control that names another
        key would repaint a setting that is never stored. It holds the switches of
        SPEC-CAPACITY 18.2 (``capacity_enabled``, ``notify_session_asking``,
        ``notify_thinking_dropped``) and ``worktree_root``."""
        if key not in SETTINGS_DEFAULTS:
            _log(f"settings: ignored a control for a key settings.json does not keep ({str(key)[:40]!r})")
            return
        if key == "menu_theme":
            self._make_theme_choice(str(value))(None)
            return
        if key == "title_view":
            self._apply_header_view_choice(str(value), rebuild=False)
            return
        if key == "title_icon_style":
            self._apply_header_icon_choice(str(value), rebuild=False)
            return
        snapshot = self.snapshot()
        updates: dict[str, Any] = {key: value}
        if key.startswith("title_"):
            self._auto_compact = False
            self._auto_icon_only = False
            self._title_hidden_streak = 0
        # As in _make_setting_toggle: the compact title draws the Capacity figure itself.
        if key not in ("title_compact", "title_show_capacity") and key in dict(_TITLE_TOGGLES):
            if bool(snapshot.settings.get("title_compact", False)):
                updates["title_compact"] = False
            if str(snapshot.settings.get("title_view", "standard") or "standard") != "standard":
                updates["title_view"] = "standard"
            if (
                key == "title_show_icon"
                and value
                and snapshot.settings.get("title_icon_style") == "none"
            ):
                updates["title_icon_style"] = "bolt"
        new_settings = normalize_settings({**snapshot.settings, **updates})
        if key in ("belkins_native_tail", "belkins_slim_hero"):
            self._optimistic(settings=new_settings)
            for k, v in updates.items():
                self._worker.submit(_CMD_SET_SETTING, (k, v))
            return
        with self._lock:
            snap_kw: dict[str, Any] = {"settings": dict(new_settings)}
            if "codex_autoswitch_enabled" in new_settings:
                snap_kw["codex_autoswitch_enabled"] = bool(
                    new_settings.get("codex_autoswitch_enabled", False)
                )
            self._snapshot = replace(self._snapshot, **snap_kw)
            snap_now = self._snapshot
        self._sync_status_icon(snap_now)
        self.title = self.render_title(snap_now)
        self._apply_title_attributes(snap_now)
        if key == "global_hotkeys_enabled":
            self._sync_global_hotkeys(bool(new_settings.get("global_hotkeys_enabled", False)))
        for k, v in updates.items():
            self._worker.submit(_CMD_SET_SETTING, (k, v))

    def _make_codex_account_toggle(
        self, account_id: str, enabled: bool
    ) -> Callable[[Any], None]:
        """Flip one tracked Codex account's ``enabled`` flag (SPEC-CODEX 6).

        Deliberately NOT optimistic: the registry entries are cached from the
        worker, not held in ``settings``, so there is no snapshot field to
        repaint from. The worker writes the file and republishes the rows,
        which is when the checkmark moves - a click that failed therefore
        leaves the checkmark where it was instead of lying about it.
        """

        def callback(_sender: Any) -> None:
            self._worker.submit(_CMD_SET_CODEX_ACCOUNT, (account_id, not enabled))

        return callback

    def _make_codex_login(self, account_id: str | None) -> Callable[[Any], None]:
        """``Log in again…`` / ``Add Codex account…`` (CX-5). The file is
        written on the worker; Terminal is opened on this thread's next tick."""

        def callback(_sender: Any) -> None:
            self._worker.submit(_CMD_CODEX_LOGIN, account_id)

        return callback

    def _make_switch_callback(self, row: AccountRow) -> Callable[[Any], None]:
        # The slot number, not the alias (see `_theme_actions`): claude-swap
        # resolves digits first, an alias only if it was registered.
        target = str(row.slot)

        def callback(_sender: Any) -> None:
            self._worker.submit(_CMD_SWITCH_TO, target)

        return callback

    def _on_switch_best(self, _sender: Any) -> None:
        """Hand the pick to claude-swap on the worker. Main thread does no I/O."""
        self._worker.submit(_CMD_SWITCH_BEST, None)

    def _on_add_login(self, _sender: Any) -> None:
        """``Add to pool: …`` - the add runs on the worker, like a switch."""
        self._worker.submit(_CMD_ADD_LOGIN, None)

    def _add_login_item(self, snapshot: UiSnapshot) -> rumps.MenuItem | None:
        """``Add to pool: pat@example.com (Acme)``, only while such a login is live."""
        who = snapshot.unmanaged_login
        if not who:
            return None
        text = f"Add to pool: {who}"
        title = _card_base.fit_menu_title(text) if _card_base is not None else text
        item = rumps.MenuItem(title, callback=self._on_add_login)
        item._menuitem.setToolTip_(
            f"{text} — Claude Code is signed in to it but no claude-swap slot holds it, so "
            "auto-switch is paused and a switch would park it. Runs `bswap add`."
        )
        return item

    def _on_refresh_now(self, _sender: Any) -> None:
        self._worker.submit(_CMD_REFRESH, None)

    def _on_rebuild_index(self, _sender: Any) -> None:
        """Confirm, naming the backup, then hand the rebuild to the worker.

        The dialog is here rather than on the worker because ``rumps.alert``
        is AppKit and this is the AppKit thread; the *name* it promises is
        computed here for the same reason (``strftime`` is not I/O) and sent
        with the command, so the directory the worker creates is the one the
        user was just shown. Cancelling enqueues nothing at all - the backup
        is taken by the rebuild, so a cancelled rebuild leaves no litter.
        """
        name = statebackup.backup_dir_name()
        home = self._worker.state_home or str(SCAN_STATE_PATH.parent)
        if not self._confirm_cb(
            "Rebuild cost index?",
            "Every day is re-read from the transcripts that still exist. Days whose "
            "transcripts have since been pruned cannot come back.\n\n"
            f"The current state is copied to:\n{os.path.join(home, name)}",
        ):
            _log("rebuild cancelled")
            return
        self._worker.submit(_CMD_REBUILD_INDEX, name)

    def _on_restore_backup(self, _sender: Any) -> None:
        """Confirm, then ask the worker to copy the newest backup back.

        The name is read from the worker's cache (the same one that decided
        whether to draw this item), so the dialog names the directory that will
        actually be restored rather than whatever is newest at the moment the
        worker gets round to it.
        """
        backup = self._worker.last_state_backup
        if backup is None:
            return
        label = os.path.basename(os.fspath(backup))
        if not self._confirm_cb(
            "Restore last backup?",
            f"{label} replaces the current rollups and scan state.\n\n"
            "Indexing stops until the widget is relaunched, so the restored "
            "files are not overwritten by what is in memory now.",
        ):
            _log("restore cancelled")
            return
        self._worker.submit(_CMD_RESTORE_BACKUP, label)

    def _on_export_csv(self, _sender: Any) -> None:
        """Roadmap item 8. The worker reads sqlite and writes ~/Downloads."""
        self._worker.submit(_CMD_EXPORT_HISTORY, "csv")

    def _on_export_json(self, _sender: Any) -> None:
        self._worker.submit(_CMD_EXPORT_HISTORY, "json")

    def _on_open_dashboard(self, _sender: Any) -> None:
        """Roadmap item 9. The worker renders, writes 0600 and opens it."""
        self._worker.submit(_CMD_OPEN_DASHBOARD, None)

    def _on_reveal_settings(self, _sender: Any) -> None:
        """Reveal settings.json in Finder. Hands off to NSWorkspace, so the
        main thread is not doing the work."""
        _reveal_in_finder(SETTINGS_PATH, label="settings.json")

    def _on_reveal_codex_accounts(self, _sender: Any) -> None:
        """Reveal ``codex_accounts.json`` in Finder (SPEC-CODEX 6).

        The registry is the one piece of this feature the user hand-edits
        (aliases, order), so it gets the same treatment ``settings.json`` has.
        It holds no token and no email - only ids, aliases and flags - which is
        why revealing it is safe.
        """
        path = CODEX_ACCOUNTS_REGISTRY_PATH
        _reveal_in_finder(path, label="codex_accounts.json")

    def _on_quit(self, _sender: Any) -> None:
        self.shutdown()


# Aliases: ``__main__`` is written separately, so accept the obvious names.
UsageWidgetApp = CCUsageWidgetApp
App = CCUsageWidgetApp


# ---------------------------------------------------------------------------
# Best-effort wiring, for a bare ``python -m cc_usage_widget``
# ---------------------------------------------------------------------------

_CANDIDATES: dict[str, tuple[str, ...]] = {
    "pricing": (
        "default_pricing", "load_pricing", "build_pricing", "pricing_table", "default_table",
        "PricingTable", "PriceTable", "Pricing", "ModelPricing", "ModelPriceTable",
        "DEFAULT_PRICING", "PRICING", "PRICE_TABLE", "DEFAULT_TABLE",
    ),
    "rollups": (
        "RollupStore", "DailyRollupStore", "DailyRollups", "RollupFile", "Rollups", "Store",
        "default_store", "load_store", "open_store",
    ),
    "indexer": (
        "TranscriptIndexer", "IncrementalIndexer", "Indexer", "TranscriptScanner", "Scanner",
        "default_indexer", "build_indexer",
    ),
    "accounts": (
        "AccountSource", "ClaudeSwapAccounts", "ClaudeSwapAccountSource", "AccountsAdapter",
        "Accounts", "SwapAccounts", "default_source", "build_source",
    ),
    "codex": (
        "CodexSource", "CodexIndexer", "CodexTranscriptSource", "CodexTranscriptIndexer",
        "CodexScanner", "Codex", "default_source", "build_source", "default_codex_source",
        "build_codex_source",
    ),
}

_CODEX_MODULES = ("codex_indexer", "codex_source", "codex")
"""Where the Codex source might live, most-likely first (SPEC-CODEX 4 names
``codex_indexer.py``). Tried in order; the first module that imports wins."""


def _build_extra_sources(
    settings: dict[str, Any], pricing: Any = None
) -> tuple[TranscriptSource, ...]:
    """Best-effort construction of the non-Claude transcript sources.

    **Worker thread only** - it imports a module and constructs a scanner,
    which stats a corpus root.

    Absence is silence, by design and by requirement: on a machine with no
    Codex support built in (no ``codex_indexer.py``), or with the vendor
    switched off, this returns ``()`` and the widget renders precisely the menu
    it rendered before Codex existed. A module that *is* present but yields
    nothing usable raises, so :meth:`BackgroundWorker._wire_sources` can put a
    ``!`` line in the menu - that is a broken feature, not an absent one
    (Rule 12).
    """
    if not settings.get("codex_tracking_enabled", True):
        return ()
    module = None
    for name in _CODEX_MODULES:
        try:
            module = __import__(f"{__package__}.{name}", fromlist=["*"])
            break
        except ModuleNotFoundError as exc:
            # Only *this* module being absent is normal. A module that exists
            # and fails on its own missing import is a real failure and must
            # not be swallowed as "Codex support is not built in".
            if exc.name and exc.name.split(".")[-1] != name:
                raise
            continue
    if module is None:
        return ()
    lookback = int(settings.get("lookback_days", SETTINGS_DEFAULTS["lookback_days"]))
    pool: dict[str, Any] = {
        "root": CODEX_SESSIONS_DIR,
        "sessions_dir": CODEX_SESSIONS_DIR,
        "sessions_root": CODEX_SESSIONS_DIR,
        "codex_dir": CODEX_SESSIONS_DIR,
        "projects_dir": CODEX_SESSIONS_DIR,
        "path": CODEX_SCAN_STATE_PATH,
        "state_path": CODEX_SCAN_STATE_PATH,
        "scan_state_path": CODEX_SCAN_STATE_PATH,
        "lookback_days": lookback,
        "keep_days": lookback,
        "pricing": pricing,
        "settings": settings,
    }
    source = _resolve(module, TranscriptSource, "codex", pool)
    if source is None:
        raise RuntimeError(
            f"no TranscriptSource implementation found in {module.__name__}"
        )
    return (source,)


class _Lazy:
    """A pool value built only if some constructor actually asks for it."""

    def __init__(self, factory: Callable[[], Any]) -> None:
        self._factory = factory
        self._value: Any = None
        self._built = False

    def get(self) -> Any:
        if not self._built:
            self._value = self._factory()
            self._built = True
        return self._value


def _construct(target: Any, pool: dict[str, Any]) -> Any:
    """Instantiate *target*, filling parameters by name from *pool*.

    Returns ``None`` when a required parameter cannot be satisfied, which is
    how a wrong candidate is rejected without guessing at positional order.
    """
    try:
        signature = inspect.signature(target)
    except (TypeError, ValueError):
        return target()
    kwargs: dict[str, Any] = {}
    for param in signature.parameters.values():
        if param.kind in (param.VAR_POSITIONAL, param.VAR_KEYWORD):
            continue
        if param.name in pool:
            if param.kind is param.POSITIONAL_ONLY:
                if param.default is param.empty:
                    return None
                continue
            value = pool[param.name]
            kwargs[param.name] = value.get() if isinstance(value, _Lazy) else value
        elif param.default is param.empty:
            return None
    return target(**kwargs)


def _resolve(module: Any, protocol: type, kind: str, pool: dict[str, Any]) -> Any:
    """Find something in *module* satisfying *protocol*.

    Preferred names first, then anything else public in the module. Protocol
    conformance is checked on the *instance*, because a class object also
    "has" the methods and would pass an ``isinstance`` check by accident.
    """
    names = [name for name in _CANDIDATES[kind] if hasattr(module, name)]
    names += [name for name in vars(module) if not name.startswith("_") and name not in names]
    for name in names:
        obj = getattr(module, name, None)
        if obj is None:
            continue
        if not isinstance(obj, type) and not callable(obj):
            try:
                if isinstance(obj, protocol):
                    return obj
            except TypeError:
                pass
            continue
        if getattr(obj, "__module__", None) != module.__name__:
            continue  # re-exported from elsewhere (often the protocol itself)
        try:
            instance = _construct(obj, pool)
        except Exception:
            continue
        if instance is None:
            continue
        try:
            if isinstance(instance, protocol):
                return instance
        except TypeError:
            continue
    return None


def _load_settings() -> tuple[dict[str, Any], Callable[[dict[str, Any]], None] | None, list[str]]:
    """Settings dict + a persist callable, preferring ``state.py``."""
    errors: list[str] = []
    settings: dict[str, Any] | None = None
    persist: Callable[[dict[str, Any]], None] | None = None
    try:
        from . import state  # type: ignore[attr-defined]
    except Exception as exc:
        errors.append(f"state module unavailable: {type(exc).__name__}: {exc}")
        state = None  # type: ignore[assignment]
    if state is not None:
        for name in ("load_settings", "read_settings", "load"):
            loader = getattr(state, name, None)
            if callable(loader):
                try:
                    settings = normalize_settings(loader())
                    break
                except Exception as exc:
                    errors.append(f"{name}() failed: {type(exc).__name__}: {exc}")
        for name in ("save_settings", "write_settings", "store_settings", "save"):
            saver = getattr(state, name, None)
            if callable(saver):
                persist = saver
                break
    if settings is None:
        try:
            raw = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raw = None
        except Exception as exc:
            errors.append(f"settings.json unreadable: {type(exc).__name__}: {exc}")
            raw = None
        settings = normalize_settings(raw)
    return settings, persist, errors


def build_app() -> CCUsageWidgetApp:
    """Construct the app with real collaborators, degrading rather than dying.

    ``__main__`` may instead build the four seams itself and pass them to
    :class:`CCUsageWidgetApp` - that is the explicit path and it wins. This
    function is the fallback for a bare ``python -m cc_usage_widget``: it
    resolves each seam from its sibling module by protocol conformance, and any
    seam it cannot wire becomes a ``!`` menu line instead of a traceback, so
    the widget still shows whatever it does have.
    """
    settings, persist, errors = _load_settings()
    lookback = int(settings["lookback_days"])
    pricing = rollups = indexer = accounts = None

    def _try(kind: str, module_name: str, protocol: type, pool: dict[str, Any]) -> Any:
        try:
            module = __import__(f"{__package__}.{module_name}", fromlist=["*"])
        except Exception as exc:
            errors.append(f"{module_name}.py unavailable: {type(exc).__name__}: {exc}")
            return None
        try:
            resolved = _resolve(module, protocol, kind, pool)
        except Exception as exc:
            errors.append(f"{module_name}.py wiring failed: {type(exc).__name__}: {exc}")
            return None
        if resolved is None:
            errors.append(f"no {protocol.__name__} implementation found in {module_name}.py")
        return resolved

    pricing = _try("pricing", "pricing", PricingTable, {})
    rollups = _try(
        "rollups",
        "rollup",
        RollupStore,
        {
            "pricing": pricing, "pricing_table": pricing,
            "path": ROLLUPS_PATH, "rollups_path": ROLLUPS_PATH, "state_path": ROLLUPS_PATH,
            "lookback_days": lookback, "keep_days": lookback, "settings": settings,
        },
    )
    indexer = _try(
        "indexer",
        "indexer",
        TranscriptIndexer,
        {
            "rollups": rollups, "rollup_store": rollups, "store": rollups, "rollup": rollups,
            "pricing": pricing, "settings": settings,
            "lookback_days": lookback, "keep_days": lookback,
            "projects_dir": PROJECTS_DIR, "projects_root": PROJECTS_DIR, "root": PROJECTS_DIR,
            "path": SCAN_STATE_PATH, "state_path": SCAN_STATE_PATH,
            "scan_state_path": SCAN_STATE_PATH,
        },
    )
    # No ``switcher`` in the pool on purpose: the adapter imports and builds
    # claude-swap lazily, on the background thread. Handing it a switcher here
    # would put a Keychain read on the AppKit thread at launch (SPEC 2.3) and
    # would make a transient claude-swap failure look like "no AccountSource
    # implementation found" instead of a reported, retried degradation.
    accounts = _try("accounts", "accounts", AccountSource, {"settings": settings})
    for text in errors:
        _log(text)
    return CCUsageWidgetApp(
        accounts=accounts,
        indexer=indexer,
        rollups=rollups,
        pricing=pricing,
        settings=settings,
        persist_settings=persist,
        wiring_errors=tuple(errors),
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point helper. ``__main__.py`` may call this or wire its own app."""
    build_app().run()
    return 0
