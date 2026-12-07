"""Shared data contracts for ``cc_usage_widget``.

This module is the **assembly invariant**: every other module in the package
(``app.py``, ``accounts.py``, ``indexer.py``, ``rollup.py``, ``pricing.py``,
``state.py``) is written against the shapes and protocols defined here, and
against nothing else. It has **no dependencies outside the standard library**
and imports nothing from this package, so it can never introduce an import
cycle and is always safe to import from a test.

Rules that hold across the whole package
----------------------------------------

1. **Percentages are 0-100 floats**, never 0.0-1.0 fractions. ``17.4`` means
   17.4%. ``None`` means "the API did not report this window".
2. **Money is a plain ``float`` of USD** and is always *notional* (API list
   prices against a flat-rate subscription). Any surface that shows it must
   also show :data:`NOTIONAL_LABEL`. See SPEC 4.3.
3. **Day buckets are local-time dates** formatted ``"YYYY-MM-DD"``
   (:data:`DAY_KEY_FORMAT`), so "today" matches what the user sees on their
   clock (SPEC 3.3 trap 4).
4. **Model keys stay raw in the rollup.** ``indexer.py`` buckets usage under
   the *verbatim* ``message.model`` string it read from the transcript; it does
   not know the price table. Canonicalisation happens later, in
   :class:`PricingTable`, when cost is computed. This keeps the hot loop free
   of pricing imports and preserves the exact unknown-model name for the menu
   (SPEC 3.3 trap 5).
5. **These frozen dataclasses are publish/boundary shapes, not hot-loop
   accumulators.** The per-tick scan touches millions of lines; allocating a
   frozen dataclass per line would blow the < 30 ms / < 10 MB budget of
   SPEC 2.1. The indexer must accumulate into plain mutable ``list[int]``
   counters (see :data:`COUNTER_FIELDS` and
   :meth:`ModelUsage.from_counters`) and materialise these objects **once**,
   at publish time.
6. **All I/O and parsing runs off the AppKit main thread** (SPEC 2.3). Every
   object here is immutable, which is what makes handing one to the main
   thread safe.
7. **Every usage figure carries a vendor** (SPEC-CODEX 4). ``"claude"`` and
   ``"codex"`` are separate token economies with separate price tables, and
   they must never be summed into one anonymous number. Storage carries the
   vendor *in the rollup key* (:data:`VendorModelKey`); the display and price
   shapes carry it as an explicit :data:`Vendor` field. See section 0 below
   for why the storage key is a composite string and how a legacy
   ``rollups.json`` full of bare Claude model keys migrates.
"""

from __future__ import annotations

import datetime as dt
import errno
import math
import os
import selectors
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final, Literal, Protocol, Self, runtime_checkable

__all__ = [
    # type aliases
    "DayKey",
    "ModelKey",
    "Pct",
    "Usd",
    "Vendor",
    "VendorModelKey",
    # vendor dimension
    "VENDOR_CLAUDE",
    "VENDOR_CODEX",
    "VENDORS",
    "VENDOR_LABELS",
    "VENDOR_KEY_SEPARATOR",
    "vendor_label",
    "is_vendor",
    "make_vendor_key",
    "is_vendor_qualified",
    "split_vendor_key",
    "vendor_of_key",
    "raw_model_of_key",
    "normalize_model_key",
    "unknown_model_key",
    # token / rollup shapes
    "ModelUsage",
    "ZERO_USAGE",
    "COUNTER_FIELDS",
    "DayRollup",
    # scan-state shapes
    "FileScanState",
    "LedgerEntry",
    "legacy_day_for_vanished",
    "IndexProgress",
    "ScanResult",
    # cost shapes
    "ModelPrice",
    "ModelCostRow",
    "VendorCostRow",
    "WindowCost",
    "CostBreakdown",
    # account shapes
    "AccountRow",
    "merge_quota_rows",
    # seams
    "PricingTable",
    "TranscriptIndexer",
    "TranscriptSource",
    "RollupStore",
    "AccountSource",
    # settings
    "SETTINGS_DEFAULTS",
    "SETTINGS_BOUNDS",
    "SETTINGS_CHOICES",
    "normalize_settings",
    # constants
    "TITLE_ICON",
    "NOTIONAL_LABEL",
    "UNKNOWN_MODEL",
    "DAY_KEY_FORMAT",
    "CACHE_WRITE_5M_MULTIPLIER",
    "CACHE_WRITE_1H_MULTIPLIER",
    "CACHE_READ_MULTIPLIER",
    "ATTENTION_PCT",
    "STALE_USAGE_SECONDS",
    "WIDGET_HOME",
    "SETTINGS_PATH",
    "SCAN_STATE_PATH",
    "ROLLUPS_PATH",
    "HISTORY_DB_PATH",
    "PROJECTS_DIR",
    "CODEX_SCAN_STATE_PATH",
    "CODEX_SESSIONS_DIR",
    "CLAUDE_USAGE_PREFILTER",
    "CODEX_USAGE_PREFILTER",
    "CODEX_MODEL_PREFILTER",
    "CODEX_WINDOW_MINUTES_WEEKLY",
    "CODEX_ACCOUNTS_DIR",
    "CODEX_ACCOUNTS_REGISTRY_PATH",
    "CODEX_QUOTA_SNAPSHOTS_PATH",
    "AUDIT_STATE_PATH",
    "CODEX_AUTH_PATH",
    "CODEX_USAGE_URL",
    "CODEX_WINDOW_SECONDS_WEEKLY",
    "CODEX_WINDOW_SECONDS_FIVE_HOUR",
    "CODEX_FETCH_STALE_SECONDS",
    "CODEX_FETCH_EXPIRE_SECONDS",
    "CODEX_RELOGIN_WARN_SECONDS",
    "NOTIFY_EXPIRING_SECONDS",
    "ATTENTION_REARM_SECONDS",
    "CODEX_ACTIVE_GRACE_SECONDS",
    "CODEX_PSEUDO_ACCOUNT_SLOT",
    "ANTIGRAVITY_SNAPSHOT_PATH",
    "ANTIGRAVITY_STATUSLINE_PATH",
    "GEMINI_API_KEY_PATH",
    "APP_BRAND",
    "WIDGET_VERSION",
    "APP_REPO",
    "UPDATE_CHECK_PATH",
    "UPDATE_CHECK_TTL_SECONDS",
    "UPDATE_CHECK_FAILURE_TTL_SECONDS",
    # subprocess helper
    "spawn_run",
    # json glue
    "scan_state_to_json",
    "scan_state_from_json",
    "rollups_to_json",
    "rollups_from_json",
    # day helpers
    "local_day_key",
    "day_key_from_date",
    "parse_day_key",
    "day_keys_back",
    "local_day_key_from_iso",
    # formatters
    "format_usd",
    "format_tokens",
    "format_pct",
]

# ---------------------------------------------------------------------------
# Type aliases
# ---------------------------------------------------------------------------

DayKey = str
"""A local calendar date as ``"YYYY-MM-DD"``. See :data:`DAY_KEY_FORMAT`."""

ModelKey = str
"""A model identifier.

Three flavours exist and must not be confused:

* **raw** - exactly the model string from the transcript, e.g.
  ``"claude-fable-5-20260514"`` or ``"gpt-5.6-sol"``. This is what the user
  sees; :attr:`ModelCostRow.raw_models` holds these.
* **canonical** - the price-table key, e.g. ``"claude-fable-5"``, or
  :data:`UNKNOWN_MODEL`. Produced by :meth:`PricingTable.canonical_model` and
  used as :attr:`ModelCostRow.model`. Bare: the vendor is a separate field.
* **vendor-qualified** (:data:`VendorModelKey`) - a raw or canonical key with
  its vendor prefixed, ``"codex:gpt-5.6-sol"``. This, and only this, is what
  keys :attr:`DayRollup.models` and the on-disk ``rollups.json``.
"""

Pct = float
"""A percentage in the range 0-100 (not 0-1)."""

Usd = float
"""Notional US dollars (API list prices, not a bill)."""

Vendor = Literal["claude", "codex"]
"""Which token economy a figure belongs to (SPEC-CODEX 4).

``"claude"`` - transcripts under :data:`PROJECTS_DIR`, accounts and quota from
``claude_swap``, cache rates *derived* from the input rate.
``"codex"`` - transcripts under :data:`CODEX_SESSIONS_DIR`, a read-only quota
pseudo-account built from the transcript's own ``rate_limits.primary``, cache
rates *published* per model.

Never infer a vendor from a model string. Two vendors can ship a model whose
name collides; the vendor is carried, not guessed.
"""

VendorModelKey = str
"""A rollup key carrying both halves of ``(vendor, model)``.

Canonical spelling, and the only one this module ever *writes*:

* :data:`VENDOR_CLAUDE` -> the **bare** model string, ``"claude-fable-5-20260514"``
* every other vendor -> ``"<vendor>:<raw model>"``, ``"codex:gpt-5.6-sol"``

**Why a composite string rather than a nested ``{vendor: {model: ...}}`` dict**

1. **Backward compatibility is structural, not a migration step.** The live
   ``rollups.json`` is ``{date: {model: {5 counters}}}`` with bare Claude
   keys - which is *already* the canonical form above. Nesting a vendor level
   would change the file's shape, forcing every reader to sniff "is this
   2-deep or 3-deep?" forever, and forcing a rewrite of 30 days of accumulated
   history on first launch. Here the existing file loads as-is and is
   attributed to claude, and :func:`normalize_model_key` is the identity on
   every key in it. Nothing to rewrite means nothing to get wrong.
2. **The default vendor is what the absent prefix encodes.** A key is
   explicitly qualified *iff* it starts with a known vendor literal followed
   by ``":"`` (:func:`is_vendor_qualified`); otherwise it is claude's. That is
   a decidable property of the string, not a heuristic that decays: no
   Anthropic model string can look qualified (they are ``claude-…`` with a
   hyphen, ``us.anthropic.claude-…``, or a Bedrock ARN starting ``arn:`` -
   whose ``arn`` is not a vendor literal), and no OpenAI one can either
   (``gpt-5.6-sol``). Every bare key on disk today was written by the Claude
   indexer, and reads back as claude's.
3. **The hot loop and every existing aggregate stay one dict deep.**
   :attr:`DayRollup.models`, ``merge``, ``prune``, ``total``,
   ``day_rollup_cost_rows`` and the indexer's ``dict[key, list[int]]``
   accumulator are unchanged - one lookup, one level of iteration. Nesting
   would double the loop nesting in the very module the SPEC 2.1 budget is
   measured on, for no gain.
4. **SPEC-CODEX 2.1 writes the key this way verbatim** ("bucket as
   ``codex:unknown``"), and :func:`unknown_model_key` reproduces both spellings
   exactly: ``"unknown"`` for claude, ``"codex:unknown"`` for codex.

The asymmetry is the point, and it is contained: :func:`make_vendor_key` is the
only way to build a key and :func:`split_vendor_key` the only way to read one,
so no call site ever writes the prefix by hand. Both are total and idempotent;
``normalize_model_key`` additionally collapses a redundant ``"claude:"``
spelling onto the bare one, so even a hand-edited file cannot produce two rows
for one model.

The residual cost is that the vendor must be split back out before display -
the menu shows ``gpt-5.6-sol``, never ``codex:gpt-5.6-sol``.
:func:`raw_model_of_key` is that call, and :attr:`ModelCostRow.raw_models` is
where it lands.
"""


# ---------------------------------------------------------------------------
# 0. The vendor dimension
# ---------------------------------------------------------------------------

VENDOR_CLAUDE: Final[Vendor] = "claude"
"""Claude Code: ``~/.claude/projects/**/*.jsonl``, ``claude_swap`` accounts."""

VENDOR_CODEX: Final[Vendor] = "codex"
"""Codex (OpenAI): ``~/.codex/sessions/**/rollout-*.jsonl``, no switching."""

VENDORS: Final[tuple[Vendor, ...]] = (VENDOR_CLAUDE, VENDOR_CODEX)
"""Every vendor, in menu order. Claude first - it owns the accounts section."""

VENDOR_LABELS: Final[Mapping[Vendor, str]] = {
    VENDOR_CLAUDE: "Claude",
    VENDOR_CODEX: "Codex",
}
"""Display labels. One definition so the title, the accounts section and the
cost section cannot disagree about capitalisation."""

VENDOR_KEY_SEPARATOR: Final[str] = ":"
"""Separator in a :data:`VendorModelKey`. Not configurable: it is baked into
the on-disk rollup keys, so changing it would orphan every stored day."""

_VENDOR_PREFIXES: Final[tuple[tuple[str, Vendor], ...]] = tuple(
    (f"{v}{VENDOR_KEY_SEPARATOR}", v) for v in VENDORS
)


def is_vendor(value: Any) -> bool:
    """True when *value* is one of the :data:`VENDORS` literals."""
    return isinstance(value, str) and value in VENDORS


def vendor_label(vendor: Vendor) -> str:
    """Display label for a vendor, e.g. ``"Codex"``.

    Falls back to the raw string for a vendor this build does not know, so a
    newer rollup file never renders a blank section.
    """
    return VENDOR_LABELS.get(vendor, str(vendor))


def make_vendor_key(vendor: Vendor, raw_model: str) -> VendorModelKey:
    """Build the canonical rollup key for ``(vendor, raw_model)``.

    ``("codex", "gpt-5.6-sol")`` -> ``"codex:gpt-5.6-sol"``.
    ``("claude", "claude-fable-5")`` -> ``"claude-fable-5"`` - claude is the
    default vendor and its keys stay bare, which is what makes the existing
    ``rollups.json`` already canonical (see :data:`VendorModelKey`).

    Idempotent in both directions: an already-qualified *raw_model* keeps its
    own prefix (its vendor wins over the *vendor* argument, since the string
    states it explicitly), and a redundant ``"claude:"`` prefix is collapsed
    away. So every ingress point can call this without tracking whether some
    earlier layer already did.

    Only the **first** separator is significant, so an exotic model string
    containing colons (a Bedrock ARN) round-trips through
    :func:`split_vendor_key` unharmed.
    """
    if is_vendor_qualified(raw_model):
        stated, bare = split_vendor_key(raw_model)
        return raw_model if stated != VENDOR_CLAUDE else bare
    if vendor == VENDOR_CLAUDE:
        return raw_model
    return f"{vendor}{VENDOR_KEY_SEPARATOR}{raw_model}"


def is_vendor_qualified(key: str) -> bool:
    """True when *key* already carries a known vendor prefix.

    Deliberately checks against the closed :data:`VENDORS` set rather than
    "contains a colon": a Bedrock ARN (``arn:aws:bedrock:…``) contains colons
    and is **not** vendor-qualified.
    """
    if not isinstance(key, str):
        return False
    return any(key.startswith(prefix) for prefix, _ in _VENDOR_PREFIXES)


def split_vendor_key(key: VendorModelKey) -> tuple[Vendor, str]:
    """Split into ``(vendor, raw_model)``.

    An unqualified key is attributed to :data:`VENDOR_CLAUDE` - the migration
    rule for every model key written before Codex support existed. Total:
    never raises.
    """
    if isinstance(key, str):
        for prefix, vendor in _VENDOR_PREFIXES:
            if key.startswith(prefix):
                return vendor, key[len(prefix) :]
    return VENDOR_CLAUDE, str(key)


def vendor_of_key(key: VendorModelKey) -> Vendor:
    """Vendor half of a rollup key; :data:`VENDOR_CLAUDE` when unqualified."""
    return split_vendor_key(key)[0]


def raw_model_of_key(key: VendorModelKey) -> str:
    """Model half of a rollup key - what the menu actually shows.

    ``"codex:gpt-5.6-sol"`` -> ``"gpt-5.6-sol"``. Use this anywhere a raw model
    name reaches the user or :attr:`CostBreakdown.unknown_models`; a user must
    never be shown the storage key.
    """
    return split_vendor_key(key)[1]


def normalize_model_key(key: str, *, default_vendor: Vendor = VENDOR_CLAUDE) -> VendorModelKey:
    """Canonicalise one model key. Total and idempotent.

    This is **the** migration function, and on a pre-Codex ``rollups.json`` it
    is the *identity*: a bare ``"claude-fable-5-20260514"`` is already the
    canonical spelling for claude, so the whole existing file loads unchanged
    and is attributed to :data:`VENDOR_CLAUDE` with nothing rewritten.

    What it does change is the redundant spelling: ``"claude:claude-fable-5"``
    collapses onto ``"claude-fable-5"``, so a key written by hand, or by a
    build that qualified everything, merges with the bare entry instead of
    becoming a second row for the same model. Non-claude keys pass through
    untouched.

    *default_vendor* applies only to an unqualified key, and exists so a
    non-claude producer can normalise its own bare output.
    """
    return make_vendor_key(default_vendor, key)


def unknown_model_key(vendor: Vendor = VENDOR_CLAUDE) -> VendorModelKey:
    """The per-vendor unknown bucket: ``"unknown"``, ``"codex:unknown"``.

    Per-vendor rather than global so a Codex model with no published rate
    (``codex-auto-review``) never shares a menu row - or a ``$0`` explanation -
    with an unrecognised Claude model (SPEC 3.3 trap 5, SPEC-CODEX 2.1/3).
    Claude's bucket is bare :data:`UNKNOWN_MODEL`, unchanged from before Codex
    existed.
    """
    return make_vendor_key(vendor, UNKNOWN_MODEL)


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

TITLE_ICON: Final[str] = "⇄"
"""The menu-bar glyph (SPEC 4.1). Keep it stable - the user finds the widget
by this glyph, so it must not change between releases or states."""

NOTIONAL_LABEL: Final[str] = "notional, API list prices"
"""Exact wording required next to any cost figure (SPEC 4.3 honesty rule)."""

UNKNOWN_MODEL: Final[ModelKey] = "unknown"
"""Canonical bucket for a model string the price table does not recognise.
Tokens are still counted; the price is ``$0``; the raw name is surfaced in the
menu via :attr:`CostBreakdown.unknown_models` (SPEC 3.3 trap 5)."""

DAY_KEY_FORMAT: Final[str] = "%Y-%m-%d"
"""``strftime``/``strptime`` format for a :data:`DayKey`."""

CACHE_WRITE_5M_MULTIPLIER: Final[float] = 1.25
"""5-minute cache-write price = base input price x this (SPEC 3.4)."""

CACHE_WRITE_1H_MULTIPLIER: Final[float] = 2.0
"""1-hour cache-write price = base input price x this (SPEC 3.4)."""

CACHE_READ_MULTIPLIER: Final[float] = 0.1
"""Cache-read price = base input price x this (SPEC 3.4)."""

ALERT_ALL_EXHAUSTED: Final[str] = "all-exhausted"
"""claude-swap ``AllExhaustedEvent.kind`` — no account has headroom left."""

ALERT_ACCOUNT_QUARANTINED: Final[str] = "account-quarantined"
"""claude-swap ``QuarantineEvent.kind`` — one account's lineage is dead."""

ALERT_ERROR: Final[str] = "error"
"""claude-swap ``ErrorEvent.kind``, and our own engine-unavailable alert."""

ALERT_EXTERNAL_SWITCH: Final[str] = "external-switch"
"""OURS, not claude-swap's - the active login changed and the widget did not do
it (a rival ``cswap`` actor, a ``/login``, or a running session refreshing its
own token back into the shared default). claude-swap emits no event for this
because from its side nothing happened; the widget can only see it by comparing
the active slot tick to tick."""

ALERT_NO_TARGET: Final[str] = "no-target"
"""OURS - the engine evaluated the fleet and found nowhere to go
(``NoSwitchEvent`` with reason ``no-viable-target`` / ``no-candidates``). Every
other ``no-switch`` reason means "nothing to do"; these two mean "something to
do and no way to do it", which is a standing state the operator must see rather
than a DEBUG line that also CLEARS whatever alert was standing."""

ALERT_GHOST_FLIP: Final[str] = "ghost-flip"
"""OURS - an external active-account change that claude-swap.log does NOT
record as a ``cswap`` switch: a running Claude Code session rewrote
``~/.claude.json`` to its own login while the Keychain still holds the slot
claude-swap switched to (2026-09-24: six flips back to account 1, none of them
a ``Switched from account`` line). Distinct from :data:`ALERT_EXTERNAL_SWITCH`
because the remedy differs: a rival ``cswap`` actor is stopped by stopping it,
a config-only rewrite by restarting or isolating the sessions that do it."""

ALERT_UNMANAGED_LOGIN: Final[str] = "unmanaged-login"
"""OURS - Claude Code is signed in to an account no claude-swap slot holds (a
fresh ``/login`` into a new account or organisation). The engine then refuses
to act - its ``unmanaged-active-account`` no-switch is a quiet tick that also
clears any standing verdict - so auto-switch is paused with nothing on screen,
and any switch, a menu click included, parks that login in ``cswap unclaimed``,
from which nothing restores it (2026-09-30: a new Team seat lost twice that
way). The remedy is ``cswap add`` while the login is live."""

ALERT_ACCOUNT_CHOICE: Final[str] = "account_choice"
"""OURS - the widget just moved the default login while live default-profile
Claude Code sessions (followers) were running. From Claude Code 2.1.333 each of
them will ask which account to use on its next message ("This session belongs
to another account"), unless ``account_dialog_off`` is on AND every follower
runs a build that honours ``CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG`` (2.1.337+).
Raised once per switch episode, never for a switch with no followers."""

ALERT_KINDS: Final[tuple[str, ...]] = (
    ALERT_ALL_EXHAUSTED,
    ALERT_ACCOUNT_QUARANTINED,
    ALERT_ERROR,
    ALERT_EXTERNAL_SWITCH,
    ALERT_NO_TARGET,
    ALERT_GHOST_FLIP,
    ALERT_UNMANAGED_LOGIN,
    ALERT_ACCOUNT_CHOICE,
)
"""Every autoswitch verdict the menu bar renders as a standing alert.

One definition so the adapter that RAISES a verdict and the two renderers that
match on it cannot drift apart - the same reason :data:`VENDOR_CLAUDE` exists.
Before 2026-08-26 these three strings were written as raw literals in five
places across two modules, with no test crossing the seam.
"""

FETCH_FAILING_MIN_FAILURES: Final[int] = 3
"""Consecutive failed usage polls (a 4xx other than 401/429) before a
claude-swap slot is annotated ``fetch-failing``. One refusal can be a blip;
three in a row (~30 min at upstream's cadence) is a standing state."""

GHOST_FLIP_FIGHT_COUNT: Final[int] = 3
"""Ghost flips (:data:`ALERT_GHOST_FLIP`) onto one slot within
:data:`GHOST_FLIP_WINDOW_SECONDS` that turn the alert into a "login fight"."""

GHOST_FLIP_WINDOW_SECONDS: Final[float] = 3600.0
"""Window over which ghost flips onto one slot are counted (in memory only)."""

ATTENTION_PCT: Final[Pct] = 100.0
"""At or above this percentage the UI appends ``(!)`` to a window
(SPEC 4.2 shows ``Fable 100% (!)``). Single definition so the title renderer
and the menu renderer cannot disagree."""

STALE_USAGE_SECONDS: Final[float] = 300.0
"""Display threshold only. When :attr:`AccountRow.usage_age_seconds` exceeds
this, the menu must show the age rather than implying live data
(SPEC 4.3). It never triggers an API call of our own."""

COUNTER_FIELDS: Final[tuple[str, ...]] = (
    "input",
    "output",
    "cache_write_5m",
    "cache_write_1h",
    "cache_read",
)
"""Canonical order of the five token counters.

This order is the wire order of :meth:`ModelUsage.as_counters` /
:meth:`ModelUsage.from_counters` and therefore the layout of the mutable
``list[int]`` the indexer accumulates into. Do not reorder.
"""


def _env_path(var: str, default: Path) -> Path:
    """Return ``$var`` as a path if set and non-empty, else *default*.

    Exists so tests can redirect state and transcript roots without writing
    into the installed package.
    """
    raw = os.environ.get(var)
    return Path(raw).expanduser() if raw else default


WIDGET_HOME: Final[Path] = _env_path(
    # Project root, NOT the package dir: runtime state must not live inside the
    # importable package, where a reinstall would clobber the accumulated
    # rollup/scan state. SPEC 3 places both stores at the project root.
    "CC_USAGE_WIDGET_HOME", Path(__file__).resolve().parent.parent
)
"""Directory holding our persisted state. Defaults to the package directory,
matching SPEC 3's tree (``cc_usage_widget/settings.json``). Override with
``CC_USAGE_WIDGET_HOME``."""

SETTINGS_PATH: Final[Path] = WIDGET_HOME / "settings.json"
"""User preferences (SPEC 3). Created on first run from
:data:`SETTINGS_DEFAULTS`."""

SCAN_STATE_PATH: Final[Path] = WIDGET_HOME / "scan_state.json"
"""Per-file scan state (SPEC 3.2). Pure cache - safe to delete, costs one
re-index."""

ROLLUPS_PATH: Final[Path] = WIDGET_HOME / "rollups.json"
"""Daily token rollups (SPEC 2.2). Pure cache - safe to delete, costs one
re-index."""

AUDIT_STATE_PATH: Final[Path] = WIDGET_HOME / "audit_state.json"
"""Sidecar for the daily self-audit tick (roadmap item 2).

Holds ``{"last_audit_day": "YYYY-MM-DD", "last_audit_at": epoch,
"last_drift_cells": n}`` and nothing else. Pure cache: deleting it costs one
extra audit pass. Deliberately **not** part of ``scan_state.json`` - that file
is per-file offsets and is rewritten by two indexers on two threads.
"""

HISTORY_DB_PATH: Final[Path] = _env_path(
    "CC_USAGE_WIDGET_HISTORY_DB", WIDGET_HOME / "history.sqlite"
)
"""Append-only long-term mirror of the daily rollups (roadmap item 8).

NOT a cache. :data:`ROLLUPS_PATH` is pruned to ``lookback_days`` on every save
and ``~/.claude/projects`` is pruned by Claude Code on its own schedule, so a
day that ages out is unreconstructible: this file is the only record of it.
Deleting it therefore costs history rather than correctness - the widget renders
the same menu without it - but the loss is permanent, which is why it is the one
state file the widget never rewrites wholesale.

Written by ``history.py`` only, 0600, and git-ignored (the widget home is a git
checkout). Holds day keys, :data:`VendorModelKey` strings, integer token
counters and a notional dollar figure - no prompt, completion, tool result, git
branch or file path ever reaches it.

With ``cost_by_project_enabled`` on (roadmap item 6) the second table,
``daily_project``, additionally holds a **project name**: one path component,
the basename of the working directory a session ran in, capped at 64
characters. That is the only string in this file that came out of a transcript
rather than out of a model name, it is named in ``history.PROJECT_COLUMNS`` and
asserted there, and the setting switches it off entirely.
"""

PROJECTS_DIR: Final[Path] = _env_path(
    "CC_USAGE_WIDGET_PROJECTS_DIR", Path.home() / ".claude" / "projects"
)
"""Root of the transcript corpus scanned for ``**/*.jsonl`` (SPEC 1).
Override with ``CC_USAGE_WIDGET_PROJECTS_DIR`` to point tests at fixtures."""

CODEX_SESSIONS_DIR: Final[Path] = _env_path(
    "CC_USAGE_WIDGET_CODEX_SESSIONS_DIR", Path.home() / ".codex" / "sessions"
)
"""Root of the Codex corpus, scanned for ``**/rollout-*.jsonl``
(SPEC-CODEX 1: 15 GB / ~3,000 files, 90 touched in 24 h).

**Read-only.** Nothing in this package may write, move or truncate anything
under ``~/.codex``; our own state lives in :data:`WIDGET_HOME`. Its absence is
normal, not an error - a Claude-only user simply gets no Codex section
(SPEC-CODEX 5.5). Override with ``CC_USAGE_WIDGET_CODEX_SESSIONS_DIR`` to point
tests at a fixture tree.
"""

CODEX_SCAN_STATE_PATH: Final[Path] = WIDGET_HOME / "codex_scan_state.json"
"""Per-file scan state for the Codex corpus (SPEC-CODEX 4).

A **separate file** from :data:`SCAN_STATE_PATH`, deliberately:

* the live Claude ``scan_state.json`` (≈860 KB, ~3,200 entries) keeps its exact
  existing shape, so shipping Codex support cannot cost a Claude re-index;
* two indexers on two background threads never contend on one atomic
  temp-file + ``os.replace`` write;
* deleting one vendor's cache re-indexes only that vendor.

The two vendors still share **one** :data:`ROLLUPS_PATH`, because the rollup is
keyed by :data:`VendorModelKey` and the cost windows must span both vendors
(SPEC-CODEX 5.2).
"""

# --- live per-account Codex quota (SPEC-CODEX 6) ---------------------------

CODEX_ACCOUNTS_DIR: Final[Path] = _env_path(
    "CC_USAGE_WIDGET_CODEX_ACCOUNTS_DIR", WIDGET_HOME / "codex-accounts"
)
"""One ``CODEX_HOME`` directory per tracked Codex account, named by its
``chatgpt_account_id``: ``codex-accounts/<account_id>/auth.json``.

Each is populated ONCE by ``CODEX_HOME=<dir> codex login`` (browser flow, with
the workspace picker) and is written by nothing else in phase 1 - the widget
only reads ``tokens.access_token`` and ``tokens.account_id`` from it. Dirs are
0700 and files 0600; a world-readable credential is refused, not used.
``~/.codex`` is deliberately NOT one of these: the ChatGPT desktop app's own
``codex app-server`` refreshes that file, and the widget never writes there.
Git-ignored (the widget home is a git checkout)."""

CODEX_ACCOUNTS_REGISTRY_PATH: Final[Path] = _env_path(
    "CC_USAGE_WIDGET_CODEX_ACCOUNTS_REGISTRY", WIDGET_HOME / "codex_accounts.json"
)
"""``{"version": 1, "accounts": [{account_id, alias, enabled, order}]}`` -
per-account alias / enable / order. Lives outside ``settings.json`` because
:func:`normalize_settings` keeps flat scalars only. Holds no token, no email,
no percentage; the alias is the only free text and the user typed it."""

CODEX_QUOTA_SNAPSHOTS_PATH: Final[Path] = _env_path(
    "CC_USAGE_WIDGET_CODEX_QUOTA_SNAPSHOTS", WIDGET_HOME / "codex_quota_snapshots.json"
)
"""Sidecar of the last fetched quota per account plus any standing sentinel,
so a restart shows the last reading with its TRUE age (and a dead credential
as dead) before the first fetch lands - the same reason
:data:`CODEX_SCAN_STATE_PATH` has a quota sidecar."""

CODEX_AUTH_PATH: Final[Path] = _env_path(
    "CC_USAGE_WIDGET_CODEX_AUTH_PATH", Path.home() / ".codex" / "auth.json"
)
"""The Codex CLI's OWN credential file - read for exactly one field,
``tokens.account_id``, to mark which tracked account is the active login.
Never opened for writing, never used for a request (SPEC-CODEX 6)."""

CODEX_USAGE_URL: Final[str] = "https://chatgpt.com/backend-api/wham/usage"
"""``GET`` with ``Authorization: Bearer <access_token>`` and
``ChatGPT-Account-Id: <tokens.account_id>``; reports the plan's rate limits
without invoking a model (probed 2026-09-09: ``plan_type``, ``email``,
``rate_limit.primary_window`` / ``secondary_window``, ``additional_rate_limits``)."""

CODEX_WINDOW_SECONDS_WEEKLY: Final[int] = 604_800
"""``limit_window_seconds`` of the weekly window as the endpoint reports it."""

CODEX_WINDOW_SECONDS_FIVE_HOUR: Final[int] = 18_000
"""``limit_window_seconds`` of the 5-hour window as the endpoint reports it."""

CODEX_FETCH_STALE_SECONDS: Final[float] = 900.0
"""Age past which a fetched Codex snapshot carries an ``old`` note (three
missed 300 s polls)."""

CODEX_FETCH_EXPIRE_SECONDS: Final[float] = 21_600.0
"""Age past which a fetched snapshot's bars are WITHHELD (6 h): the row stays,
showing the reason instead of a number (SPEC 4.3: stale replaces, never sits
beside)."""

CODEX_RELOGIN_WARN_SECONDS: Final[float] = 172_800.0
"""How long before the stored access token's ``exp`` the row starts saying
``relogin in <n>`` (48 h). Phase 1 never refreshes tokens (SPEC-CODEX 6)."""

NOTIFY_EXPIRING_SECONDS: Final[float] = 86_400.0
"""How close to its access token's ``exp`` a Codex row earns ONE pre-expiry
notification (``notify.py``, ledger key ``expiring:<row>``). 24 h: half the
dim menu countdown (:data:`CODEX_RELOGIN_WARN_SECONDS`), and still a working
day ahead of the moment the row turns into ``relogin``."""

ATTENTION_REARM_SECONDS: Final[float] = 86_400.0
"""How long a STANDING Codex ``warn`` notification (``attention:codex:*:warn``
- a dead login, no access, offline) stays quiet before it is sent again. Once
a day: a dead login that was announced once on Sep 20 and then never again is
how four rows sat on ``relogin`` for five days. Codex only - Claude sentinel
keys are not re-armed (see ``notify.py``)."""

CODEX_ACTIVE_GRACE_SECONDS: Final[float] = 600.0
"""How long the previously seen active ``account_id`` is kept when
:data:`CODEX_AUTH_PATH` is momentarily unreadable (the desktop app rewrites it)."""

CODEX_PSEUDO_ACCOUNT_SLOT: Final[int] = 0
"""``slot`` of the transcript-derived Codex pseudo-account (SPEC-CODEX 4).
Real claude-swap slots start at 1; live per-account Codex rows (SPEC-CODEX 6)
take NEGATIVE slots (``-1, -2, ...`` in registry order), so the three kinds
never collide and :func:`merge_quota_rows` can tell them apart by slot."""

# --- Antigravity & Gemini model availability -------------------------------

ANTIGRAVITY_SNAPSHOT_PATH: Final[Path] = _env_path(
    "CC_USAGE_WIDGET_ANTIGRAVITY_SNAPSHOT", WIDGET_HOME / "antigravity_snapshot.json"
)
"""Sanitized cache of the last Antigravity & Gemini availability probe (0600).
Holds no API keys, tokens, emails, workspace paths, or conversation titles."""

ANTIGRAVITY_STATUSLINE_PATH: Final[Path] = _env_path(
    "CC_USAGE_WIDGET_ANTIGRAVITY_STATUSLINE", WIDGET_HOME / "antigravity_statusline.json"
)
"""Optional sanitized sidecar written by an Antigravity CLI ``statusLine`` hook
(0600, stripped of email/cwd/title/transcript_path)."""

GEMINI_API_KEY_PATH: Final[Path] = _env_path(
    "CC_USAGE_WIDGET_GEMINI_API_KEY_PATH", WIDGET_HOME / "gemini_api_key.json"
)
"""Optional user-configured Gemini Developer API key file (0600 required;
group/world-readable files are refused). Never stored in ``settings.json``."""

# --- Belkins Usage Panel branding & update checker -------------------------

APP_BRAND: Final[str] = "Belkins Usage Panel"
"""Canonical user-facing product name across CLI, menu-bar UI, and notifications."""

WIDGET_VERSION: Final[str] = "1.7.0"
"""Canonical semantic version of this Belkins Usage Panel build."""

APP_REPO: Final[str] = "Belkins/belkins-usage-bar"
"""Upstream GitHub repository checked for Belkins Usage Panel releases."""

UPDATE_CHECK_PATH: Final[Path] = _env_path(
    "CC_USAGE_WIDGET_UPDATE_CHECK", WIDGET_HOME / "update_check.json"
)
"""Cached result of the last update check (0600, public version metadata only;
no secrets, tokens, emails, or workspace paths)."""

UPDATE_CHECK_TTL_SECONDS: Final[float] = 21_600.0
"""TTL for a successful update check cache entry (6 hours)."""

UPDATE_CHECK_FAILURE_TTL_SECONDS: Final[float] = 1_800.0
"""Backoff TTL for a failed or offline update check (30 minutes)."""

CLAUDE_USAGE_PREFILTER: Final[str] = '"usage"'
"""Substring every Claude usage line contains (SPEC 3.2 step 6).

Tested with ``in line`` *before* ``json.loads``; skips ~61% of parses.
"""

CODEX_USAGE_PREFILTER: Final[str] = '"token_count"'
"""Substring a Codex usage line contains (SPEC-CODEX 4)."""

CODEX_MODEL_PREFILTER: Final[str] = '"turn_context"'
"""Substring a Codex **model** line contains (SPEC-CODEX 2.1).

⚠️ Assembly trap. SPEC-CODEX 4 says "prefilter substring is ``token_count``",
but the model is *not* on the usage record - it is on a separate
``turn_context`` record. Prefiltering on ``token_count`` alone therefore drops
every record that carries the model, and the whole corpus attributes to
:func:`unknown_model_key` at ``$0``. The Codex line prefilter must accept
**either** substring::

    if CODEX_USAGE_PREFILTER not in line and CODEX_MODEL_PREFILTER not in line:
        continue

Two ``in`` tests on a line still cost far less than one ``json.loads``, so the
SPEC 2.1 budget is unaffected.
"""

CODEX_WINDOW_MINUTES_WEEKLY: Final[int] = 10_080
"""``rate_limits.primary.window_minutes`` for the weekly Codex window
(SPEC-CODEX 1). A primary window reporting this maps onto
:attr:`AccountRow.seven_day_pct`; any other width must **not** be silently
rendered as a weekly figure - surface it or drop it."""


# ---------------------------------------------------------------------------
# 1. ModelUsage - the five token counters
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ModelUsage:
    """The five token counters for one model (SPEC 3.3).

    Field -> transcript source (top-level fields of ``message.usage`` only):

    ==================  =============================================================
    ``input``           ``usage.input_tokens``
    ``output``          ``usage.output_tokens``
    ``cache_write_5m``  ``usage.cache_creation.ephemeral_5m_input_tokens``
    ``cache_write_1h``  ``usage.cache_creation.ephemeral_1h_input_tokens``
    ``cache_read``      ``usage.cache_read_input_tokens``
    ==================  =============================================================

    Extraction traps the indexer must respect when filling these in:

    * ``usage.iterations`` is a per-attempt breakdown of the *same* request.
      Use the top-level fields only; summing both double-counts.
    * ``usage.cache_creation_input_tokens`` is the **sum** of the 5m and 1h
      sub-fields. Prefer the split fields; fall back to the flat field as
      ``cache_write_5m`` **only** when ``cache_creation`` is absent.
    * A missing or partial ``usage`` object means *skip the record* - never
      construct a zeroed ``ModelUsage`` to stand in for it.

    Immutable and hashable, so it is safe to pass to the AppKit main thread.
    """

    input: int = 0
    output: int = 0
    cache_write_5m: int = 0
    cache_write_1h: int = 0
    cache_read: int = 0

    def __add__(self, other: ModelUsage) -> ModelUsage:
        """Field-wise sum, for accumulating two published snapshots."""
        if not isinstance(other, ModelUsage):
            return NotImplemented
        return ModelUsage(
            input=self.input + other.input,
            output=self.output + other.output,
            cache_write_5m=self.cache_write_5m + other.cache_write_5m,
            cache_write_1h=self.cache_write_1h + other.cache_write_1h,
            cache_read=self.cache_read + other.cache_read,
        )

    def __radd__(self, other: object) -> ModelUsage:
        """Support ``sum(iterable_of_usage)``, whose start value is ``0``."""
        if other is None or (isinstance(other, int) and not isinstance(other, bool) and other == 0):
            return self
        if isinstance(other, ModelUsage):
            return other.__add__(self)
        return NotImplemented

    @property
    def total_tokens(self) -> int:
        """Sum of all five counters - the ``N tok`` figure in the menu."""
        return (
            self.input
            + self.output
            + self.cache_write_5m
            + self.cache_write_1h
            + self.cache_read
        )

    @property
    def is_zero(self) -> bool:
        """True when every counter is zero (row should not be rendered)."""
        return self.total_tokens == 0

    def as_counters(self) -> tuple[int, int, int, int, int]:
        """Return the counters in :data:`COUNTER_FIELDS` order."""
        return (
            self.input,
            self.output,
            self.cache_write_5m,
            self.cache_write_1h,
            self.cache_read,
        )

    @classmethod
    def from_counters(cls, counters: Sequence[int]) -> Self:
        """Build from a 5-element sequence in :data:`COUNTER_FIELDS` order.

        This is the hot-loop bridge: the indexer keeps
        ``dict[ModelKey, list[int]]`` while scanning and calls this once per
        model at publish time.

        Raises:
            ValueError: if *counters* does not have exactly five elements.
        """
        if len(counters) != len(COUNTER_FIELDS):
            raise ValueError(
                f"expected {len(COUNTER_FIELDS)} counters, got {len(counters)}"
            )
        return cls(
            input=int(counters[0]),
            output=int(counters[1]),
            cache_write_5m=int(counters[2]),
            cache_write_1h=int(counters[3]),
            cache_read=int(counters[4]),
        )

    @classmethod
    def from_codex_last_token_usage(cls, usage: Any) -> ModelUsage | None:
        """Map one Codex turn onto the five counters, or ``None`` to skip.

        **This method is the assembly invariant for Codex cost.** The five
        counters were named for Anthropic's disjoint reporting; OpenAI reports
        an overlapping shape. If the indexer and the price table disagreed
        about which slot holds cached input, every Codex dollar would be
        silently wrong and no test in either module would notice. So the
        mapping is defined once, here, and both sides read it from here.

        Pass ``payload.info.last_token_usage`` (the **per-turn** block), never
        ``total_token_usage`` - SPEC-CODEX 2.2: ``total_*`` is cumulative *and*
        resets mid-session (measured: 252,100,617 summed per-turn vs a final
        ``total`` of 230,324,294), so it is neither a delta nor a total.

        Slot mapping, and why:

        ==================  ==========================================================
        ``input``           ``input_tokens - cached_input_tokens`` - **uncached**
                            input. SPEC-CODEX 2.3: OpenAI's ``cached_input_tokens``
                            is a *subset* of ``input_tokens``, so subtracting here
                            is what keeps the five counters disjoint, exactly as
                            Anthropic already reports them. Clamped at 0.
        ``cache_read``      ``cached_input_tokens`` - priced at the model's
                            **published** cached rate, not a derived multiple
                            (:attr:`ModelPrice.cached_input_usd_per_mtok`).
        ``cache_write_5m``  ``cache_write_input_tokens`` - priced at the model's
                            published "Cache writes" rate
                            (:attr:`ModelPrice.cache_write_usd_per_mtok`), or its
                            input rate where none is published - never Claude's
                            ``1.25x``.
        ``cache_write_1h``  Always 0 - OpenAI publishes no 1-hour cache tier.
        ``output``          ``output_tokens``. ``reasoning_output_tokens`` is a
                            *subset* of it and is **not** added (SPEC-CODEX 3).
        ==================  ==========================================================

        Consequence for display: for a Codex row, ``input`` reads as *uncached*
        input and ``input + cache_read`` reconstitutes OpenAI's
        ``input_tokens``. :attr:`total_tokens` is therefore already free of
        double counting and is directly comparable with a Claude row.

        Returns ``None`` when *usage* is not a mapping or carries none of the
        four fields - a malformed record is skipped, never counted as zeros
        (SPEC 3.3 trap 6).
        """
        if not isinstance(usage, Mapping):
            return None
        fields = (
            "input_tokens",
            "cached_input_tokens",
            "cache_write_input_tokens",
            "output_tokens",
        )
        if not any(key in usage for key in fields):
            return None
        try:
            raw_input = _as_int(usage.get("input_tokens", 0) or 0, "input_tokens")
            cached = _as_int(usage.get("cached_input_tokens", 0) or 0, "cached_input_tokens")
            written = _as_int(
                usage.get("cache_write_input_tokens", 0) or 0, "cache_write_input_tokens"
            )
            output = _as_int(usage.get("output_tokens", 0) or 0, "output_tokens")
        except (TypeError, ValueError):
            return None
        if raw_input < 0 or cached < 0 or written < 0 or output < 0:
            return None
        # Clamp rather than trust: a negative uncached figure would mean the
        # provider reported cached > input, and silently negative counters
        # would subtract real money from the day's total.
        return cls(
            input=max(0, raw_input - cached),
            output=output,
            cache_write_5m=written,
            cache_write_1h=0,
            cache_read=cached,
        )

    def to_json(self) -> dict[str, int]:
        """On-disk form: ``{"input": .., "output": .., ...}``."""
        return {
            "input": self.input,
            "output": self.output,
            "cache_write_5m": self.cache_write_5m,
            "cache_write_1h": self.cache_write_1h,
            "cache_read": self.cache_read,
        }

    @classmethod
    def from_json(cls, obj: Mapping[str, Any]) -> Self:
        """Inverse of :meth:`to_json`.

        Missing counters default to 0 (forward-compatible with a future sixth
        counter being added by a newer build).

        Raises:
            TypeError: if *obj* is not a mapping.
            ValueError: if a present counter is not an integer value.
        """
        if not isinstance(obj, Mapping):
            raise TypeError(f"ModelUsage.from_json expects a mapping, got {type(obj)!r}")
        return cls(
            input=_as_int(obj.get("input", 0), "input"),
            output=_as_int(obj.get("output", 0), "output"),
            cache_write_5m=_as_int(obj.get("cache_write_5m", 0), "cache_write_5m"),
            cache_write_1h=_as_int(obj.get("cache_write_1h", 0), "cache_write_1h"),
            cache_read=_as_int(obj.get("cache_read", 0), "cache_read"),
        )


ZERO_USAGE: Final[ModelUsage] = ModelUsage()
"""Shared all-zero instance. Use as an identity element; never as a stand-in
for a record whose ``usage`` was missing."""


def _as_int(value: Any, field_name: str) -> int:
    """Coerce a JSON value to ``int``, raising ``ValueError`` on junk."""
    if isinstance(value, bool):
        raise ValueError(f"{field_name}: expected an int, got bool")
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    raise ValueError(f"{field_name}: expected an int, got {value!r}")


# ---------------------------------------------------------------------------
# 2. DayRollup - one local day's usage, keyed by raw model string
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DayRollup:
    """All token usage attributed to one local calendar day.

    ``models`` is keyed by :data:`VendorModelKey`: a bare model string for
    claude (``"claude-fable-5-20260514"``), prefixed for anything else
    (``"codex:gpt-5.6-sol"``).

    **A bare key means claude**, so the pre-existing Claude indexer - which
    emits raw ``message.model`` strings and knows nothing about vendors - is
    already emitting canonical keys, and needs no change. The constructor
    stores what it is given verbatim; canonicalisation happens at every
    *ingress to storage*, where it is idempotent and cannot double-count:

    * :meth:`from_json` - disk load of a pre-Codex ``rollups.json`` (identity
      on every bare key in it);
    * :meth:`merged` - both sides, so two spellings of one model can never end
      up as two rows;
    * :meth:`RollupStore.merge` - must call :meth:`with_normalized_keys` on
      every incoming delta.

    Anything reading ``models`` must treat keys as :data:`VendorModelKey` -
    :func:`vendor_of_key` to attribute, :func:`raw_model_of_key` before showing
    a name to the user. Never render the storage key, and never assume a key is
    a bare model name.

    On-disk shape (SPEC 2.2) is unchanged at ``{date: {model: {5 counters}}}``.
    :meth:`to_json` serialises the model map *only* - the date is the key in
    the enclosing dict. Use :func:`rollups_to_json` / :func:`rollups_from_json`
    for the whole file.
    """

    day: DayKey
    models: Mapping[ModelKey, ModelUsage] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """Defensively copy *models* so callers cannot mutate a frozen value."""
        object.__setattr__(self, "models", dict(self.models))

    def __hash__(self) -> int:
        """Hash over the day plus the sorted model map.

        Defined explicitly because the auto-generated frozen ``__hash__``
        would raise on the ``dict`` field.
        """
        return hash((self.day, tuple(sorted(self.models.items()))))

    @property
    def total(self) -> ModelUsage:
        """Field-wise sum across every model in this day."""
        acc = [0, 0, 0, 0, 0]
        for usage in self.models.values():
            for i, value in enumerate(usage.as_counters()):
                acc[i] += value
        return ModelUsage.from_counters(acc)

    @property
    def total_tokens(self) -> int:
        """Total tokens across every model in this day."""
        return sum(u.total_tokens for u in self.models.values())

    @property
    def vendors(self) -> tuple[Vendor, ...]:
        """Vendors present in this day, in :data:`VENDORS` order.

        Drives the "Claude-only users see no Codex section" rule
        (SPEC-CODEX 5.5): an absent vendor is simply not listed.
        """
        seen = {vendor_of_key(key) for key in self.models}
        return tuple(v for v in VENDORS if v in seen)

    def with_normalized_keys(self, *, default_vendor: Vendor = VENDOR_CLAUDE) -> DayRollup:
        """Return this rollup with every key in canonical form. Idempotent.

        Unqualified keys are attributed to *default_vendor* (claude, per the
        migration rule) and a redundant ``"claude:"`` prefix is collapsed. If
        both spellings of the same model are present, their counters are
        **summed** rather than one shadowing the other - that collision is
        exactly the double-count this method exists to prevent.

        Returns ``self`` unchanged when every key is already canonical, which
        is the case for every all-Claude rollup, so the steady-state merge path
        allocates nothing.
        """
        if all(
            normalize_model_key(key, default_vendor=default_vendor) == key
            for key in self.models
        ):
            return self
        models: dict[VendorModelKey, ModelUsage] = {}
        for key, usage in self.models.items():
            normalized = normalize_model_key(str(key), default_vendor=default_vendor)
            existing = models.get(normalized)
            models[normalized] = usage if existing is None else existing + usage
        return DayRollup(day=self.day, models=models)

    def usage_for(self, model: VendorModelKey) -> ModelUsage:
        """Usage for one model key, or :data:`ZERO_USAGE` if absent.

        Accepts either spelling: an exact hit wins, otherwise the key is
        normalised and retried, so a caller holding a bare
        ``"claude-fable-5-…"`` still finds the migrated entry.
        """
        found = self.models.get(model)
        if found is not None:
            return found
        return self.models.get(normalize_model_key(str(model)), ZERO_USAGE)

    def usage_for_vendor(self, vendor: Vendor) -> ModelUsage:
        """Field-wise sum across every model belonging to *vendor*."""
        acc = [0, 0, 0, 0, 0]
        for key, usage in self.models.items():
            if vendor_of_key(key) != vendor:
                continue
            for i, value in enumerate(usage.as_counters()):
                acc[i] += value
        return ModelUsage.from_counters(acc)

    def merged(self, other: DayRollup) -> DayRollup:
        """Return a new rollup summing *self* and *other* per model.

        Both sides are key-normalised first, so merging a bare-keyed delta into
        a migrated on-disk day sums into one entry instead of producing two
        rows for the same model.

        Raises:
            ValueError: if the two rollups are for different days - silently
                merging across days would corrupt the day buckets.
        """
        if self.day != other.day:
            raise ValueError(f"cannot merge day {other.day!r} into day {self.day!r}")
        models: dict[VendorModelKey, ModelUsage] = dict(
            self.with_normalized_keys().models
        )
        for model, usage in other.with_normalized_keys().models.items():
            existing = models.get(model)
            models[model] = usage if existing is None else existing + usage
        return DayRollup(day=self.day, models=models)

    def to_json(self) -> dict[str, dict[str, int]]:
        """Serialise the model map only; the date is the enclosing key.

        Keys are written canonical, so a Claude-only file this build writes is
        byte-identical to what previous builds wrote, and the next load is a
        no-op either way.
        """
        return {
            model: usage.to_json()
            for model, usage in self.with_normalized_keys().models.items()
        }

    @classmethod
    def from_json(cls, day: DayKey, obj: Mapping[str, Any]) -> Self:
        """Inverse of :meth:`to_json`, given the *day* from the enclosing key.

        **This is the ``rollups.json`` migration**, and for a pre-Codex file it
        is a no-op by construction: every key is passed through
        :func:`normalize_model_key`, and a bare Claude model string is already
        the canonical form, so such a file loads with its usage attributed to
        :data:`VENDOR_CLAUDE` with nothing rewritten, no re-index and no data
        loss. The only key that actually changes is a redundant
        ``"claude:"``-prefixed one, which collapses onto its bare form and is
        summed into it rather than becoming a duplicate row.

        Raises:
            TypeError: if *obj* is not a mapping.
            ValueError: if *day* is not a valid :data:`DayKey`, or a counter
                block is malformed.
        """
        parse_day_key(day)  # validates, raises ValueError on junk
        if not isinstance(obj, Mapping):
            raise TypeError(f"DayRollup.from_json expects a mapping, got {type(obj)!r}")
        models: dict[VendorModelKey, ModelUsage] = {}
        for model, raw in obj.items():
            key = normalize_model_key(str(model))
            usage = ModelUsage.from_json(raw)
            existing = models.get(key)
            models[key] = usage if existing is None else existing + usage
        return cls(day=day, models=models)


# ---------------------------------------------------------------------------
# 3. FileScanState - per-transcript incremental scan bookkeeping
# ---------------------------------------------------------------------------


class _Keep:
    """Sentinel type for "leave this field as it was" (see
    :meth:`FileScanState.advanced`)."""

    __slots__ = ()

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return "<KEEP>"


_KEEP: Final[_Keep] = _Keep()


@dataclass(frozen=True, slots=True)
class LedgerEntry:
    """One ``(day, model) -> counters`` contribution made by a single file.

    The unit of the **per-file contribution ledger** (roadmap item 1). Before
    it existed, ``RollupStore.merge`` was a plain addition and the scan state
    remembered only *how far* a file had been read - so any re-read from byte 0
    (an inode change, a truncation, a lost state entry) added that file's whole
    history on top of what the store already held. Live day/model cells were
    inflated up to 1,650x by exactly that path.

    Recording what each file put in makes the addition reversible: the store
    can be told to :meth:`RollupStore.retract` a file's remembered contribution
    before the re-read adds it again.

    ``counters`` is in :data:`COUNTER_FIELDS` order, i.e. the wire order of
    :meth:`ModelUsage.as_counters`. A tuple, not a list, because
    :class:`FileScanState` is frozen **and hashable** and a mutable member
    would break both.
    """

    day: DayKey
    model: ModelKey
    counters: tuple[int, int, int, int, int]

    @property
    def usage(self) -> ModelUsage:
        """The contribution as a :class:`ModelUsage`."""
        return ModelUsage.from_counters(self.counters)


def ledger_from_counters(
    counters: Mapping[DayKey, Mapping[ModelKey, Sequence[int]]],
) -> tuple[LedgerEntry, ...]:
    """Build a ledger from the indexer's mutable ``{day: {model: [5]}}`` shape.

    Zero rows are dropped: a contribution of nothing is not worth a byte on
    disk and retracting it is a no-op anyway. Sorted, so two runs that counted
    the same thing serialise identically.
    """
    out: list[LedgerEntry] = []
    for day in sorted(counters):
        models = counters[day]
        for model in sorted(models):
            values = tuple(int(v) for v in models[model])
            if len(values) != len(COUNTER_FIELDS) or not any(values):
                continue
            out.append(LedgerEntry(day=str(day), model=str(model), counters=values))  # type: ignore[arg-type]
    return tuple(out)


def merge_ledgers(
    base: Sequence[LedgerEntry], extra: Sequence[LedgerEntry]
) -> tuple[LedgerEntry, ...]:
    """Field-wise sum of two ledgers, keyed by ``(day, model)``.

    Used when a file is read *incrementally*: the bytes appended since the last
    pass are a further contribution by the same file, not a replacement for
    what it contributed before.
    """
    acc: dict[tuple[str, str], list[int]] = {}
    for entry in list(base) + list(extra):
        key = (entry.day, entry.model)
        row = acc.get(key)
        if row is None:
            acc[key] = list(entry.counters)
            continue
        for i, value in enumerate(entry.counters):
            row[i] += value
    out: list[LedgerEntry] = []
    for (day, model) in sorted(acc):
        values = tuple(acc[(day, model)])
        if not any(values):
            continue
        out.append(LedgerEntry(day=day, model=model, counters=values))  # type: ignore[arg-type]
    return tuple(out)


def ledger_to_json(
    entries: Sequence[LedgerEntry],
) -> dict[str, dict[str, list[int]]]:
    """Nested ``{day: {model: [5 counters]}}`` - the compact on-disk form."""
    out: dict[str, dict[str, list[int]]] = {}
    for entry in entries:
        out.setdefault(entry.day, {})[entry.model] = list(entry.counters)
    return out


def ledger_from_json(obj: Any) -> tuple[LedgerEntry, ...]:
    """Parse a ledger, **skipping** malformed rows rather than raising.

    Leniency is deliberate and asymmetric with the rest of
    :meth:`FileScanState.from_json`: a rejected *entry* costs a re-read from
    offset 0 with nothing to retract - which is the double-count this ledger
    exists to prevent - so a ledger we cannot read degrades to "this file has
    contributed nothing we can take back", never to "drop the offset too".
    """
    if not isinstance(obj, Mapping):
        return ()
    rows: dict[tuple[str, str], list[int]] = {}
    for day, models in obj.items():
        if not isinstance(models, Mapping):
            continue
        try:
            parse_day_key(str(day))
        except ValueError:
            continue
        for model, counters in models.items():
            if not isinstance(counters, Sequence) or isinstance(counters, (str, bytes)):
                continue
            if len(counters) != len(COUNTER_FIELDS):
                continue
            values: list[int] = []
            ok = True
            for value in counters:
                if isinstance(value, bool) or not isinstance(value, int):
                    ok = False
                    break
                values.append(value if value > 0 else 0)
            if not ok or not any(values):
                continue
            rows[(str(day), str(model))] = values
    return tuple(
        LedgerEntry(day=day, model=model, counters=tuple(rows[(day, model)]))  # type: ignore[arg-type]
        for day, model in sorted(rows)
    )


@dataclass(frozen=True, slots=True)
class FileScanState:
    """Where the scanner left off in one transcript file (SPEC 3.2).

    On-disk, one entry per absolute path::

        {"<abs path>": {"inode": 12345, "size": 7364512,
                        "mtime": 1786956130.1, "offset": 7364512}}

    ``offset`` is the byte position **just past the last complete line** that
    was counted. It can legitimately be smaller than ``size`` when the file
    ended with a partial line that must not be advanced past (SPEC 3.2 step 5).

    ``last_model`` is the fifth, **optional** key, and exists solely for
    SPEC-CODEX 2.1: in a Codex rollout the model is not on the usage record but
    on a preceding ``turn_context`` record, so the extractor is stateful. When
    the next scan resumes mid-file at ``offset``, the ``turn_context`` that set
    the current model is *behind* the offset and will never be re-read; without
    persisting it, every turn after a resume attributes to
    :func:`unknown_model_key` at ``$0``. Claude never sets it (model and usage
    share one record there), and :meth:`to_json` **omits the key when it is
    ``None``**, so the live ~3,200-entry Claude ``scan_state.json`` keeps its
    exact current byte shape and shipping Codex costs no re-index.
    """

    inode: int
    size: int
    mtime: float
    offset: int
    last_model: str | None = None
    ledger: tuple[LedgerEntry, ...] = ()
    """What this file has contributed to the rollup store, per
    ``(day, model)`` (roadmap item 1).

    The sixth, **optional** key. Empty means "nothing to take back", which is
    the honest reading for two different situations and the reason no separate
    flag distinguishes them:

    * a **legacy** entry, written before this field existed. It keeps its
      offset - re-reading a 36 MB transcript to learn what it once contributed
      would be strictly worse than the double count it might one day avoid -
      and starts a ledger from its next appended bytes. **The ledger cannot
      retract what it never saw**: a legacy entry whose file is then replaced
      re-adds its whole history exactly as before, once, and is correct from
      then on.
    * a file that genuinely contributed no usage.

    :meth:`to_json` omits the key when it is empty, so a Claude entry for a
    transcript with no in-window usage keeps its exact previous byte shape.

    Which of the two an empty ledger means is answered by
    :attr:`ledger_complete`, not by the ledger itself.
    """
    ledger_complete: bool = False
    """True when :attr:`ledger` accounts for **everything** this entry ever put
    into the store (roadmap item 1, 2026-09-10 fix).

    An entry created by a read from byte 0 is complete even when its ledger is
    empty - the file genuinely contributed nothing. A **legacy** entry written
    before the ledger existed is not: it keeps its offset, so the tokens it
    credited before the upgrade are in ``rollups.json`` with nothing on this
    side describing them. Appending to a legacy entry does not make it complete,
    because the new rows still do not cover the old bytes; only a re-read from
    zero does.

    Two consumers depend on the distinction, and both were silently wrong while
    an empty ledger meant either thing:

    * a vanished legacy entry must become a *legacy* tombstone rather than be
      deleted, or the audit reads the pruned file's real contribution as drift;
    * the audit must refuse to repair a vendor whose scanner still holds a
      legacy tombstone in the audited window, because the fresh index cannot
      reconstruct what no ledger describes.

    On disk it is the key ``"lv": 1``, written only when True and omitted
    otherwise, so an entry from an older build reads as legacy exactly as it
    should and shipping this still costs no re-index.
    """
    scope: str | None = None
    """The attribution scope this file's tokens went into (roadmap item 6).

    The eighth, **optional** key: ``attribution.Attribution.session_key`` -
    ``vendor\x1fproject\x1fsession``, each component already capped at 64
    characters by ``attribution.py``. Written only while
    ``cost_by_project_enabled`` is on, omitted from :meth:`to_json` when
    ``None``, so a machine with the feature off keeps its scan state
    byte-identical.

    Why it is persisted at all: a retraction has to go back to the project the
    original contribution went INTO. The collector caches that per path, but
    the cache dies with the process, and the first thing a replaced transcript
    does after a restart is retract its old ledger - resolved, with nothing
    remembered, from the file that is on disk now. This is the same fact as
    :attr:`ledger`, one dimension along, and it is stored in the same place for
    the same reason.
    """
    legacy_day: DayKey | None = None
    """For a **legacy tombstone**: the local day its file was last written.

    Set only by :meth:`tombstone` on a vanished entry whose ledger did not
    describe its whole contribution. It is the honest upper bound on the days
    that contribution can have landed in - records are written on the day they
    are timestamped - so the flag can age out with the window instead of
    disabling the audit's repair for ever. ``None`` on every other entry.
    """

    @classmethod
    def tombstone(
        cls,
        ledger: tuple[LedgerEntry, ...],
        *,
        legacy_day: DayKey | None = None,
        scope: str | None = None,
    ) -> FileScanState:
        """A state entry for a path whose file is **gone**, keeping its ledger.

        Deleting the entry outright and retracting its contribution was the
        obvious reading of "a file vanishing", and it is wrong: Claude Code
        prunes ``~/.claude/projects`` on its own ``cleanupPeriodDays``, so an
        aged-out transcript's money survives *only* in ``rollups.json`` and
        zeroing it there is permanent (the regression
        ``test_lost_codex_scan_state_keeps_claude_history`` was written for
        exactly that loss).

        Keeping the ledger under a tombstone satisfies both halves: the day
        keeps its history, and if the path ever comes back - a restore, a sync
        agent, a re-created session id - the new file cannot match
        ``inode 0 / size 0 / mtime 0``, so it is a reset, the old contribution
        is retracted, and the re-read replaces it instead of doubling it.

        The tombstone is dropped once every day in its ledger has aged out of
        the lookback window, which is what bounds the scan-state file.

        Args:
            ledger: what the vanished file is known to have contributed.
            legacy_day: set when that ledger is **not** the whole story - a
                pre-ledger entry, or one that only started a ledger part way
                through its life. Such a tombstone is kept even with an empty
                ledger (it is the only remaining evidence that the store holds
                something no index can rebuild) and is dropped when that day
                leaves the window.
        """
        return cls(
            inode=0,
            size=0,
            mtime=0.0,
            offset=0,
            ledger=ledger,
            ledger_complete=legacy_day is None,
            legacy_day=legacy_day,
            # Carried, not dropped: if this path ever comes back it is a reset,
            # and the retraction of the ledger above must be attributed to the
            # project the tokens actually went into.
            scope=scope,
        )

    @property
    def is_tombstone(self) -> bool:
        """True for an entry that stands in for a file that no longer exists."""
        return (
            self.inode == 0
            and self.size == 0
            and self.mtime == 0.0
            and self.offset == 0
        )

    @property
    def is_legacy_tombstone(self) -> bool:
        """True for a tombstone whose ledger cannot describe its contribution.

        The audit's refusal gate: a vendor still holding one of these has usage
        in ``rollups.json`` that a fresh index cannot reproduce and no ledger
        can account for, so any "drift" it sees may be that usage and repairing
        would destroy it.
        """
        return self.is_tombstone and self.legacy_day is not None

    def unchanged(self, size: int, mtime: float) -> bool:
        """True when ``(size, mtime)`` match - the 3,162-of-~3,200 fast path.

        This is the single hottest predicate in the program (SPEC 3.2 step 2);
        a file answering True must not be opened.
        """
        return self.size == size and self.mtime == mtime

    def needs_reset(self, size: int, inode: int) -> bool:
        """True when the file was truncated or replaced.

        Either ``size`` fell below our stored ``offset`` or the inode changed,
        meaning the offset is meaningless and the file must be re-read from 0
        (SPEC 3.2 step 4).
        """
        return size < self.offset or inode != self.inode

    def advanced(
        self,
        *,
        inode: int,
        size: int,
        mtime: float,
        offset: int,
        last_model: str | None | _Keep = _KEEP,
        ledger: tuple[LedgerEntry, ...] | _Keep = _KEEP,
        ledger_complete: bool | _Keep = _KEEP,
        scope: str | None | _Keep = _KEEP,
    ) -> FileScanState:
        """Return a new state after reading up to *offset*.

        ``last_model``, ``ledger`` and ``ledger_complete`` default to
        **keeping** the stored value, so the pre-existing Claude call sites -
        which pass only the four original keyword arguments - cannot
        accidentally erase a Codex resume model or a file's contribution
        ledger. Pass any of them explicitly (including ``None`` / ``()`` /
        ``False``) to change it.
        """
        resolved = self.last_model if isinstance(last_model, _Keep) else last_model
        entries = self.ledger if isinstance(ledger, _Keep) else tuple(ledger)
        complete = (
            self.ledger_complete
            if isinstance(ledger_complete, _Keep)
            else bool(ledger_complete)
        )
        where = self.scope if isinstance(scope, _Keep) else scope
        return FileScanState(
            inode=inode,
            size=size,
            mtime=mtime,
            offset=offset,
            last_model=resolved,
            ledger=entries,
            ledger_complete=complete,
            scope=where,
        )

    def ledger_map(self) -> dict[DayKey, dict[ModelKey, list[int]]]:
        """The ledger as the indexer's mutable ``{day: {model: [5]}}`` shape."""
        out: dict[DayKey, dict[ModelKey, list[int]]] = {}
        for entry in self.ledger:
            out.setdefault(entry.day, {})[entry.model] = list(entry.counters)
        return out

    def ledger_rollups(self) -> tuple[DayRollup, ...]:
        """The ledger as :class:`DayRollup` values - what ``retract`` consumes."""
        by_day: dict[DayKey, dict[ModelKey, ModelUsage]] = {}
        for entry in self.ledger:
            by_day.setdefault(entry.day, {})[entry.model] = entry.usage
        return tuple(
            DayRollup(day=day, models=by_day[day]) for day in sorted(by_day)
        )

    def to_json(self) -> dict[str, float | int | str]:
        """On-disk form: the four keys from SPEC 3.2, plus ``last_model``
        **only when it is set**, so a Claude entry is byte-identical to what
        previous builds wrote."""
        out: dict[str, Any] = {
            "inode": self.inode,
            "size": self.size,
            "mtime": self.mtime,
            "offset": self.offset,
        }
        if self.last_model is not None:
            out["last_model"] = self.last_model
        if self.ledger:
            out["ledger"] = ledger_to_json(self.ledger)
        if self.ledger_complete:
            # Two bytes of key per entry, and the only way a later build can
            # tell "this file contributed nothing" from "this file's history
            # predates the ledger". Omitted when False so an entry written by
            # an older build keeps reading as legacy, which is what it is.
            out["lv"] = 1
        if self.legacy_day is not None:
            out["legacy_day"] = self.legacy_day
        if self.scope:
            out["sc"] = self.scope
        return out

    @classmethod
    def from_json(cls, obj: Mapping[str, Any]) -> Self:
        """Inverse of :meth:`to_json`.

        Raises on anything malformed. Callers (``state.py``) must catch and
        treat a bad entry as **absent**, which is correct-by-construction:
        the file simply gets re-read from offset 0.

        Raises:
            TypeError: if *obj* is not a mapping.
            ValueError: if a required key is missing or not numeric.
        """
        if not isinstance(obj, Mapping):
            raise TypeError(
                f"FileScanState.from_json expects a mapping, got {type(obj)!r}"
            )
        for key in ("inode", "size", "mtime", "offset"):
            if key not in obj:
                raise ValueError(f"FileScanState.from_json: missing key {key!r}")
        mtime = obj["mtime"]
        if isinstance(mtime, bool) or not isinstance(mtime, (int, float)):
            raise ValueError(f"FileScanState.from_json: bad mtime {mtime!r}")
        # Absent (every Claude entry, and every entry written before Codex
        # support) means "no remembered model", which is the correct starting
        # state for a file whose first turn_context has not been read yet.
        raw_model = obj.get("last_model")
        if raw_model is not None and not isinstance(raw_model, str):
            raise ValueError(f"FileScanState.from_json: bad last_model {raw_model!r}")
        # Lenient like the ledger itself: an unreadable flag reads as "legacy",
        # which is the conservative side - it can cost the audit a repair, never
        # a day's real usage.
        raw_scope = obj.get("sc")
        raw_day = obj.get("legacy_day")
        legacy_day: DayKey | None = None
        if isinstance(raw_day, str) and raw_day:
            try:
                parse_day_key(raw_day)
            except ValueError:
                legacy_day = None
            else:
                legacy_day = raw_day  # type: ignore[assignment]
        return cls(
            inode=_as_int(obj["inode"], "inode"),
            size=_as_int(obj["size"], "size"),
            mtime=float(mtime),
            offset=_as_int(obj["offset"], "offset"),
            last_model=raw_model,
            # Lenient on purpose - see `ledger_from_json`. An unreadable ledger
            # must never cost the entry its offset.
            ledger=ledger_from_json(obj.get("ledger")),
            ledger_complete=bool(obj.get("lv")),
            legacy_day=legacy_day,
            # Lenient like every other optional key: a scope that is not a
            # string is simply not remembered, which costs one re-resolution.
            scope=raw_scope if isinstance(raw_scope, str) and raw_scope else None,
        )


def legacy_day_for_vanished(
    state: FileScanState, *, window_start: DayKey
) -> DayKey | None:
    """The ``legacy_day`` a tombstone for *state* must carry, or ``None``.

    One rule, in one place, because both scanners apply it and a divergence
    between them would be invisible: an entry whose ledger does not describe its
    whole contribution (:attr:`FileScanState.ledger_complete` False) leaves
    behind usage in ``rollups.json`` that no fresh index can reproduce, so its
    disappearance must be *tombstoned as legacy* rather than deleted - deleting
    it is what let the first self-audit read that usage as drift and repair it
    away.

    The day is the file's last-written local day (already stored on a legacy
    tombstone, taken from ``mtime`` the first time), which is the honest upper
    bound on the days its records can belong to. Once that day leaves the
    window the flag is dropped: the un-ledgered contribution can no longer be
    inside anything the audit compares, and a tombstone nothing needs is a
    tombstone that must not grow the state file for ever.
    """
    if state.is_tombstone:
        day = state.legacy_day
    elif state.ledger_complete:
        day = None
    else:
        day = local_day_key(state.mtime)
    if day is not None and day < window_start:
        return None
    return day


@dataclass(frozen=True, slots=True)
class IndexProgress:
    """First-run / current-scan progress, for the honesty rule in SPEC 4.3.

    While ``complete`` is False the cost rows must render :meth:`label`
    (``indexing... n/N``) instead of a partial dollar figure that would read
    as a real total.
    """

    files_done: int = 0
    files_total: int = 0
    complete: bool = False
    scanning: bool = False
    last_scan_finished_at: float | None = None
    last_scan_duration_ms: float | None = None
    vendor: Vendor | None = None
    """Which source this progress describes; ``None`` means an aggregate over
    several sources (see :meth:`combined`). Defaults to ``None`` so every
    existing construction keeps its meaning."""

    def label(self) -> str:
        """``"indexing... 1,204/~3,200"`` while indexing, else ``""``."""
        if self.complete:
            return ""
        return f"indexing… {self.files_done:,}/{self.files_total:,}"

    def vendor_label(self) -> str:
        """:meth:`label` prefixed with the vendor when this is a single
        source, e.g. ``"Codex indexing… 90/~3,000"``.

        Returns ``""`` when complete, so a caller can render it unconditionally.
        """
        text = self.label()
        if not text or self.vendor is None:
            return text
        return f"{vendor_label(self.vendor)} {text}"

    @classmethod
    def combined(cls, parts: Iterable[IndexProgress]) -> IndexProgress:
        """Aggregate progress across N sources - the value app.py shows.

        ``complete`` is **all** of them (one still-indexing source keeps the
        cost figures behind SPEC 4.3's ``indexing…`` label, because a partial
        Codex index makes the *combined* total wrong just as surely as a
        partial Claude one). ``scanning`` is any of them. The file counts sum.
        ``vendor`` is ``None`` - the result describes no single source.

        An empty iterable yields a complete, idle progress, which is the right
        answer for a machine with no transcript corpora at all.
        """
        items = tuple(parts)
        if not items:
            return cls(complete=True)
        finished = [p.last_scan_finished_at for p in items if p.last_scan_finished_at]
        durations = [p.last_scan_duration_ms for p in items if p.last_scan_duration_ms]
        return cls(
            files_done=sum(p.files_done for p in items),
            files_total=sum(p.files_total for p in items),
            complete=all(p.complete for p in items),
            scanning=any(p.scanning for p in items),
            last_scan_finished_at=max(finished) if finished else None,
            last_scan_duration_ms=sum(durations) if durations else None,
            vendor=None,
        )

    @property
    def fraction(self) -> float:
        """Progress in 0.0-1.0; 1.0 when complete or when nothing to do."""
        if self.complete or self.files_total <= 0:
            return 1.0
        return min(1.0, self.files_done / self.files_total)


@dataclass(frozen=True, slots=True)
class ScanResult:
    """What one incremental scan pass produced (SPEC 3.2).

    ``deltas`` holds **only newly counted usage**, one :class:`DayRollup` per
    affected day, to be handed to :meth:`RollupStore.merge`. It is a tuple
    rather than a mapping so the whole result stays hashable and ordered.

    The counters are not decoration: they are the evidence for the SPEC 2.1
    budget (``duration_ms``, ``files_read``, ``bytes_read``) and for the
    correctness traps (``records_duplicate``, ``records_malformed``).

    A scan must never raise because of one unreadable file; per-file failures
    are recorded in ``errors`` and the pass continues.
    """

    deltas: tuple[DayRollup, ...] = ()
    progress: IndexProgress = IndexProgress()
    files_seen: int = 0
    files_skipped_unchanged: int = 0
    files_skipped_out_of_window: int = 0
    files_read: int = 0
    bytes_read: int = 0
    lines_seen: int = 0
    lines_parsed: int = 0
    records_counted: int = 0
    records_duplicate: int = 0
    records_malformed: int = 0
    unknown_models: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()
    duration_ms: float = 0.0
    retractions: tuple[DayRollup, ...] = ()
    """Contributions the store must SUBTRACT before ``deltas`` are added
    (roadmap item 1).

    Non-empty only when a file this pass re-read from byte 0 (inode change,
    truncation, ``offset > size``) or a file that vanished had a recorded
    :attr:`FileScanState.ledger`. The owner must apply these **before**
    :meth:`RollupStore.merge` and in the same tick, or the day briefly reads
    low; applying them in the other order is worse still, since the re-added
    contribution would be taken straight back out.

    A pass that resumes a file mid-read retracts **nothing**: the earlier
    chunk's contribution is still valid and the ledger accumulates on top of
    it. Retracting per chunk would take out tokens that were never re-added.
    """
    vendor: Vendor = VENDOR_CLAUDE
    """Which source produced this pass. Defaults to :data:`VENDOR_CLAUDE` so
    the pre-existing indexer needs no change.

    ``unknown_models`` stays **raw** (``"codex-auto-review"``, not
    ``"codex:codex-auto-review"``) - a per-source result already carries its
    vendor here, and the strings are shown to the user verbatim."""

    @property
    def changed(self) -> bool:
        """True when anything new was counted - gates a UI refresh."""
        return bool(self.deltas)

    @property
    def corrected(self) -> bool:
        """True when this pass took something back out of the store."""
        return bool(self.retractions)


# ---------------------------------------------------------------------------
# 4. Cost shapes
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ModelPrice:
    """One dated row of the price table (SPEC 3.4, SPEC-CODEX 3).

    Base input/output rates are per million tokens. The three cache rates come
    from **one of two shapes**, chosen by the vendor - the whole reason this
    type carries a vendor at all:

    *Derived* (Anthropic, :data:`VENDOR_CLAUDE`)
        Anthropic publishes no cache rates; they are documented multiples of
        the input rate: write-5m ``1.25x``, write-1h ``2.0x``, read ``0.1x``
        (:data:`CACHE_WRITE_5M_MULTIPLIER` and friends). Leave the two
        override fields ``None`` and the multipliers apply.

    *Published* (OpenAI, :data:`VENDOR_CODEX`)
        OpenAI publishes a real cached-input price per model - ``$0.50`` for
        ``gpt-5.6-sol`` against a ``$5.00`` input rate. That is ``0.1x`` for
        *this* model by coincidence and **must not be treated as a rule**: set
        :attr:`cached_input_usd_per_mtok` to the published number.
        ``cache_write_input_tokens`` is billed at the page's published "Cache
        writes" column (since the 2026-09-25 read), which ``pricing.py`` passes
        in as :attr:`cache_write_usd_per_mtok` - ``gpt-6-astra`` ``$12.50``
        against a ``$10.00`` input rate. Only a row whose page cell is ``-`` or
        absent (``gpt-5.5``, ``gpt-5.4``, ``gpt-5.4-mini``, Sol's pre-cut row)
        bills cache writes at the input rate, the older SPEC-CODEX 3 rule; that
        is also what this type fills in when a Codex row is built with ``None``.

    Applying Claude's multipliers to an OpenAI model is not a rounding error,
    it is a fabricated price. A Codex row constructed without a published
    cached rate therefore **raises** rather than silently deriving one.

    ``effective_from`` / ``effective_until`` are **inclusive** bounds; ``None``
    means unbounded on that side. Sonnet 5's introductory row ends
    ``2026-08-31`` and its standard row begins ``2026-09-01``, so a record
    dated 2026-08-31 prices at the intro rate and 2026-09-01 at the standard
    rate. Resolution is by the **date of the usage record**, never by today.

    ``model`` is the **bare** canonical key (``"claude-fable-5"``,
    ``"gpt-5.6-sol"``), not a :data:`VendorModelKey`: the vendor lives in its
    own field. :attr:`vendor_key` composes the two when a storage key is
    needed.
    """

    model: ModelKey
    input_usd_per_mtok: float
    output_usd_per_mtok: float
    effective_from: dt.date | None = None
    effective_until: dt.date | None = None
    vendor: Vendor = VENDOR_CLAUDE
    cached_input_usd_per_mtok: float | None = None
    """Published cache-**read** rate per Mtok. ``None`` = derive from input by
    :data:`CACHE_READ_MULTIPLIER` (Anthropic). Required for a Codex row."""
    cache_write_usd_per_mtok: float | None = None
    """Published cache-**write** rate per Mtok, applying to both write slots.
    ``None`` = derive by the 1.25x / 2.0x multipliers (Anthropic). For a Codex
    row ``pricing.py`` passes the published "Cache writes" figure; ``None``
    there (no published figure) falls back to the input rate (SPEC-CODEX 3)."""

    def __post_init__(self) -> None:
        """Reject a Codex row that would fall back to Claude's multipliers.

        Also fills a Codex cache-write rate left ``None`` with the input rate
        (the SPEC-CODEX 3 rule for a model with no published "Cache writes"
        figure), so a call site cannot leave it unpriced.
        """
        if self.vendor != VENDOR_CODEX:
            return
        if self.cached_input_usd_per_mtok is None:
            raise ValueError(
                f"{self.model!r}: a {VENDOR_CODEX} price row must carry its published "
                "cached_input_usd_per_mtok; deriving it from the input rate with "
                "Claude's multiplier would invent a price"
            )
        if self.cache_write_usd_per_mtok is None:
            object.__setattr__(
                self, "cache_write_usd_per_mtok", self.input_usd_per_mtok
            )

    @property
    def vendor_key(self) -> VendorModelKey:
        """This row's canonical key as stored in a rollup."""
        return make_vendor_key(self.vendor, self.model)

    @property
    def has_published_cache_rates(self) -> bool:
        """True when the cache rates are published rather than derived."""
        return self.cached_input_usd_per_mtok is not None

    def covers(self, day: dt.date) -> bool:
        """True when this row is in effect on *day* (bounds inclusive)."""
        if self.effective_from is not None and day < self.effective_from:
            return False
        if self.effective_until is not None and day > self.effective_until:
            return False
        return True

    @property
    def cache_write_5m_usd_per_mtok(self) -> float:
        """5-minute cache-write rate: published override, else ``1.25x`` input."""
        if self.cache_write_usd_per_mtok is not None:
            return self.cache_write_usd_per_mtok
        return self.input_usd_per_mtok * CACHE_WRITE_5M_MULTIPLIER

    @property
    def cache_write_1h_usd_per_mtok(self) -> float:
        """1-hour cache-write rate: published override, else ``2.0x`` input.

        OpenAI has no 1-hour tier, and
        :meth:`ModelUsage.from_codex_last_token_usage` always leaves that
        counter at 0, so for a Codex row this rate is never actually applied.
        """
        if self.cache_write_usd_per_mtok is not None:
            return self.cache_write_usd_per_mtok
        return self.input_usd_per_mtok * CACHE_WRITE_1H_MULTIPLIER

    @property
    def cache_read_usd_per_mtok(self) -> float:
        """Cache-read rate: published cached-input price, else ``0.1x`` input."""
        if self.cached_input_usd_per_mtok is not None:
            return self.cached_input_usd_per_mtok
        return self.input_usd_per_mtok * CACHE_READ_MULTIPLIER

    def cost_usd(self, usage: ModelUsage) -> Usd:
        """Notional USD for *usage* at this row's rates.

        The one and only place the cost formula lives, so the hand-computed
        fixture in SPEC 6.7 has a single implementation to check.

        It is also, unchanged, the Codex formula from SPEC-CODEX 3 - because
        :meth:`ModelUsage.from_codex_last_token_usage` has already moved
        uncached input into ``input``, cached input into ``cache_read`` and
        cache writes into ``cache_write_5m``::

            (input_tokens - cached_input_tokens) * input_rate
            + cached_input_tokens               * cached_rate
            + cache_write_input_tokens          * input_rate
            + output_tokens                     * output_rate
        """
        return (
            usage.input * self.input_usd_per_mtok
            + usage.output * self.output_usd_per_mtok
            + usage.cache_write_5m * self.cache_write_5m_usd_per_mtok
            + usage.cache_write_1h * self.cache_write_1h_usd_per_mtok
            + usage.cache_read * self.cache_read_usd_per_mtok
        ) / 1_000_000.0


@dataclass(frozen=True, slots=True)
class ModelCostRow:
    """One ``by model`` line in the menu (SPEC 4.2, SPEC-CODEX 5.2).

    ``model`` is the **bare** canonical key (``"claude-fable-5"``,
    ``"gpt-5.6-sol"``, or :data:`UNKNOWN_MODEL`) and ``vendor`` is its own
    field, so the UI can label and group rows without ever parsing a string.
    ``vendor`` is appended with a :data:`VENDOR_CLAUDE` default rather than put
    first, so every existing construction of this row keeps working unchanged.

    ``raw_models`` lists every raw transcript string that collapsed into this
    row, and holds **bare** names (``"gpt-5.6-sol"``, not
    ``"codex:gpt-5.6-sol"``) - it is user-visible text, and it is what the menu
    shows for an unknown model so the user sees the actual unrecognised name.
    A producer reading vendor-qualified rollup keys must pass each through
    :func:`raw_model_of_key` first.

    Two vendors may legitimately produce two rows with the same ``model``;
    ``(vendor, model)`` is the identity, which :attr:`vendor_key` composes.
    """

    model: ModelKey
    display_name: str
    usage: ModelUsage
    usd: Usd
    is_unknown: bool = False
    raw_models: tuple[str, ...] = ()
    vendor: Vendor = VENDOR_CLAUDE

    @property
    def total_tokens(self) -> int:
        """Total tokens for this model."""
        return self.usage.total_tokens

    @property
    def vendor_key(self) -> VendorModelKey:
        """``(vendor, model)`` as the single rollup key it came from."""
        return make_vendor_key(self.vendor, self.model)

    @property
    def vendor_label(self) -> str:
        """Display label for this row's vendor, e.g. ``"Codex"``."""
        return vendor_label(self.vendor)


@dataclass(frozen=True, slots=True)
class WindowCost:
    """A ``Today`` / ``Last 7d`` / ``Last 30d`` aggregate row (SPEC 4.2).

    ``days_counted`` is the number of days in the window that actually had
    data. It is **informational only** and must not be used as an average
    divisor: SPEC 4.2's ``$86.10 / $12.30 per day`` divides by the fixed
    window length (7), so a quiet weekend still lowers the average.
    """

    label: str
    usd: Usd
    total_tokens: int
    window_days: int
    days_counted: int
    unpriced_tokens: int = 0
    """Tokens in this window whose model has no published rate (unknown
    models plus the model-absent sentinel), deliberately priced $0. When
    non-zero, :attr:`usd` is a floor, not a total - renderers must say so
    (the 2026-08-25 incident: 18.9M unpriced tokens invisible behind a
    clean-looking "Today" figure)."""

    vendor_unpriced: tuple[tuple[Vendor, int], ...] = ()
    """Per-vendor split of :attr:`unpriced_tokens`, in :data:`VENDORS` order.

    Only vendors with a **non-zero** count appear, so an empty tuple means
    "nothing unpriced anywhere in this window" and a missing vendor means zero
    (roadmap item 3: 916M ``codex-auto-review`` tokens a week at $0 are Codex's,
    and saying so is the whole point of the line).
    """

    vendor_usd: tuple[tuple[Vendor, Usd], ...] = ()
    """Optional per-vendor split of :attr:`usd`, in :data:`VENDORS` order.

    ``usd`` always remains the **total across every vendor** (SPEC-CODEX 5.2:
    "cost totals span both vendors"); this is the breakdown behind it, so a
    consumer can show ``$12.40 (Claude $9.10 · Codex $3.30)`` without
    recomputing. Empty means "not split", never "zero" - a renderer must fall
    back to the single total rather than printing $0 for a vendor.
    """

    @property
    def usd_per_day(self) -> Usd:
        """USD divided by the fixed window length (not by ``days_counted``)."""
        if self.window_days <= 0:
            return 0.0
        return self.usd / self.window_days

    def usd_for_vendor(self, vendor: Vendor) -> Usd | None:
        """This window's USD for one vendor, or ``None`` when not split."""
        for name, amount in self.vendor_usd:
            if name == vendor:
                return amount
        return None

    def unpriced_for_vendor(self, vendor: Vendor) -> int:
        """This window's unpriced tokens for one vendor - ``0`` when none.

        Unlike :meth:`usd_for_vendor` this returns a number rather than
        ``None``: an absent entry here genuinely means "this vendor had no
        unpriced tokens in this window", because the producer only records
        vendors whose count is non-zero.
        """
        for name, count in self.vendor_unpriced:
            if name == vendor:
                return count
        return 0


@dataclass(frozen=True, slots=True)
class VendorCostRow:
    """One vendor's subtotal for **today**, with its per-model rows.

    This is the grouping unit for SPEC-CODEX 5.1/5.2: the menu renders a
    Claude block and a Codex block, each with its own subtotal and its own
    model rows, under one cross-vendor ``Today`` figure.

    A vendor with no usage today must simply be **absent** from
    :attr:`CostBreakdown.by_vendor`, never present with zeros - that is what
    gives a Claude-only user no Codex section and a Codex-only user no Claude
    section (SPEC-CODEX 5.5) with no special-casing in the renderer.
    """

    vendor: Vendor
    usd: Usd
    usage: ModelUsage
    rows: tuple[ModelCostRow, ...] = ()

    @property
    def label(self) -> str:
        """Section heading, e.g. ``"Codex"``."""
        return vendor_label(self.vendor)

    @property
    def total_tokens(self) -> int:
        """Total tokens this vendor accounts for today."""
        return self.usage.total_tokens

    @property
    def unknown_models(self) -> tuple[str, ...]:
        """Raw names of this vendor's unpriced models, sorted and unique."""
        names: set[str] = set()
        for row in self.rows:
            if row.is_unknown:
                names.update(row.raw_models)
        return tuple(sorted(names))


@dataclass(frozen=True, slots=True)
class CostBreakdown:
    """Everything the Cost section of the menu renders (SPEC 4.2).

    ``by_model`` describes **today** - in SPEC 4.2 the per-model rows sum
    exactly to the ``Today`` figure ($8.90 + $2.60 + $0.90 + $0.00 = $12.40) -
    and is ordered by descending ``usd``, with the unknown bucket last. It is
    the **flat, cross-vendor** list; every row carries its own
    :attr:`ModelCostRow.vendor`.

    ``by_vendor`` is the same rows grouped, one :class:`VendorCostRow` per
    vendor that actually used tokens today, in :data:`VENDORS` order. The two
    views must agree: the flat rows and the grouped rows hold the same usage,
    and both sum to ``today.usd`` (SPEC-CODEX 5.2). Only vendors present
    contribute a group, so an absent vendor renders no section at all
    (SPEC-CODEX 5.5).

    ``unknown_models`` stays flat and **raw** - the names the user must see,
    across both vendors. Use :attr:`VendorCostRow.unknown_models` when they
    need attributing to a section.

    Every consumer must pair these figures with :data:`NOTIONAL_LABEL`, and
    must render :meth:`IndexProgress.label` instead of the dollar figures
    while :attr:`is_partial` is True - which, with several sources, means
    while **any** source is still indexing (:meth:`IndexProgress.combined`).
    """

    today: WindowCost
    last_7d: WindowCost
    last_30d: WindowCost
    by_model: tuple[ModelCostRow, ...] = ()
    unknown_models: tuple[str, ...] = ()
    progress: IndexProgress = IndexProgress()
    generated_at: float = 0.0
    by_vendor: tuple[VendorCostRow, ...] = ()
    unknown_models_by_vendor: tuple[tuple[Vendor, tuple[str, ...]], ...] = ()
    """:attr:`unknown_models`, attributed - over the SAME (30-day) window.

    ``unknown_models`` is flat because the names are what the user must see;
    this is the same set split by vendor so the menu can name them under the
    section whose tokens they are. Raw names, no vendor prefix - the tuple
    already states the vendor. Vendors with no unpriced model are absent.
    """

    def unknown_models_for_vendor(self, vendor: Vendor) -> tuple[str, ...]:
        """Raw unpriced model names for one vendor over the 30-day window."""
        for name, models in self.unknown_models_by_vendor:
            if name == vendor:
                return models
        return ()

    @property
    def last_7d_avg_per_day(self) -> Usd:
        """``Last 7d`` divided by 7 - the ``($12.30/day avg)`` figure."""
        return self.last_7d.usd_per_day

    @property
    def is_partial(self) -> bool:
        """True while the first index is still filling in (SPEC 4.3)."""
        return not self.progress.complete

    @property
    def vendors(self) -> tuple[Vendor, ...]:
        """Vendors with usage today, in :data:`VENDORS` order.

        Derived from ``by_vendor`` when it is populated, else from the flat
        rows, so it is correct for a producer that has only filled in one view.
        """
        if self.by_vendor:
            present = {row.vendor for row in self.by_vendor}
        else:
            present = {row.vendor for row in self.by_model}
        return tuple(v for v in VENDORS if v in present)

    def has_vendor(self, vendor: Vendor) -> bool:
        """True when *vendor* has any usage today - gates its menu section."""
        return vendor in self.vendors

    def rows_for_vendor(self, vendor: Vendor) -> tuple[ModelCostRow, ...]:
        """Today's per-model rows for one vendor, in the same menu order."""
        for group in self.by_vendor:
            if group.vendor == vendor:
                return group.rows
        return tuple(row for row in self.by_model if row.vendor == vendor)

    def vendor_row(self, vendor: Vendor) -> VendorCostRow | None:
        """The :class:`VendorCostRow` for *vendor*, or ``None`` if absent."""
        for group in self.by_vendor:
            if group.vendor == vendor:
                return group
        return None


# ---------------------------------------------------------------------------
# 5. AccountRow
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AccountRow:
    """One account line in the menu (SPEC 4.2), sourced from ``claude_swap``.

    All percentages are 0-100 floats; ``None`` means the API did not report
    that window. In particular ``seven_day_opus`` is ``null`` on these
    accounts, so there is **no** Opus percentage anywhere - Opus consumption
    is reported as tokens and cost only (SPEC 1).

    ``scoped_windows`` is a **list** of ``(name, pct)`` pairs. These accounts
    currently report exactly one (``("Fable", 3.0)``), but nothing may
    hardcode that: the title renderer abbreviates the **first** entry by its
    initial (``F3%``) and the menu renders them all.

    Reset strings are passed through **verbatim** from the API and are never
    recomputed by us (SPEC 4.3).

    **Pseudo-accounts (SPEC-CODEX 4).** Codex has no ``claude_swap``
    equivalent: no switching, no autoswitch, no aliases. Its quota is still a
    row in this menu, built from the newest ``rate_limits.primary`` seen in the
    transcripts, so it is modelled as an :class:`AccountRow` with
    ``vendor=VENDOR_CODEX`` and ``switchable=False`` rather than as a second,
    parallel row type - the renderer then has one shape to lay out.

    ``switchable`` is the *only* thing that makes a row clickable. A renderer
    must gate the switch action on it, not on the vendor: "Codex" is a fact
    about where the numbers came from, "read-only" is a fact about what the
    user may do, and a future vendor could be either. Likewise
    ``AccountSource.switch_to`` must refuse a non-switchable row.

    Conventions for a Codex pseudo-account:

    * ``slot`` ``0`` - real claude-swap slots start at 1, so a pseudo-account
      sorts before or after them deterministically without colliding;
    * ``alias`` the vendor label, ``email`` ``""`` (there is no account);
    * ``is_active`` ``False`` for the transcript-derived row - "active" means
      "the account claude-swap would route to", which is meaningless there.
      A LIVE per-account Codex row (SPEC-CODEX 6, negative slot) may carry
      ``is_active=True`` meaning "the login the Codex CLI is using right now"
      (``~/.codex/auth.json`` ``tokens.account_id``); it still has
      ``switchable=False``, which remains the only thing that makes a row a
      switch target - every switch path reads ``snapshot.accounts``, never
      ``snapshot.quota_rows``;
    * the weekly ``primary`` window (``window_minutes`` =
      :data:`CODEX_WINDOW_MINUTES_WEEKLY`) maps onto ``seven_day_pct`` /
      ``seven_day_resets_at``; there is no 5-hour window, so ``five_hour_pct``
      stays ``None`` and renders as an em dash, never ``0%``;
    * ``resets_at`` arrives as an **epoch number**, not the API's formatted
      string, so it must be formatted once on the way in and then treated as
      verbatim like every other reset string;
    * ``pace_ahead`` stays empty - pace comes from ``claude_swap.pace``, and we
      do not derive burn rates ourselves (SPEC 3.1).
    """

    slot: int
    alias: str
    email: str
    is_active: bool
    five_hour_pct: Pct | None = None
    seven_day_pct: Pct | None = None
    scoped_windows: tuple[tuple[str, Pct], ...] = ()
    five_hour_resets_at: str | None = None
    seven_day_resets_at: str | None = None
    scoped_resets_at: tuple[tuple[str, str], ...] = ()
    usage_age_seconds: float | None = None
    pace_ahead: tuple[tuple[str, bool], ...] = ()
    """``(window_key, is_ahead_of_pace)`` for the WEEKLY windows only.

    Key is ``"seven_day"`` or a scoped window's reported name (e.g. ``"Fable"``).
    Pace is meaningless for the 5-hour rolling window, so it is never present
    for it. Computed by ``claude_swap.pace.compute_pace`` — we do not derive
    burn rates ourselves. A window absent from this tuple simply has no pace
    verdict (too soon after a reset, or not computable), and renders no note.
    """
    vendor: Vendor = VENDOR_CLAUDE
    """Which vendor this row's quota belongs to."""
    switchable: bool = True
    """False = a **read-only pseudo-account**: render it, never offer to switch
    to it. Defaults to True so every existing claude-swap row is unchanged."""
    disabled: bool = False
    """claude-swap ``cswap disable``: held out of auto-rotation, still a valid
    explicit switch target. Distinct from ``switchable`` on purpose - a disabled
    slot is clickable, but it is not a "room" the engine could move to, so
    fleet-headroom counts must leave it out."""
    plan_type: str | None = None
    """Vendor-reported plan, e.g. Codex's ``"pro"`` (SPEC-CODEX 1). Passed
    through verbatim; ``None`` when the source does not report one.

    Claude rows: the slot's stored login (claude-swap's config backup,
    ``oauthAccount.organizationType``), with the Max multiplier from
    ``organizationRateLimitTier`` appended - ``claude_max`` +
    ``default_claude_max_20x`` -> ``claude_max_20x``, ``claude_team`` as is."""
    org_name: str = ""
    """claude-swap's organisation name for a Claude slot (``AccountSnapshot.
    org_name``): a Team org's own name (``"Acme"``), or the
    ``"<email>'s Organization"`` a personal plan gets. One email can hold
    several slots, one per organisation; this is what tells them apart. Empty on
    Codex rows and when upstream stored none."""
    stale_after_seconds: float = STALE_USAGE_SECONDS
    """Age past which :attr:`usage_is_stale` turns on for THIS row.

    Defaults to the account threshold, so every claude-swap row is unchanged.
    A source whose ``usage_age_seconds`` ages naturally between uses — the
    Codex quota is dated by the corpus's own mtime, not by a fetch loop — may
    set a wider threshold so a routine idle gap does not read as a fault while
    genuine staleness (hours to days) is still shown (SPEC 4.3)."""
    expired_windows: tuple[str, ...] = ()
    """Window keys (``"five_hour"``/``"seven_day"``/a scoped window's name)
    whose reported reset instant had already PASSED when the row was built.

    An expired window's percentage describes a window that has ENDED: the
    renderer must present it as stale — dimmed, never the live ``(!)``
    treatment — and mark its reset as overdue instead of presenting a bygone
    date as an upcoming reset. Codex rows derive it from the epoch they carry;
    claude-swap rows from the stored ISO ``resets_at`` (a weekly window that
    upstream rolled forward counts only while the slot's fetches are failing)."""
    attention_note: str = ""
    """A standing verdict about THIS row that REPLACES its figures in the
    header (SPEC-CODEX 6): ``relogin``, ``no access``, ``rate limited``,
    ``endpoint error``, ``offline``, ``awaiting first reading``, or a
    ``relogin in 1d 4h`` countdown. Empty for every claude-swap row and for
    the transcript-derived Codex row, so they render byte-for-byte as before.
    Prose only - classification and colour come from :attr:`attention_kind`,
    never from the wording (a reworded note once silently lost its colour)."""
    attention_kind: str = ""
    """Stable machine key for :attr:`attention_note`: ``""`` (none),
    ``"info"`` (dim, e.g. a countdown or ``awaiting first reading``),
    ``"warn"`` (a dead credential, no access, offline past the grace) or
    ``"crit"`` (plan capped). Renderers colour on this and only this."""
    info_notes: tuple[str, ...] = ()
    """Extra dim lines under this row's header, each a FACT the source read
    (roadmap 10/11/12): ``credits 12``, ``Astra back Sep 15``, ``at this pace:
    wall in 6h``.

    Distinct from :attr:`attention_note`, which is the single standing verdict
    that REPLACES the figures. These sit *beside* the bars, never instead of
    them, and a source that withholds its bars (a stale reading, a warn
    sentinel) must withhold these too - they were read at the same instant.
    Empty for every claude-swap row and for the transcript-derived Codex row,
    so those render byte-for-byte as before."""
    soonest_reset_at: float | None = None
    """Epoch of the soonest reset instant this row reports, or ``None``.

    The one NUMERIC reset on the row: :attr:`five_hour_resets_at` and its
    siblings are display strings a source already formatted (a clock, never a
    full date), so nothing downstream can order two rows by reset or count
    down to one. Only a source that holds the reset as an epoch (Codex, which
    anchors ``reset_after_seconds`` once at the read instant) sets this;
    claude-swap rows leave it ``None``, and every renderer must read ``None``
    as "not reported" rather than as "now"."""
    credential_expires_at: float | None = None
    """Epoch at which the credential that produced this row stops working, or
    ``None`` when unknown or not applicable (every claude-swap row, the
    transcript-derived Codex row). Set by ``codex_accounts`` from the ``exp``
    claim of the token the last poll actually used - a claim, not a secret.
    Lets a renderer or notifier count down to a relogin without re-reading a
    credential file; read ``None`` as "not reported", never as "now"."""
    reset_credits_available: int | None = None
    """Codex ``rate_limit_reset_credits.available_count``: reset credits this
    account HOLDS. ``None`` = not reported (or withheld with a dead
    credential's figures), which is NOT 0. Claude rows leave it ``None``."""
    reset_credits_usable: int | None = None
    """Codex ``rate_limit_reset_credits.applicable_available_count``: our
    reading is "credits that could be applied right now" (inference from the
    2026-09-25 bodies). ``None`` = unknown, never 0. Read via ``getattr`` by
    notifiers so rows built before this field existed still work."""
    spend_used: float | None = None
    """Claude extra-usage spend so far this cycle, in :attr:`spend_currency`
    units (claude-swap's ``lastGood['spend']['used']``, already divided from
    cents upstream). The five ``spend_*`` fields are all set or all ``None``
    (``spend_resets_at`` may be ``None`` alone when upstream stored no reset):
    a partial entry is never rendered as ``$0``. ``None`` on Codex rows."""
    spend_limit: float | None = None
    """The extra-usage monthly cap, same units as :attr:`spend_used`."""
    spend_pct: float | None = None
    """Upstream's ``utilization`` of that cap, 0-100, verbatim."""
    spend_currency: str | None = None
    """ISO currency code exactly as upstream stored it (e.g. ``"USD"``)."""
    spend_resets_at: str | None = None
    """When the spend cap resets: the same display clock the other
    ``*_resets_at`` fields carry (raw ISO when upstream's formatter is gone)."""
    login_expires_at: float | None = None
    """POSIX epoch at which a Claude OAuth login expires (claude-swap v1.1+
    ``AccountSnapshot.login_expires_at``), or ``None`` when unknown."""
    plan_expired: bool = False
    """True when upstream ``subscription_plan`` reports a lapsed/expired paid
    subscription (claude-swap v0.30+); excluded from ready capacity counts."""
    priority: int = 0
    """Account priority tier (claude-swap v0.29+ ``cswap priority``, 0..1000)."""
    per_account_threshold: float | None = None
    """Optional per-account auto-switch threshold override (0-100), or ``None``."""

    @property
    def is_pseudo(self) -> bool:
        """True when this row is informational only (nothing to switch to)."""
        return not self.switchable

    @property
    def vendor_label(self) -> str:
        """Display label for this row's vendor, e.g. ``"Codex"``."""
        return vendor_label(self.vendor)

    @property
    def primary_scoped_window(self) -> tuple[str, Pct] | None:
        """First scoped window, or ``None``. What the title renders."""
        return self.scoped_windows[0] if self.scoped_windows else None

    def scoped_pct(self, name: str) -> Pct | None:
        """Percentage for a named scoped window, or ``None`` if not reported."""
        for window_name, pct in self.scoped_windows:
            if window_name == name:
                return pct
        return None

    def scoped_abbrev(self, name: str) -> str:
        """Title abbreviation for a scoped window: its first character.

        ``"Fable"`` -> ``"F"``. Derived, never hardcoded, so a second scoped
        window appearing tomorrow needs no code change.
        """
        return name[:1].upper()

    @property
    def max_pct(self) -> Pct | None:
        """Highest reported percentage across all live (non-expired) windows, or ``None``."""
        expired = {str(k).strip().lower() for k in (self.expired_windows or ()) if k}
        values: list[Pct] = []
        if self.five_hour_pct is not None and "five_hour" not in expired and "5h" not in expired:
            values.append(self.five_hour_pct)
        if self.seven_day_pct is not None and "seven_day" not in expired and "7d" not in expired:
            values.append(self.seven_day_pct)
        for name, pct in self.scoped_windows:
            if pct is not None and str(name).strip().lower() not in expired:
                values.append(pct)
        return max(values) if values else None

    @property
    def needs_attention(self) -> bool:
        """True when any window is at or above :data:`ATTENTION_PCT`."""
        highest = self.max_pct
        return highest is not None and highest >= ATTENTION_PCT

    @property
    def usage_is_stale(self) -> bool:
        """True when the usage read is old enough that its age must be shown.

        The threshold is per row (:attr:`stale_after_seconds`); it defaults to
        :data:`STALE_USAGE_SECONDS` so claude-swap rows behave exactly as
        before.
        """
        return (
            self.usage_age_seconds is not None
            and self.usage_age_seconds > self.stale_after_seconds
        )


# ---------------------------------------------------------------------------
# 6. The four seams
# ---------------------------------------------------------------------------


@runtime_checkable
class PricingTable(Protocol):
    """``pricing.py`` - dated model prices and the cost formula (SPEC 3.4).

    Implementations must be **pure and thread-safe**: called from the
    background scan thread and from tests, never mutated after construction.
    They must resolve a price by the *record's* date, never by today.

    **Vendor rules** (SPEC-CODEX 3), which keep the signatures below unchanged:

    * Every ``raw_model`` argument accepts **either** spelling - a bare
      ``"gpt-5.6-sol"`` or a rollup key ``"codex:gpt-5.6-sol"``. An
      implementation splits it with :func:`split_vendor_key` and looks the
      model up *within that vendor*, so an unqualified string keeps resolving
      against the Claude table exactly as before.
    * A model is only ever priced by **its own vendor's** rows. Two vendors
      shipping a same-named model must not cross-resolve; neither may an
      OpenAI model inherit Claude's derived cache multipliers - see
      :class:`ModelPrice`.
    * Unknown stays unknown: :data:`UNKNOWN_MODEL` bare, or
      :func:`unknown_model_key` when a storage key is wanted. ``codex-auto-review``
      has no published rate and takes this path - tokens counted, ``$0``, name
      surfaced (SPEC-CODEX 3).
    * Anything the table hands back for display - ``display_name``,
      ``unknown_models`` - carries the **raw** model name, never the storage
      key. Run keys through :func:`raw_model_of_key` on the way out.
    """

    def canonical_model(self, raw_model: str) -> ModelKey:
        """Map a raw ``message.model`` string to a price-table key.

        Accepts a bare or vendor-qualified string; returns the **bare**
        canonical key (the vendor is carried alongside, in
        :attr:`ModelCostRow.vendor` / :attr:`ModelPrice.vendor`).

        Returns :data:`UNKNOWN_MODEL` when the string is not recognised.
        Must be total: never raises, never returns an empty string.
        """
        ...

    def is_known(self, raw_model: str) -> bool:
        """True when :meth:`canonical_model` resolves to a priced model."""
        ...

    def display_name(self, raw_model: str) -> str:
        """Human label for the menu, e.g. ``"Fable 5"``.

        For an unknown model, returns the raw string itself so the user sees
        the actual unrecognised name (SPEC 3.3 trap 5).
        """
        ...

    def price_for(self, raw_model: str, day: dt.date) -> ModelPrice | None:
        """Price row in effect for *raw_model* on *day*, or ``None``.

        ``None`` means unknown model or no row covering that date; callers
        must then price at ``$0`` and surface the model name - never fall back
        to another model's rate.
        """
        ...

    def cost_usd(self, raw_model: str, usage: ModelUsage, day: dt.date) -> Usd:
        """Notional USD for *usage* of *raw_model* incurred on *day*.

        Returns ``0.0`` for an unknown or unpriced model.
        """
        ...


@runtime_checkable
class TranscriptIndexer(Protocol):
    """``indexer.py`` - the performance-critical incremental scanner (SPEC 3.2).

    Contract obligations:

    * **Background thread only.** Never called from the AppKit main thread.
    * **Never** ``read()``/``readlines()`` a transcript; ``seek(offset)`` then
      iterate lines, discarding a trailing partial line.
    * Pre-filter on ``(size, mtime)`` and on the lookback window before
      opening anything; a tick where nothing changed must open no files.
    * Substring-test ``'"usage"' in line`` before ``json.loads``.
    * Dedup on ``requestId`` (else message ``id``) for the **current local
      day only**; drop the set at day rollover.
    * Bucket by **raw** model string and by **local** date.
    * Survive per-file errors: record them in :attr:`ScanResult.errors`.
    """

    def scan_once(self, *, deadline: float | None = None) -> ScanResult:
        """Run one incremental pass and return the newly counted usage.

        Args:
            deadline: optional ``time.monotonic()`` value at which to stop
                early and return partial progress. This is how the first-run
                index stays chunked and yields between files (SPEC 3.2); the
                next call resumes where this one stopped.
        """
        ...

    def progress(self) -> IndexProgress:
        """Current progress snapshot. Cheap; safe to call every UI tick."""
        ...

    def reset(self) -> None:
        """Discard all scan state, forcing a full re-index of the window."""
        ...


@runtime_checkable
class TranscriptSource(Protocol):
    """One vendor's corpus, as ``app.py`` sees it (SPEC-CODEX 4).

    :class:`TranscriptIndexer` plus the identity and quota bits needed to drive
    **N sources in a loop** instead of special-casing Codex::

        for source in self.sources:                 # claude, codex, …
            if not source.available():
                continue                            # absent ~/.codex is normal
            result = source.scan_once(deadline=deadline)
            store.merge(result.deltas)              # keys carry the vendor
        progress = IndexProgress.combined(s.progress() for s in self.sources)
        rows = [*account_source.rows(), *(r for s in self.sources
                                          for r in s.quota_rows())]

    Every existing obligation of :class:`TranscriptIndexer` still holds -
    background thread only, never ``read()`` a transcript, ``(size, mtime)``
    pre-filter, substring pre-filter before ``json.loads``, dedup, survive
    per-file errors. Adding a third vendor later means adding a source to that
    list and a price table, and touching nothing else.

    Additional obligations:

    * :meth:`scan_once` must stamp :attr:`ScanResult.vendor` with
      :attr:`vendor`, and emit deltas keyed by :data:`VendorModelKey` for that
      vendor (a bare key is tolerated and read as claude, so only the Codex
      source is actually obliged to qualify - but qualifying is idempotent and
      preferred).
    * :meth:`progress` must stamp :attr:`IndexProgress.vendor` likewise.
    * :meth:`available` must be **cheap and non-throwing**; it is called every
      tick and a missing corpus is a normal state, not an error.
    * A source that reads a vendor's quota from its own transcripts returns it
      from :meth:`quota_rows`; one that has no quota of its own (Claude, whose
      quota comes from :class:`AccountSource`) returns ``()``.

    Note: this is a *data* protocol - ``isinstance`` works, ``issubclass``
    raises ``TypeError``, as for any protocol with non-method members.
    """

    @property
    def vendor(self) -> Vendor:
        """Which vendor this source produces. Constant for the object's life."""
        ...

    @property
    def root(self) -> Path:
        """Corpus root, e.g. :data:`PROJECTS_DIR` or
        :data:`CODEX_SESSIONS_DIR`. Shown in Settings; never written to."""
        ...

    def available(self) -> bool:
        """True when this vendor's corpus exists and is readable.

        False is a normal state - a Claude-only machine has no ``~/.codex``,
        and a Codex-only machine has no ``~/.claude/projects`` (SPEC-CODEX
        5.5). Callers must skip an unavailable source silently: no error row,
        no empty section, no zeroed cost.
        """
        ...

    def scan_once(self, *, deadline: float | None = None) -> ScanResult:
        """One incremental pass; see :meth:`TranscriptIndexer.scan_once`."""
        ...

    def progress(self) -> IndexProgress:
        """Progress snapshot stamped with :attr:`vendor`. Cheap."""
        ...

    def reset(self) -> None:
        """Discard this source's scan state only, leaving other vendors' alone."""
        ...

    def quota_rows(self) -> tuple[AccountRow, ...]:
        """Read-only quota rows this source can build from its own corpus.

        Codex returns one pseudo-account from the newest
        ``payload.rate_limits.primary`` it has seen - ``used_percent`` onto
        :attr:`AccountRow.seven_day_pct`, ``resets_at`` (epoch) formatted onto
        ``seven_day_resets_at``, ``plan_type`` passed through - with
        ``switchable=False``. Claude returns ``()``: its accounts come from
        :class:`AccountSource`, which is the single source of truth for them
        and must not be duplicated here.

        Must not do a scan of its own; it reports what the last scan learned.
        """
        ...


@runtime_checkable
class RollupStore(Protocol):
    """``rollup.py`` - the daily aggregate store plus cost math (SPEC 2.2).

    The only persistent aggregate in the program:
    ``{date: {model: {5 counters}}}``, bounded by the lookback window, a few
    kilobytes in total. Writes are atomic (temp file + ``os.replace``).

    Two *optional* capabilities are discovered by name rather than required
    here, so a minimal store still satisfies the protocol:

    ``clear()``
        Drop every day. Its presence is what makes ``Rebuild cost index``
        appear at all - rebuilding without emptying would double-count.
    ``retract(day, model, usage) -> ModelUsage`` / ``retract_rollups(rollups)``
        Subtract a previously merged contribution, clamped at zero. Its
        presence is what makes :attr:`ScanResult.retractions` mean anything;
        an owner holding a store without it must treat a non-empty
        ``retractions`` as a reason to rebuild rather than silently ignore it.
    ``drop_vendors(vendors) -> int``
        Drop only those vendors' rows (matched with :func:`vendor_of_key`),
        deleting any day left with no models, and return how many rows went.
        This is the per-vendor half of the lost-scan-state cure: the two
        vendors share one store but not one accounting fate, so losing
        :data:`CODEX_SCAN_STATE_PATH` must re-index Codex only. Without it the
        owner falls back to ``clear()`` and re-reads everything, which is
        correct but destroys any day whose transcripts have since aged off
        disk.
    """

    def load(self) -> None:
        """Load from disk. A missing or corrupt file means "start empty" -
        the store is a pure cache and is rebuildable by re-indexing."""
        ...

    def save(self) -> None:
        """Persist atomically (temp file + ``os.replace``)."""
        ...

    def get(self, day: DayKey) -> DayRollup | None:
        """Rollup for one local day, or ``None`` if that day has no data."""
        ...

    def days(self) -> tuple[DayKey, ...]:
        """Every day held, sorted ascending."""
        ...

    def merge(self, rollups: Iterable[DayRollup]) -> None:
        """Add scanned deltas (:attr:`ScanResult.deltas`) into the store.

        Per-model, per-day field-wise addition. Must be idempotent with
        respect to the indexer's dedup guarantee: the indexer never emits the
        same request twice, so ``merge`` simply adds.

        **Must call** :meth:`DayRollup.with_normalized_keys` on every incoming
        delta before adding it. Deltas may still arrive with bare model keys
        while the on-disk days are vendor-qualified; without normalising here,
        the same model would accumulate under two keys and the day would
        double-count. The call is idempotent and allocation-free when the keys
        are already qualified.
        """
        ...

    def prune(self, *, today: DayKey, keep_days: int) -> None:
        """Drop days older than the ``keep_days``-long window ending *today*."""
        ...

    def cost_breakdown(
        self,
        pricing: PricingTable,
        *,
        today: DayKey,
        progress: IndexProgress,
    ) -> CostBreakdown:
        """Compute every figure the Cost menu section renders.

        Each day is priced with the row in effect **on that day**, so the
        Sonnet 5 intro->standard rollover leaves historical days correct.
        ``by_model`` covers *today* only, ordered by descending USD with the
        unknown bucket last. *progress* is threaded through verbatim so the
        UI can honour the partial-index rule in SPEC 4.3 - with several
        sources it is :meth:`IndexProgress.combined` over all of them.

        Window totals span **every** vendor in the store (SPEC-CODEX 5.2),
        with the per-vendor split in :attr:`WindowCost.vendor_usd` and the
        grouped rows in :attr:`CostBreakdown.by_vendor`. A vendor with no
        usage contributes no group and no split entry, so it renders no
        section (SPEC-CODEX 5.5).
        """
        ...


@runtime_checkable
class AccountSource(Protocol):
    """``accounts.py`` - a thin adapter over ``claude_swap`` (SPEC 3.1).

    Reuse, do not reimplement: rows come from ``switcher.accounts_snapshot()``
    (backed by claude-swap's paced usage store, so **no API calls of our
    own**), autoswitch from ``claude_swap.autoswitch.AutoSwitchEngine``
    sharing ``~/.claude-swap-backup/autoswitch_state.json``, switching from
    ``claude_swap.switcher``.

    ``claude_swap``'s ``autoswitch.*`` settings remain the single source of
    truth for the toggle; our ``settings.json`` key is only a first-run
    default and a fallback when claude-swap reports nothing.

    Every method here may do I/O and therefore runs on the background thread.
    """

    def rows(self) -> tuple[AccountRow, ...]:
        """All accounts, ordered by :attr:`AccountRow.slot` ascending."""
        ...

    def active(self) -> AccountRow | None:
        """The active account, or ``None`` if none is active."""
        ...

    def refresh(self, *, force: bool = False) -> None:
        """Re-read claude-swap's usage store.

        ``force=False`` respects claude-swap's own pacing. ``force=True``
        backs the explicit ``Refresh now`` menu item.
        """
        ...

    def switch_to(self, slot_or_alias: str) -> bool:
        """Switch the active account. Returns True on success.

        Must return ``False`` for anything that is not a switchable
        claude-swap account - a Codex pseudo-account
        (:attr:`AccountRow.switchable` False) is read-only and there is
        nothing to switch to (SPEC-CODEX 4).
        """
        ...

    def autoswitch_enabled(self) -> bool:
        """Whether the autoswitch engine is enabled (claude-swap's answer)."""
        ...

    def set_autoswitch_enabled(self, enabled: bool) -> None:
        """Enable/disable autoswitch, writing through to claude-swap so
        ``cswap config set autoswitch.*`` and our toggle stay in agreement."""
        ...

    def evaluate_autoswitch(self) -> str | None:
        """Run one autoswitch evaluation at claude-swap's cadence.

        Returns the alias switched to, or ``None`` if no switch happened.
        Must be a no-op returning ``None`` when the toggle is off.
        """
        ...


def merge_quota_rows(rows: Sequence[AccountRow]) -> tuple[AccountRow, ...]:
    """Arbitrate the transcript-derived Codex row against live per-account rows.

    The transcript corpus carries no account id, so its percentage can only
    honestly describe whichever login produced the rollouts - the ACTIVE one.
    When a live row (SPEC-CODEX 6) for the active login carries a figure, it is
    identified AND fresher, and the transcript row must not sit beside it as a
    second, older number for the same account (SPEC 4.3). When no live row can
    speak for the active login - not onboarded, dead credential, endpoint down
    past the expiry, feature off - the transcript row returns unchanged, with
    its own age note. Both are never shown at once; nothing else is touched.

    Pure and total: evaluated on every worker tick, so a registry toggle or a
    fetch landing takes effect without a restart. Order is preserved.
    """
    def has_figure(row: AccountRow) -> bool:
        return (
            row.seven_day_pct is not None
            or row.five_hour_pct is not None
            or bool(row.scoped_windows)
        )

    def is_transcript_row(row: AccountRow) -> bool:
        return row.vendor == VENDOR_CODEX and row.slot == CODEX_PSEUDO_ACCOUNT_SLOT

    live_active_speaks = any(
        row.vendor == VENDOR_CODEX
        and not is_transcript_row(row)
        and row.is_active
        and has_figure(row)
        for row in rows
    )
    if not live_active_speaks:
        return tuple(rows)
    return tuple(row for row in rows if not is_transcript_row(row))


# ---------------------------------------------------------------------------
# 7. settings.json schema
# ---------------------------------------------------------------------------

SETTINGS_DEFAULTS: dict[str, Any] = {
    # --- feature switches (top-level menu items, per SPEC 4.2) -------------
    "autoswitch_enabled": False,
    "cost_tracking_enabled": True,
    "history_enabled": True,
    # --- vendors (SPEC-CODEX) ---------------------------------------------
    "codex_tracking_enabled": True,
    "codex_live_quota_enabled": False,
    "codex_show_extra_limits": False,
    # --- integrity (roadmap item 2) ---------------------------------------
    "self_audit_enabled": True,
    # --- local dashboard (roadmap item 9; dashboard.py) -------------------
    "dashboard_enabled": True,
    # --- attribution (roadmap item 6; attribution.py) ---------------------
    "cost_by_project_enabled": True,
    # --- notifications (roadmap 7; notify.py) -----------------------------
    "notifications_enabled": True,
    "telegram_notifications_enabled": False,
    "notification_threshold_pct": 85,
    "unpriced_alert_min_tokens": 1_000_000,
    "codex_fleet_line_enabled": True,
    "scoped_fleet_line_enabled": True,
    "codex_pace_forecast_enabled": True,
    "codex_pricing_tier": "standard",
    # --- token refresh (roadmap 13; SPEC-CODEX 6.4) -----------------------
    "codex_refresh_enabled": True,
    # --- scan / cadence (SPEC 3.5); all intervals live here ---------------
    "lookback_days": 30,
    "ui_interval_seconds": 60,
    "cost_interval_seconds": 300,
    "codex_quota_interval_seconds": 300,
    # --- title components (SPEC 4.1: "<icon> podol 17% F3% $12/d") --------
    "title_view": "standard",
    "title_icon_style": "bolt",
    "title_show_icon": True,
    "title_show_alias": True,
    "title_show_five_hour_pct": True,
    "title_show_seven_day_pct": False,
    "title_show_scoped_pct": True,
    "title_show_cost": True,
    "title_show_tokens": False,
    "title_show_codex_pct": False,
    "title_show_companion": False,
    "title_show_coins": False,
    "title_show_boss": False,
    "title_show_fleet": True,
    "title_compact": False,
    # --- menu design (wave 2, 2026-09-25) ---------------------------------
    "title_merge_alerts": False,
    "title_show_reset_credit": True,
    "title_show_next_unlock": False,
    "menu_layout_classic": False,
    # --- menu themes (design 3, 2026-09-25; belkins default) -------------
    "menu_theme": "belkins",
    "belkins_animations_enabled": True,
    "belkins_hub_view": "luxury",
    "belkins_thinking_guard": True,
    "belkins_fable_guard": True,
    "pinned_admission_max_pct": 85.0,
    "pinned_admission_min_eta_min": 45.0,
    "belkins_native_tail": False,
    "belkins_slim_hero": True,
    # --- session ownership (Claude Code 2.1.333+ account prompt) ----------
    "account_dialog_off": False,
    "active_stale_hold_under_followers": True,
    "compaction_early_window_pct": 10.0,
    # Two notices under ``notifications_enabled`` (SPEC-CAPACITY 17.8): a live
    # session waits for an account pick; a live session lost its thinking.
    "notify_session_asking": True,
    "notify_thinking_dropped": True,
    # --- smart fleet & ROI upgrades --------------------------------------
    "codex_autoswitch_enabled": False,
    "codex_autoswitch_threshold_pct": 85,
    "expiring_quota_alert_enabled": True,
    "reset_imminent_alert_enabled": True,
    "telegram_commands_enabled": False,
    "global_hotkeys_enabled": False,
    "monthly_subscription_usd": 0,
    # --- Antigravity & Gemini models availability -------------------------
    "antigravity_enabled": True,
    "antigravity_plan": "auto",
    "antigravity_poll_interval_seconds": 300,
    "title_show_antigravity": False,
    # --- Capacity: machine headroom & the live AI fleet (SPEC-CAPACITY) ----
    # The engine is one in-process pass over the process table (about 5 ms),
    # so it is on by default; the title token is off so a quiet machine's
    # title stays byte-identical. Gigabytes are binary. ``capacity_notify_soft_states``
    # adds notifications for the states a busy Mac lives in (few left,
    # swapping, heat, cpu); critical memory, runaway growth and the panel's
    # own cap notify without it.
    "capacity_enabled": True,
    "capacity_interval_seconds": 10,
    "capacity_reserve_gb": 4,
    "capacity_notify_left": 2,
    "capacity_notifications_enabled": True,
    "capacity_notify_soft_states": False,
    "capacity_self_cap_mb": 1024,
    # What `bswap doctor` compares the panel's own footprint with (SPEC-CAPACITY 19.5): one line
    # when it is above, nothing done about it. The cap above is the restart; this is the warning.
    "capacity_self_budget_mb": 150,
    # The control room's "+N" after the Antigravity chip (SPEC-CAPACITY 13.6).
    "title_show_capacity": False,
    # --- Worktrees (SPEC-CAPACITY 14) ----------------------------------------
    # Read on a thread of its own, never inside the Capacity pass. ``worktree_root`` is the
    # one optional folder walked for repositories (four levels, at most once an hour): an
    # absolute path or empty (see :func:`normalize_worktree_root`). It is never shown.
    "worktrees_enabled": True,
    "worktree_root": "",
    # --- Belkins Usage Panel update checker -------------------------------
    "update_check_enabled": True,
}
"""Full ``settings.json`` schema with defaults.

Treat as read-only; :func:`normalize_settings` returns a fresh dict.

The ``title_show_*`` keys are exactly the components of SPEC 4.1's title, each
individually toggleable. ``autoswitch_enabled`` defaults to ``False`` so a
fresh install never starts switching accounts unasked; :class:`AccountSource`
remains the runtime source of truth for it.

Vendor keys (SPEC-CODEX):

``codex_tracking_enabled``
    Whether to construct and scan the Codex :class:`TranscriptSource` at all.
    Defaults ``True``, which costs nothing on a machine without ``~/.codex``:
    :meth:`TranscriptSource.available` returns False and the source is skipped.
``title_show_codex_pct``
    Defaults ``False``. The title is already five components wide and the menu
    bar is finite; the Codex percentage is opt-in, and the Codex section in
    the menu is *not* gated on it. With live per-account rows (SPEC-CODEX 6)
    it shows the ACTIVE Codex account only - the login ``~/.codex`` holds.
``codex_live_quota_enabled``
    Defaults ``False``. Whether the live per-account Codex quota source
    (SPEC-CODEX 6, ``codex_accounts.py``) polls at all. Off = no network
    request is ever made and the menu is byte-for-byte the single log-derived
    Codex row. This is the rollback switch.
``codex_quota_interval_seconds``
    Per-account poll period for the live source. Clamped by
    :data:`SETTINGS_BOUNDS`; the floor protects the endpoint, not the CPU.
``cost_by_project_enabled``
    Defaults ``True``. Whether the indexers attribute what they read to a
    project and a session (``attribution.py``, roadmap item 6). Off = no scope
    is resolved, ``attribution.json`` is never written, no project name reaches
    ``history.sqlite``, and the Cost section is byte-for-byte what it was before
    the feature existed.
``history_enabled``
    Defaults ``True``. Whether each cost job mirrors the store's days into
    :data:`HISTORY_DB_PATH`. Off = the file is never opened or created, the
    Export items still work against whatever is already recorded, and the menu
    is byte-for-byte unchanged. This is the off switch for roadmap item 8.
``codex_show_extra_limits``
    Defaults ``False``. Whether ``additional_rate_limits`` (per-model buckets
    such as a Spark or reserve pool) render as extra bars under each account.
``codex_fleet_line_enabled``
    Defaults ``True``. The Codex block's fleet heading (``Codex 0/4 · next
    Sat 09:00 (vlad)``) - rooms with headroom and when the next one opens, the
    twin of the Claude title suffix. Off = the block is exactly the per-account
    rows, byte-for-byte the pre-roadmap layout. It draws only when a LIVE row
    exists, so a machine with the live source off never sees it either way.
``scoped_fleet_line_enabled``
    Defaults ``True``. The Accounts block's per-scoped-window fleet heading
    (``Fable 2/5 · next Tue 09:00``) - how many switchable, enabled, un-noted
    claude-swap slots still have room in that model's weekly window, and when
    the soonest full one resets. Off = the Accounts block is byte-for-byte the
    pre-2026-09-25 layout. A machine whose slots report no scoped window, and a
    Codex-only machine, never see it either way.
``codex_pace_forecast_enabled``
    Defaults ``True``. Whether a rising weekly window earns the ``at this
    pace: wall in 6h`` info note from the sidecar's per-account sample ring
    (roadmap 10). Off = no note; the samples are still recorded, because the
    ring is what makes the note honest the moment it is switched back on.
``codex_pricing_tier``
    One of ``standard`` / ``fast`` / ``batch``, default ``standard``. The ONLY
    thing it changes is the notional-cost label: rollouts do not say which tier
    ran, and ``pricing.py`` carries standard rates only, so a non-standard tier
    makes the Codex cost heading say ``fast tier rates not loaded`` rather than
    re-scaling a figure nobody measured (roadmap 11).
``codex_refresh_enabled``
    Defaults ``True`` (since 2026-09-25; it shipped ``False`` and every widget
    copy of a ten-day Codex token then expired unannounced on Sep 20). On, the
    live source may POST an OAuth refresh grant for an account whose access
    token is inside 24 h of expiry (and exactly once more on a 401),
    persisting the rotated tokens to that account's ``auth.json`` before using
    them. Four guards bound it (SPEC-CODEX 6.4): the account ``~/.codex`` is
    logged in as is **never** rotated (the ChatGPT app owns that grant); a
    refusal (``invalid_grant``, ``refresh_token_reused`` / ``_expired`` /
    ``_invalidated``, flat or nested) is terminal until the credential file
    changes, across polls and restarts; a file the Codex CLI rotated while our
    POST was in flight is kept, never overwritten; and a token read from
    ``~/.codex`` is used read-only and never refreshed. Off, **not one token
    request is ever made** and a token near expiry shows ``relogin in 1d 4h``.

Notification keys (roadmap item 7, ``notify.py``):

``notifications_enabled``
    Defaults ``True``: the off switch for the whole feature, macOS and Telegram
    alike. With it off, ``Notifier.notify`` returns before it reads the ledger,
    so a disabled feature costs no I/O and leaves no state behind.
``telegram_notifications_enabled``
    Defaults ``False``. Telegram needs a bot token, which only exists once
    ``python -m cc_usage_widget.notify setup`` has written ``notify.json``; a
    default of True would be a switch that cannot work. The Settings item stays
    greyed out until that file is present and 0600.
``notification_threshold_pct``
    The percentage a window must cross UPWARD to notify, 50-100 (default 85).
    100 is always notified separately as a wall, and a window that then falls
    below ``notify.RECOVERY_PCT`` notifies once as "back" — so this key sets one
    edge, never a band the widget re-interprets.
``unpriced_alert_min_tokens``
    Default 1,000,000. A model with no published rate notifies ONCE (key
    ``unpriced:<model>``) when today's tokens in its unpriced bucket reach this
    floor: every such token is priced $0, so the Cost figures are a floor until
    ``pricing.py`` learns the rate. 0 turns the alert off; nothing is fetched.

``dashboard_enabled``
    Defaults ``True``. Whether the Cost section offers ``Open dashboard``
    (roadmap item 9, ``dashboard.py``). Off = the item is absent and no
    ``dashboard.html`` is ever rendered, written or opened, so the menu is
    byte-for-byte the pre-roadmap layout. The page is built only on a click -
    never on a tick - so the switch costs nothing either way; it exists so an
    operator who does not want a spend record sitting on disk can say so.

``title_compact``
    Defaults ``False`` (roadmap 16). A different title, not another component:
    when on, the bar shows the two active figures and nothing else (``V·C
    100/100`` - the active Claude alias's initial and 5h percentage, the Codex
    vendor initial and the active account's weekly percentage), and every
    ``title_show_*`` toggle above is ignored because none of those components
    is rendered, with one exception: ``title_show_capacity`` adds its ``+N`` as the
    last group (SPEC-CAPACITY 13.6), so switching it leaves this title as it is.
    Off = the SPEC 4.1 title, byte for byte. The budget is
    ``render.COMPACT_TITLE_MAX``. Off is not a promise the full title is
    drawn: when the window server reports the item hidden on a visible bar,
    the app shows the compact title for the rest of the run without writing
    this key (``CCUsageWidgetApp._check_title_fits``).

``title_show_fleet``
    Defaults ``True``, and unlike the other title components it costs nothing
    in the steady state: the fleet suffix (``0/4 · next 00:00``) is rendered
    ONLY while the active account is at or over the autoswitch threshold, or
    while a standing verdict says nothing can be switched to. That is exactly
    the moment the operator needs to know whether another room is free and
    when the next one opens — see ``render_title``.

``title_merge_alerts``
    Defaults ``False`` (design wave 2). On, the full title replaces the Codex
    ``C⚠`` and the bare ``⚠`` with ONE ``⚠N``, where N is the number of rows in
    the menu's Needs attention section (noted Claude slots, active included,
    plus alarmed Codex rows) - so the glyph always equals the menu's count and
    the title gets narrower. The engine verdict (``⚠ ext``, ``⛔ exhausted``)
    is never merged. The compact title ignores it. Off = today's title.

``title_show_reset_credit``
    Defaults ``True`` (design wave 2). When the ACTIVE Codex account is capped
    and reports ``reset_credits_usable > 0``, the title's ``↺<duration>``
    countdown becomes a green ``↺now`` (four characters, the same budget) and
    the compact title appends ``↺``. Display only - nothing consumes a credit.
    Off = today's countdown. Listed in Settings only where Codex exists.

``title_show_next_unlock``
    Defaults ``False`` (opt-in). When enabled (and not in compact or icon-only
    mode), appends a compact next-unlock token (e.g. ``🔓3h``) when a capped
    Claude Fable or Codex seat is unlocking within 24 hours. Off by default so
    the steady-state menu-bar title stays byte-for-byte unchanged.

``title_show_capacity``
    Defaults ``False`` (opt-in, SPEC-CAPACITY 13.6). On, the title gains the
    control room's machine figure after the Antigravity chip: ``+N`` quiet for a
    ``yes``, in the warning tone for ``tight`` and the critical tone for ``no``,
    ``mem!`` in the critical state, and nothing at all while the machine half is
    unknown (Capacity off, a failed reading, a reading older than three
    intervals). Off by default so a quiet machine's title stays byte for byte.

``notify_session_asking`` / ``notify_thinking_dropped``
    Both default ``True`` (SPEC-CAPACITY 17.8). One notification when a live
    Claude session waits for the person to pick an account, and one when a live
    session can no longer use its thinking from another organization: once per
    ask or drop, named by the folder's own name, never a path. Still gated by
    ``notifications_enabled``.

``reset_imminent_alert_enabled``
    Defaults ``True``. Gates ledger-deduped imminent-unlock alerts (capped
    Claude Fable or Codex seat unlocking within 15 minutes) and high-usage
    Codex reset-credit alerts (>= 90% with ``reset_credits_usable > 0``).
    Still gated by ``notifications_enabled``.

``menu_layout_classic``
    Defaults ``False`` (design wave 2). The dropdown is the glance layout
    (cards, Needs attention, Claude, Codex, activity, tools). On = today's
    layout, wording and ``resets …`` format, byte for byte - the rollback
    switch. The classic layout is also chosen automatically for a snapshot with
    no Claude accounts and no live Codex row (the Codex-only features-off and
    never-onboarded machines), which keeps them byte-for-byte as they were.

``menu_theme``
    Defaults ``"cards"`` (design 4; ``"apple"`` in design 3). Which dropdown to draw: one of the three
    native card themes (``apple``, ``dense``, ``cards``; each followed by the
    same native tail) or one of the text layouts (``glance``, ``classic``).
    Picked in Settings ▸ Theme. A file written before this key existed with
    ``menu_layout_classic: true`` migrates to ``"classic"``; the Theme menu
    keeps ``menu_layout_classic`` equal to ``menu_theme == "classic"``, and a
    true ``menu_layout_classic`` still means the classic layout on its own.

**These keys must be declared here to exist.** :func:`normalize_settings`
drops unknown keys, so a vendor setting added only in ``app.py`` would be
silently discarded on the next save.
"""

SETTINGS_BOUNDS: dict[str, tuple[int | float, int | float]] = {
    "lookback_days": (1, 365),
    "ui_interval_seconds": (15, 3600),
    "cost_interval_seconds": (30, 86_400),
    "codex_quota_interval_seconds": (60, 3600),
    "antigravity_poll_interval_seconds": (60, 3600),
    "capacity_interval_seconds": (5, 300),
    "capacity_reserve_gb": (0, 32),
    "capacity_notify_left": (0, 20),
    "capacity_self_cap_mb": (256, 8192),
    "capacity_self_budget_mb": (32, 8192),
    "notification_threshold_pct": (50, 100),
    "codex_autoswitch_threshold_pct": (50, 100),
    "unpriced_alert_min_tokens": (0, 1_000_000_000),
    "monthly_subscription_usd": (0, 100_000),
    "pinned_admission_max_pct": (40.0, 99.0),
    "pinned_admission_min_eta_min": (5.0, 240.0),
    "compaction_early_window_pct": (0.0, 25.0),
}
"""Inclusive clamps for the integer settings.

Floors exist to protect the SPEC 2.1 idle-CPU budget: a 1-second cost tick
would defeat the whole design.
"""

SETTINGS_CHOICES: dict[str, tuple[str, ...]] = {
    "codex_pricing_tier": ("standard", "fast", "batch"),
    "antigravity_plan": ("auto", "free", "pro", "ultra", "enterprise"),
    "menu_theme": ("belkins", "apple", "dense", "cards", "glance", "classic"),
    "belkins_hub_view": ("luxury", "detailed", "bento", "cleanmymac"),
    "title_view": ("standard", "full", "companion", "raid", "cost", "compact", "icon_only"),
    "title_icon_style": (
        "bolt",
        "companion",
        "companion_mono",
        "bars",
        "flame",
        "cpu",
        "crown",
        "shield",
        "sparkles",
        "arrows",
        "none",
    ),
}
"""Allowed values for the string settings, first entry = the default.

A string setting is an enum or it is not a setting: free text in
``settings.json`` would reach a label, and :func:`normalize_settings` has no
way to judge prose. A value outside its tuple falls back to the default
exactly as an out-of-range int is clamped. The one exception is
``worktree_root``, a path that reaches no label at all: it is normalised by
:func:`normalize_worktree_root` instead."""


WORKTREE_ROOT_MAX_CHARS = 1024
"""A longer ``worktree_root`` is not a folder anybody typed; it reads as empty."""


def normalize_worktree_root(value: Any) -> str:
    """``worktree_root`` exactly as stored, when it is an absolute path, or ``""``.

    The one free-text setting, and a path: it is handed to the worktrees engine and to no
    label, sheet, log line or JSON. It is read exactly as the folder picker gave it: no strip
    and no normalising (review O2). macOS allows a folder name that ends in a space, and the
    owner's projects folder has one, so a strip would name its sibling, which the worktrees
    read would then walk. One form is still expanded: a value written by hand that starts with
    ``~``, which 1.5.0 took as the home folder. A picked folder is absolute and never starts
    with ``~``, so the expansion changes none. A relative path, a non-string, text with a NUL
    or a line break, or one past :data:`WORKTREE_ROOT_MAX_CHARS` reads as empty (no root
    walked), never as a guess at what was meant."""
    if not isinstance(value, str):
        return ""
    if value.startswith("~"):
        value = os.path.expanduser(value)
    if not value or len(value) > WORKTREE_ROOT_MAX_CHARS or any(ch in value for ch in "\x00\n\r"):
        return ""
    if not os.path.isabs(value):
        return ""
    return value


def normalize_settings(raw: Mapping[str, Any] | None) -> dict[str, Any]:
    """Return a complete, type-correct settings dict.

    Fills missing keys from :data:`SETTINGS_DEFAULTS`, drops unknown keys,
    coerces bools and ints, and clamps ints to :data:`SETTINGS_BOUNDS`. A junk
    value falls back to its default rather than raising - a hand-edited
    ``settings.json`` must never prevent the widget from starting.

    Args:
        raw: parsed ``settings.json`` contents, or ``None`` on first run.

    Returns:
        A fresh dict with exactly the keys of :data:`SETTINGS_DEFAULTS`.
    """
    out: dict[str, Any] = dict(SETTINGS_DEFAULTS)
    if not raw or not isinstance(raw, Mapping):
        return out
    for key, default in SETTINGS_DEFAULTS.items():
        if key not in raw:
            continue
        value = raw[key]
        if isinstance(default, bool):
            if isinstance(value, bool):
                out[key] = value
            elif isinstance(value, int):
                out[key] = bool(value)
            continue
        if isinstance(default, int):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                continue
            low, high = SETTINGS_BOUNDS[key]
            out[key] = min(max(int(value), int(low)), int(high))
            continue
        if isinstance(default, float):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                continue
            val = float(value)
            if not math.isfinite(val):
                continue
            low, high = SETTINGS_BOUNDS[key]
            out[key] = min(max(val, float(low)), float(high))
            continue
        if key == "worktree_root":
            out[key] = normalize_worktree_root(value)
            continue
        if isinstance(default, str):
            # An enum, never free text: a value outside the tuple falls back to
            # the default, the string twin of clamping an out-of-range int.
            choices = SETTINGS_CHOICES.get(key, ())
            if isinstance(value, str) and value in choices:
                out[key] = value
    # Design 3 migration: a file from before `menu_theme` that chose the
    # classic rollback keeps the classic menu rather than jumping to a theme.
    if "menu_theme" not in raw and out["menu_layout_classic"] is True:
        out["menu_theme"] = "classic"
    return out


# ---------------------------------------------------------------------------
# 8. Whole-file JSON glue
# ---------------------------------------------------------------------------


def scan_state_to_json(
    states: Mapping[str, FileScanState],
) -> dict[str, dict[str, Any]]:
    """Serialise the scan-state file: ``{abs path: entry}`` (SPEC 3.2)."""
    return {path: state.to_json() for path, state in states.items()}


def scan_state_from_json(obj: Any) -> dict[str, FileScanState]:
    """Parse the scan-state file, **skipping** malformed entries.

    Skipping is safe by construction: a dropped entry re-reads that file from
    offset 0, which is exactly the truncation path. A non-mapping top level
    yields an empty dict (full re-index).
    """
    if not isinstance(obj, Mapping):
        return {}
    out: dict[str, FileScanState] = {}
    for path, raw in obj.items():
        try:
            out[str(path)] = FileScanState.from_json(raw)
        except (TypeError, ValueError):
            continue
    return out


def rollups_to_json(
    rollups: Mapping[DayKey, DayRollup] | Iterable[DayRollup],
) -> dict[str, dict[str, dict[str, int]]]:
    """Serialise the rollup file: ``{date: {model: {5 counters}}}`` (SPEC 2.2).

    Accepts either a day-keyed mapping or an iterable of :class:`DayRollup`.
    Keys are emitted sorted so the file is diff-stable.
    """
    if isinstance(rollups, Mapping):
        items = [rollups[day] for day in sorted(rollups)]
    else:
        items = sorted(rollups, key=lambda r: r.day)
    return {rollup.day: rollup.to_json() for rollup in items}


def rollups_from_json(obj: Any) -> dict[DayKey, DayRollup]:
    """Parse the rollup file, **skipping** malformed days.

    The rollup file is a pure cache, so tolerating partial corruption (rather
    than crashing at launch) is correct; the affected days simply read as
    empty until re-indexed.
    """
    if not isinstance(obj, Mapping):
        return {}
    out: dict[DayKey, DayRollup] = {}
    for day, raw in obj.items():
        try:
            rollup = DayRollup.from_json(str(day), raw)
        except (TypeError, ValueError):
            continue
        out[rollup.day] = rollup
    return out


# ---------------------------------------------------------------------------
# 9. Day-key helpers (local time everywhere)
# ---------------------------------------------------------------------------


def local_day_key(epoch_seconds: float) -> DayKey:
    """Local-time :data:`DayKey` for a POSIX timestamp.

    Used for the file-mtime fallback when a record has no usable timestamp.
    """
    return dt.datetime.fromtimestamp(epoch_seconds).strftime(DAY_KEY_FORMAT)


def day_key_from_date(day: dt.date) -> DayKey:
    """Format a ``date`` as a :data:`DayKey`."""
    return day.strftime(DAY_KEY_FORMAT)


def parse_day_key(key: DayKey) -> dt.date:
    """Parse a :data:`DayKey` into a ``date``.

    Raises:
        ValueError: if *key* is not a ``YYYY-MM-DD`` string.
    """
    if not isinstance(key, str):
        raise ValueError(f"bad day key {key!r}")
    return dt.datetime.strptime(key, DAY_KEY_FORMAT).date()


def day_keys_back(today: DayKey, days: int) -> tuple[DayKey, ...]:
    """The *days*-long window **ending on and including** *today*.

    ``day_keys_back("2026-08-17", 7)`` returns 2026-08-11 .. 2026-08-17.
    Inclusive-of-today is what makes SPEC 4.2 consistent: ``Last 7d $86.10``
    with a ``$12.30/day`` average divides by 7.

    Returns keys in ascending order. ``days <= 0`` returns ``()``.
    """
    if days <= 0:
        return ()
    end = parse_day_key(today)
    start = end - dt.timedelta(days=days - 1)
    return tuple(
        day_key_from_date(start + dt.timedelta(days=i)) for i in range(days)
    )


def local_day_key_from_iso(timestamp: str | None) -> DayKey | None:
    """Convert a transcript ISO-8601 ``timestamp`` to a **local** day key.

    Transcripts write UTC with a trailing ``Z``; a value without offset info
    is treated as UTC. The result is the local date, so day buckets match the
    user's clock (SPEC 3.3 trap 4).

    Returns ``None`` when *timestamp* is missing or unparseable; the caller
    must then fall back to :func:`local_day_key` on the file's mtime rather
    than dropping the record.
    """
    if not timestamp or not isinstance(timestamp, str):
        return None
    text = timestamp.strip()
    if text.endswith(("Z", "z")):
        text = f"{text[:-1]}+00:00"
    try:
        parsed = dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone().strftime(DAY_KEY_FORMAT)


# ---------------------------------------------------------------------------
# 10. Shared formatters (one definition, so title and menu cannot disagree)
# ---------------------------------------------------------------------------


def format_usd(value: Usd) -> str:
    """``12.4`` -> ``"$12.40"``. Always two decimals, thousands separated."""
    return f"${value:,.2f}"


def format_tokens(count: int) -> str:
    """``41_200_000`` -> ``"41.2M"``. The menu appends ``" tok"``."""
    if count < 1_000:
        return str(count)
    if count < 1_000_000:
        return f"{count / 1_000:.1f}K"
    if count < 1_000_000_000:
        return f"{count / 1_000_000:.1f}M"
    return f"{count / 1_000_000_000:.1f}B"


def format_pct(value: Pct | None) -> str:
    """``17.4`` -> ``"17%"``; ``None`` -> ``"—"`` (an em dash).

    ``None`` renders as a dash rather than ``0%`` because "not reported" is
    not the same as "none used" - notably ``seven_day_opus`` (SPEC 1).

    ``100%`` is reserved for values that are truly >= 100: the autoswitch
    engine's at-limit escape may legitimately land on an account whose
    window sits at 99.5-99.99%, and rounding that up to "100%" made the
    menu contradict the switch it had just performed (2026-08-25 incident:
    "autoswitch -> podol" while podol's Fable row read 100%). 99.x floors
    to 99% — mirroring claude-swap's own pct_label rule ("99.9 never
    becomes a lying 100").
    """
    if value is None:
        return "—"
    rounded = round(value)
    if rounded >= 100 and value < 100:
        return "99%"
    return f"{rounded:d}%"


# ---------------------------------------------------------------------------
# 11. Fork-free subprocess helper (macOS posix_spawn, MallocStackLogging-clean)
# ---------------------------------------------------------------------------

_MALLOC_DEBUG_ENV_VARS: Final[tuple[str, ...]] = (
    "MallocStackLogging",
    "MallocStackLoggingNoCompact",
    "MallocStackLoggingDirectory",
    "MallocScribble",
    "MallocGuardEdges",
)


def _clean_spawn_env(env: Mapping[str, str] | None) -> dict[str, str]:
    base = dict(os.environ if env is None else env)
    for var in _MALLOC_DEBUG_ENV_VARS:
        base.pop(var, None)
    return base


def _posix_spawn_run(
    cmd: list[str],
    *,
    timeout: float,
    input_bytes: bytes | None,
    env: dict[str, str],
) -> subprocess.CompletedProcess[bytes]:
    if not cmd:
        raise ValueError("spawn_run requires a non-empty command")
    exe = cmd[0]
    if os.sep not in exe and (os.altsep is None or os.altsep not in exe):
        resolved = shutil.which(exe, path=env.get("PATH"))
        if resolved is None:
            raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), exe)
        exe = resolved
    elif not os.path.exists(exe):
        raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), exe)

    in_r = in_w = out_r = out_w = err_r = err_w = devnull_fd = -1
    pid = -1
    sel: selectors.BaseSelector | None = None
    open_fds: set[int] = set()

    def _close_fd(fd: int) -> None:
        if fd >= 0 and fd in open_fds:
            open_fds.discard(fd)
            try:
                os.close(fd)
            except OSError:
                pass

    try:
        out_r, out_w = os.pipe()
        open_fds.update((out_r, out_w))
        err_r, err_w = os.pipe()
        open_fds.update((err_r, err_w))

        file_actions: list[tuple[Any, ...]] = [
            (os.POSIX_SPAWN_DUP2, out_w, 1),
            (os.POSIX_SPAWN_DUP2, err_w, 2),
            (os.POSIX_SPAWN_CLOSE, out_r),
            (os.POSIX_SPAWN_CLOSE, out_w),
            (os.POSIX_SPAWN_CLOSE, err_r),
            (os.POSIX_SPAWN_CLOSE, err_w),
        ]
        if input_bytes is not None:
            in_r, in_w = os.pipe()
            open_fds.update((in_r, in_w))
            file_actions.insert(0, (os.POSIX_SPAWN_DUP2, in_r, 0))
            file_actions.append((os.POSIX_SPAWN_CLOSE, in_r))
            file_actions.append((os.POSIX_SPAWN_CLOSE, in_w))
        else:
            devnull_fd = os.open(os.devnull, os.O_RDONLY)
            open_fds.add(devnull_fd)
            file_actions.insert(0, (os.POSIX_SPAWN_DUP2, devnull_fd, 0))
            file_actions.append((os.POSIX_SPAWN_CLOSE, devnull_fd))

        pid = os.posix_spawn(exe, cmd, env, file_actions=file_actions)

        # Parent closes child ends immediately so EOF propagates cleanly.
        _close_fd(devnull_fd)
        _close_fd(in_r)
        _close_fd(out_w)
        _close_fd(err_w)

        os.set_blocking(out_r, False)
        os.set_blocking(err_r, False)

        sel = selectors.DefaultSelector()
        sel.register(out_r, selectors.EVENT_READ, "stdout")
        sel.register(err_r, selectors.EVENT_READ, "stderr")

        in_view = memoryview(input_bytes) if input_bytes is not None else None
        in_offset = 0
        if in_w >= 0:
            if not in_view:
                _close_fd(in_w)
            else:
                os.set_blocking(in_w, False)
                sel.register(in_w, selectors.EVENT_WRITE, "stdin")

        stdout_chunks: list[bytes] = []
        stderr_chunks: list[bytes] = []
        deadline = time.monotonic() + float(timeout) if timeout is not None else None

        while sel.get_map():
            remaining: float | None = None
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0.0:
                    raise subprocess.TimeoutExpired(
                        cmd,
                        timeout,
                        output=b"".join(stdout_chunks),
                        stderr=b"".join(stderr_chunks),
                    )
            events = sel.select(timeout=remaining)
            if not events and deadline is not None and time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired(
                    cmd,
                    timeout,
                    output=b"".join(stdout_chunks),
                    stderr=b"".join(stderr_chunks),
                )
            for key, _mask in events:
                tag = key.data
                fd = key.fd
                if tag == "stdin":
                    assert in_view is not None
                    try:
                        written = os.write(fd, in_view[in_offset : in_offset + 65536])
                        in_offset += written
                    except BlockingIOError:
                        continue
                    except (BrokenPipeError, OSError):
                        in_offset = len(in_view)
                    if in_offset >= len(in_view):
                        try:
                            sel.unregister(fd)
                        except KeyError:
                            pass
                        _close_fd(fd)
                else:
                    try:
                        chunk = os.read(fd, 65536)
                    except BlockingIOError:
                        continue
                    except OSError:
                        chunk = b""
                    if not chunk:
                        try:
                            sel.unregister(fd)
                        except KeyError:
                            pass
                        _close_fd(fd)
                    elif tag == "stdout":
                        stdout_chunks.append(chunk)
                    else:
                        stderr_chunks.append(chunk)

        # Wait for the child to exit (respecting any remaining timeout).
        status = 0
        while True:
            waited_pid, status = os.waitpid(pid, os.WNOHANG)
            if waited_pid == pid:
                pid = -1
                break
            if deadline is not None and time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired(
                    cmd,
                    timeout,
                    output=b"".join(stdout_chunks),
                    stderr=b"".join(stderr_chunks),
                )
            time.sleep(0.01)

        returncode = os.waitstatus_to_exitcode(status)
        return subprocess.CompletedProcess(
            cmd,
            returncode,
            b"".join(stdout_chunks),
            b"".join(stderr_chunks),
        )
    except subprocess.TimeoutExpired:
        if pid > 0:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
            try:
                os.waitpid(pid, 0)
            except OSError:
                pass
            pid = -1
        raise
    finally:
        if sel is not None:
            try:
                sel.close()
            except Exception:
                pass
        for fd in list(open_fds):
            _close_fd(fd)
        if pid > 0:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
            try:
                os.waitpid(pid, 0)
            except OSError:
                pass


def spawn_run(
    argv: Sequence[str | os.PathLike[str]],
    *,
    timeout: float = 5.0,
    input_bytes: bytes | None = None,
    check: bool = False,
    env: Mapping[str, str] | None = None,
    text: bool = False,
) -> subprocess.CompletedProcess[Any]:
    """Run *argv* fork-free on POSIX/macOS without ``MallocStackLogging`` noise.

    Delegates to ``claude_swap.spawn.run`` when available and neither custom
    ``input_bytes`` nor ``env`` is required; otherwise uses stdlib
    :func:`os.posix_spawn` (falling back to :func:`subprocess.run` on platforms
    without ``posix_spawn``). Always returns a :class:`subprocess.CompletedProcess`
    whose ``stdout``/``stderr`` are ``bytes`` (or ``str`` when ``text=True``).
    """
    cmd = [os.fspath(part) for part in argv]
    clean_env = _clean_spawn_env(env)
    has_malloc_debug = any(v in os.environ for v in _MALLOC_DEBUG_ENV_VARS)

    # Delegate to claude_swap.spawn.run when installed and compatible.
    if input_bytes is None and env is None and not has_malloc_debug:
        try:
            from claude_swap import spawn as _cs_spawn  # type: ignore[import-not-found]
        except Exception:
            _cs_spawn = None
        cs_run = getattr(_cs_spawn, "run", None) if _cs_spawn is not None else None
        if callable(cs_run):
            try:
                res = cs_run(
                    cmd,
                    capture_output=True,
                    stdin=subprocess.DEVNULL,
                    timeout=timeout,
                    check=check,
                )
                out_raw = getattr(res, "stdout", b"")
                err_raw = getattr(res, "stderr", b"")
                if text:
                    out_val: Any = (
                        out_raw.decode("utf-8", errors="replace")
                        if isinstance(out_raw, (bytes, bytearray))
                        else str(out_raw or "")
                    )
                    err_val: Any = (
                        err_raw.decode("utf-8", errors="replace")
                        if isinstance(err_raw, (bytes, bytearray))
                        else str(err_raw or "")
                    )
                else:
                    out_val = (
                        bytes(out_raw)
                        if isinstance(out_raw, (bytes, bytearray))
                        else str(out_raw or "").encode("utf-8", errors="replace")
                    )
                    err_val = (
                        bytes(err_raw)
                        if isinstance(err_raw, (bytes, bytearray))
                        else str(err_raw or "").encode("utf-8", errors="replace")
                    )
                return subprocess.CompletedProcess(
                    cmd,
                    int(getattr(res, "returncode", 0)),
                    out_val,
                    err_val,
                )
            except (subprocess.TimeoutExpired, subprocess.CalledProcessError, FileNotFoundError):
                raise
            except TypeError:
                # Signature mismatch across claude-swap versions: fall through cleanly.
                pass

    if hasattr(os, "posix_spawn") and sys.platform != "win32":
        proc = _posix_spawn_run(
            cmd,
            timeout=timeout,
            input_bytes=input_bytes,
            env=clean_env,
        )
    else:
        proc = subprocess.run(
            cmd,
            input=input_bytes,
            capture_output=True,
            timeout=timeout,
            env=clean_env,
            check=False,
        )

    if text:
        out_s = (
            proc.stdout.decode("utf-8", errors="replace")
            if isinstance(proc.stdout, (bytes, bytearray))
            else str(proc.stdout or "")
        )
        err_s = (
            proc.stderr.decode("utf-8", errors="replace")
            if isinstance(proc.stderr, (bytes, bytearray))
            else str(proc.stderr or "")
        )
        final: subprocess.CompletedProcess[Any] = subprocess.CompletedProcess(
            cmd, proc.returncode, out_s, err_s
        )
    else:
        final = proc

    if check and final.returncode != 0:
        raise subprocess.CalledProcessError(
            final.returncode, cmd, output=final.stdout, stderr=final.stderr
        )
    return final
