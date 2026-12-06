"""Antigravity & Gemini Models Availability provider (stdlib-only, privacy-first).

Collects honest, live & catalog availability for Google Antigravity and Gemini
models using **documented, sanctioned paths only**:

1. Local Antigravity installations (``Info.plist`` of Antigravity App & IDE),
   non-secret fields of ``~/.gemini/config/config.json`` and
   ``~/.gemini/antigravity-cli/settings.json``, and aggregate ``COUNT(*)``
   queries over read-only ``~/.gemini/antigravity/conversation_summaries.db``.
2. Public zero-auth Google Cloud Service Health JSON feed
   (``https://status.cloud.google.com/incidents.json``) filtered to Vertex
   Gemini API / Gemini incidents.
3. Optional Antigravity CLI (``agy --version``, ``agy models``) when installed,
   plus an optional scrubbed ``statusLine`` JSON bridge
   (:data:`~cc_usage_widget.contracts.ANTIGRAVITY_STATUSLINE_PATH`) carrying
   live quota buckets and reset timestamps.
4. Optional Gemini Developer API live model probe
   (``GET <base>/v1beta/models?pageSize=100`` with ``x-goog-api-key`` header,
   never in the URL query string) when ``GEMINI_API_KEY`` / ``GOOGLE_API_KEY``
   or a strictly ``0o600`` :data:`~cc_usage_widget.contracts.GEMINI_API_KEY_PATH`
   is configured.

Privacy & compliance invariants
-------------------------------
* NEVER probes undocumented local/host ports or private IPC.
* NEVER bypasses access controls or reads group/world-readable key files.
* NEVER logs, caches, or emits raw API keys, tokens, emails, workspace paths,
  conversation titles, transcript paths, or ``MODEL_PLACEHOLDER_*`` identifiers.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import os
import plistlib
import re
import shlex
import shutil
import sqlite3
import stat
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from .contracts import (
    ANTIGRAVITY_SNAPSHOT_PATH,
    ANTIGRAVITY_STATUSLINE_PATH,
    GEMINI_API_KEY_PATH,
    spawn_run,
)

__all__ = [
    # constants
    "DEFAULT_GEMINI_BASE_URL",
    "GCP_INCIDENTS_URL",
    "OFFICIAL_MODELS",
    "VALID_FAMILIES",
    "VALID_PROVIDERS",
    "VALID_STATUSES",
    "VALID_PROBE_MODES",
    "VALID_HEALTH_STATUSES",
    # transport shape
    "HttpResponse",
    # frozen data contracts
    "AntigravityModelRow",
    "AntigravityQuotaBucket",
    "AntigravityServiceHealth",
    "AntigravityLocalActivity",
    "AntigravitySnapshot",
    # pure parsers & resolvers
    "normalize_plan_tier",
    "parse_gemini_models_payload",
    "parse_agy_models_output",
    "scrub_statusline_payload",
    "parse_statusline_payload",
    "parse_gcp_incidents_payload",
    "resolve_model_matrix",
    "snapshot_to_dict",
    "snapshot_from_dict",
    # key & statusline helpers
    "save_gemini_api_key",
    "clear_gemini_api_key",
    "gemini_api_key_status",
    "statusline_hook_snippet",
    "ingest_statusline_json",
    # collector & monitor
    "collect_antigravity_snapshot",
    "AntigravityMonitor",
]

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

DEFAULT_GEMINI_BASE_URL: Final[str] = "https://generativelanguage.googleapis.com"
GCP_INCIDENTS_URL: Final[str] = "https://status.cloud.google.com/incidents.json"

DEFAULT_APP_PLIST: Final[Path] = Path("/Applications/Antigravity.app/Contents/Info.plist")
DEFAULT_IDE_PLIST: Final[Path] = Path("/Applications/Antigravity IDE.app/Contents/Info.plist")
DEFAULT_GEMINI_CONFIG_PATH: Final[Path] = Path.home() / ".gemini" / "config" / "config.json"
DEFAULT_CLI_SETTINGS_PATH: Final[Path] = Path.home() / ".gemini" / "antigravity-cli" / "settings.json"
DEFAULT_SUMMARIES_DB_PATH: Final[Path] = Path.home() / ".gemini" / "antigravity" / "conversation_summaries.db"

FILE_MODE: Final[int] = 0o600
HTTP_TIMEOUT_SECONDS: Final[float] = 6.0
CLI_TIMEOUT_SECONDS: Final[float] = 5.0
QUOTA_WARN_PCT: Final[float] = 85.0
QUOTA_CAP_PCT: Final[float] = 100.0

VALID_FAMILIES: Final[tuple[str, ...]] = ("gemini-4", "gemini-3", "partner")
VALID_PROVIDERS: Final[tuple[str, ...]] = ("google", "anthropic", "openai")
VALID_STATUSES: Final[tuple[str, ...]] = (
    "ready",
    "warn",
    "capped",
    "degraded",
    "plan_ok",
    "sunset_today",
    "retired",
    "locked",
    "unavailable",
)
VALID_PROBE_MODES: Final[tuple[str, ...]] = (
    "live_api+cli",
    "live_api",
    "cli_live",
    "statusline",
    "local_catalog",
    "disabled",
)
VALID_HEALTH_STATUSES: Final[tuple[str, ...]] = (
    "operational",
    "degraded",
    "outage",
    "unknown",
)
VALID_PLANS: Final[tuple[str, ...]] = ("auto", "free", "pro", "ultra", "enterprise")

_PLACEHOLDER_RE: Final[re.Pattern[str]] = re.compile(
    r"\bMODEL_PLACEHOLDER_[A-Za-z0-9_]+\b", re.IGNORECASE
)
_EMAIL_RE: Final[re.Pattern[str]] = re.compile(r"[^\s@<>\"']+@[^\s@<>\"']+\.[^\s@<>\"']+")
_API_KEY_RE: Final[re.Pattern[str]] = re.compile(r"\bAIza[0-9A-Za-z_\-]{20,}\b")
_BEARER_RE: Final[re.Pattern[str]] = re.compile(r"\bBearer\s+\S+", re.IGNORECASE)
_URL_RE: Final[re.Pattern[str]] = re.compile(r"https?://\S+", re.IGNORECASE)
_EFFORT_SUFFIX_RE: Final[re.Pattern[str]] = re.compile(
    r"^(?P<base>.+)-(?P<effort>low|medium|high|xhigh|max)$", re.IGNORECASE
)
_MODEL_ID_TOKEN_RE: Final[re.Pattern[str]] = re.compile(
    r"\b((?:gemini|claude|gpt)-[a-z0-9][a-z0-9._-]{1,64})\b", re.IGNORECASE
)
_SENSITIVE_KEYS: Final[frozenset[str]] = frozenset(
    {
        "email",
        "user_email",
        "cwd",
        "workspace",
        "current_dir",
        "project_dir",
        "conversation_title",
        "title",
        "transcript_path",
        "api_key",
        "apikey",
        "token",
        "access_token",
        "refresh_token",
        "id_token",
        "authorization",
        "cookie",
        "secret",
        "password",
        "session_id",
        "conversation_id",
    }
)
_GEMINI_INCIDENT_MARKERS: Final[tuple[str, ...]] = (
    "vertex gemini",
    "gemini api",
    "gemini",
    "generative language",
    "ai studio",
)

# ---------------------------------------------------------------------------
# Authoritative 2026 Antigravity & Gemini Model Catalog
# (from antigravity.google/docs/models.md & ai.google.dev/gemini-api/docs/models)
# ---------------------------------------------------------------------------

OFFICIAL_MODELS: Final[tuple[dict[str, Any], ...]] = (
    {
        "model_id": "gemini-4-neon",
        "display_name": "Gemini 4 Neon",
        "family": "gemini-4",
        "provider": "google",
        "tier_badge": "Pro+",
        "context_tokens": 1_048_576,
        "output_tokens": 65_536,
        "thinking_levels": ("low", "medium", "high", "xhigh"),
        "plans": ("pro", "ultra", "enterprise"),
        "deprecation_date": None,
        "quota_group": "gemini",
    },
    {
        "model_id": "gemini-4-carbon",
        "display_name": "Gemini 4 Carbon",
        "family": "gemini-4",
        "provider": "google",
        "tier_badge": "Pro+",
        "context_tokens": 1_048_576,
        "output_tokens": 65_536,
        "thinking_levels": ("low", "medium", "high"),
        "plans": ("pro", "ultra", "enterprise"),
        "deprecation_date": None,
        "quota_group": "gemini",
    },
    {
        "model_id": "gemini-4-hydrogen",
        "display_name": "Gemini 4 Hydrogen",
        "family": "gemini-4",
        "provider": "google",
        "tier_badge": "All",
        "context_tokens": 1_048_576,
        "output_tokens": 65_536,
        "thinking_levels": ("low", "medium", "high", "xhigh"),
        "plans": ("free", "pro", "ultra", "enterprise"),
        "deprecation_date": None,
        "quota_group": "gemini",
    },
    {
        "model_id": "gemini-4-argon",
        "display_name": "Gemini 4 Argon",
        "family": "gemini-4",
        "provider": "google",
        "tier_badge": "Pro+",
        "context_tokens": 1_048_576,
        "output_tokens": 65_536,
        "thinking_levels": ("low", "medium", "high"),
        "plans": ("pro", "ultra", "enterprise"),
        "deprecation_date": "2026-11-30",
        "quota_group": "gemini",
    },
    {
        "model_id": "gemini-pro-orchestrator",
        "display_name": "Orchestrator",
        "family": "gemini-4",
        "provider": "google",
        "tier_badge": "Pro+",
        "context_tokens": 1_048_576,
        "output_tokens": 65_536,
        "thinking_levels": (),
        "plans": ("pro", "ultra", "enterprise"),
        "deprecation_date": None,
        "quota_group": "gemini",
    },
    {
        "model_id": "gemini-3.8-flash",
        "display_name": "Gemini 3.8 Flash",
        "family": "gemini-3",
        "provider": "google",
        "tier_badge": "All",
        "context_tokens": 1_048_576,
        "output_tokens": 65_536,
        "thinking_levels": ("low", "medium", "high"),
        "plans": ("free", "pro", "ultra", "enterprise"),
        "deprecation_date": "2026-11-30",
        "quota_group": "gemini",
    },
    {
        "model_id": "gemini-3.6-flash",
        "display_name": "Gemini 3.6 Flash",
        "family": "gemini-3",
        "provider": "google",
        "tier_badge": "Ent",
        "context_tokens": 1_048_576,
        "output_tokens": 65_536,
        "thinking_levels": ("low", "medium", "high"),
        "plans": ("enterprise",),
        "deprecation_date": None,
        "quota_group": "gemini",
    },
    {
        "model_id": "gemini-3.5-flash-lite",
        "display_name": "Gemini 3.5 Flash-Lite",
        "family": "gemini-3",
        "provider": "google",
        "tier_badge": "API",
        "context_tokens": 1_048_576,
        "output_tokens": 65_536,
        "thinking_levels": (),
        "plans": ("pro", "ultra", "enterprise"),
        "deprecation_date": None,
        "quota_group": "gemini",
    },
    {
        "model_id": "gemini-3.1-pro-preview",
        "display_name": "Gemini 3.1 Pro",
        "family": "gemini-3",
        "provider": "google",
        "tier_badge": "Ent",
        "context_tokens": 1_048_576,
        "output_tokens": 65_536,
        "thinking_levels": ("low", "medium", "high"),
        "plans": ("enterprise",),
        "deprecation_date": None,
        "quota_group": "gemini",
    },
    {
        "model_id": "gemini-3.8-live",
        "display_name": "Gemini 3.8 Live",
        "family": "gemini-3",
        "provider": "google",
        "tier_badge": "API",
        "context_tokens": 1_048_576,
        "output_tokens": 65_536,
        "thinking_levels": (),
        "plans": ("pro", "ultra", "enterprise"),
        "deprecation_date": None,
        "quota_group": "gemini",
    },
    {
        "model_id": "claude-opus-5-5",
        "display_name": "Claude Opus 5.5",
        "family": "partner",
        "provider": "anthropic",
        "tier_badge": "Pro+",
        "context_tokens": 200_000,
        "output_tokens": 64_000,
        "thinking_levels": ("low", "medium", "high", "max"),
        "plans": ("pro", "ultra", "enterprise"),
        "deprecation_date": None,
        "quota_group": "claude",
    },
    {
        "model_id": "claude-sonnet-5-5",
        "display_name": "Claude Sonnet 5.5",
        "family": "partner",
        "provider": "anthropic",
        "tier_badge": "Pro+",
        "context_tokens": 200_000,
        "output_tokens": 64_000,
        "thinking_levels": ("low", "medium", "high", "max"),
        "plans": ("pro", "ultra", "enterprise"),
        "deprecation_date": None,
        "quota_group": "claude",
    },
)

_OFFICIAL_BY_ID: Final[dict[str, dict[str, Any]]] = {
    item["model_id"]: item for item in OFFICIAL_MODELS
}


# ---------------------------------------------------------------------------
# Frozen data contracts
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class HttpResponse:
    """Minimal HTTP response shape for injectable transports and unit tests."""

    status: int
    headers: Mapping[str, str]
    body: bytes


@dataclass(frozen=True, slots=True)
class AntigravityModelRow:
    """One row in the Antigravity & Gemini Models Availability matrix."""

    model_id: str
    display_name: str
    family: str
    provider: str
    status: str
    status_label: str
    tier_badge: str
    context_tokens: int | None
    output_tokens: int | None
    thinking_levels: tuple[str, ...]
    plans: tuple[str, ...]
    deprecation_date: str | None
    live_verified: bool
    quota_bucket: str | None
    used_pct: float | None
    resets_at_epoch: float | None


@dataclass(frozen=True, slots=True)
class AntigravityQuotaBucket:
    """One live quota bucket reported via Antigravity CLI ``statusLine``."""

    bucket_id: str
    label: str
    remaining_fraction: float | None
    used_pct: float | None
    remaining_amount: float | None
    resets_at_epoch: float | None
    reset_label: str
    disabled: bool = False


@dataclass(frozen=True, slots=True)
class AntigravityServiceHealth:
    """Public Google Cloud Service Health verdict for Gemini / Vertex Gemini API."""

    status: str
    active_incidents: int = 0
    headline: str = ""
    checked_at: float = 0.0


@dataclass(frozen=True, slots=True)
class AntigravityLocalActivity:
    """Non-secret local Antigravity installation & aggregate activity summary."""

    app_installed: bool = False
    app_version: str = ""
    ide_installed: bool = False
    ide_version: str = ""
    cli_installed: bool = False
    cli_version: str = ""
    total_conversations: int = 0
    running_conversations: int = 0
    active_24h: int = 0
    active_7d: int = 0
    configured_model: str = ""
    model_provider: str = ""
    use_g1_credits: bool | None = None
    plugin_count: int = 0
    conversations_read: bool = False
    """Whether the conversation database was read this pass. ``False`` when it was missing or
    could not be read: the four counts above are then zeros that were NOT read, and a surface
    draws them as unknown (SPEC-CAPACITY 17.2: a zero is drawn only when it was read)."""


@dataclass(frozen=True, slots=True)
class AntigravitySnapshot:
    """Immutable snapshot handed from the background worker to UI/CLI/dashboard."""

    generated_at: float
    probe_mode: str
    plan_tier: str
    api_key_configured: bool
    api_http_status: int | None
    api_latency_ms: float | None
    api_error: str
    service_health: AntigravityServiceHealth
    activity: AntigravityLocalActivity
    quota_buckets: tuple[AntigravityQuotaBucket, ...]
    models: tuple[AntigravityModelRow, ...]
    notes: tuple[str, ...]


# ---------------------------------------------------------------------------
# Pure sanitization & time helpers
# ---------------------------------------------------------------------------


def _sanitize_text(value: Any, *, max_len: int = 120, strip_urls: bool = False) -> str:
    if not isinstance(value, str):
        return ""
    text = value.strip()
    if not text:
        return ""
    if _PLACEHOLDER_RE.fullmatch(text):
        return ""
    text = _PLACEHOLDER_RE.sub("", text)
    text = _EMAIL_RE.sub("", text)
    text = _API_KEY_RE.sub("", text)
    text = _BEARER_RE.sub("", text)
    if strip_urls:
        text = _URL_RE.sub("", text)
    text = " ".join(text.split())
    if len(text) > max_len:
        text = text[: max(1, max_len - 1)].rstrip() + "…"
    return text


def _safe_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        val = float(value)
        return val if math.isfinite(val) else None
    if isinstance(value, str):
        try:
            val = float(value.strip())
            return val if math.isfinite(val) else None
        except ValueError:
            return None
    return None


def _safe_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return int(value)
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return None
    return None


def _parse_iso_epoch(raw: Any) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        val = float(raw)
        return val if math.isfinite(val) and val > 0.0 else None
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    try:
        ep = parsed.timestamp()
        return ep if math.isfinite(ep) and ep > 0.0 else None
    except (OSError, OverflowError, ValueError):
        return None


def _format_reset_label(epoch: float | None, *, now: float | None = None) -> str:
    if epoch is None or not math.isfinite(epoch) or epoch <= 0.0:
        return ""
    moment = time.time() if now is None else float(now)
    try:
        target_dt = dt.datetime.fromtimestamp(epoch)
        base_dt = dt.datetime.fromtimestamp(moment)
    except (OSError, OverflowError, ValueError):
        return ""
    day_diff = (target_dt.date() - base_dt.date()).days
    hm = target_dt.strftime("%H:%M")
    if day_diff == 0:
        return hm
    if day_diff == 1:
        return f"Tom {hm}"
    if 1 < day_diff < 7:
        wk = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")[target_dt.weekday()]
        return f"{wk} {hm}"
    months = ("", "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
    return f"{months[target_dt.month]} {target_dt.day} {hm}"


def normalize_plan_tier(raw: Any, *, allow_empty: bool = False) -> str:
    """Normalize any Antigravity plan string onto ``auto|free|pro|ultra|enterprise``."""
    if not isinstance(raw, str):
        return "" if allow_empty else "auto"
    low = raw.strip().lower()
    if not low:
        return "" if allow_empty else "auto"
    if "ultra" in low:
        return "ultra"
    if "enterprise" in low or "business" in low or "gcp" in low or "vertex" in low:
        return "enterprise"
    if "pro" in low:
        return "pro"
    if "free" in low or "plus" in low or "individual" in low:
        return "free"
    if low == "auto":
        return "auto"
    return "" if allow_empty else "auto"


def _human_model_name(model_id: str) -> str:
    if model_id in _OFFICIAL_BY_ID:
        return str(_OFFICIAL_BY_ID[model_id]["display_name"])
    parts = re.split(r"[-_]+", model_id.strip())
    titled: list[str] = []
    for p in parts:
        low = p.lower()
        if low in ("tts", "api", "oss"):
            titled.append(low.upper())
        elif low == "pro":
            titled.append("Pro")
        elif low == "flash":
            titled.append("Flash")
        elif low == "lite":
            titled.append("Lite")
        elif low == "preview":
            continue
        else:
            titled.append(p.capitalize())
    return " ".join(titled) or model_id


def _infer_family_provider(model_id: str) -> tuple[str, str, str]:
    """Return ``(family, provider, quota_group)`` for an arbitrary model ID."""
    low = model_id.lower()
    if low in _OFFICIAL_BY_ID:
        spec = _OFFICIAL_BY_ID[low]
        return spec["family"], spec["provider"], spec["quota_group"]
    if low.startswith("claude-"):
        return "partner", "anthropic", "claude"
    if low.startswith("gpt-"):
        return "partner", "openai", "claude"
    if low.startswith("gemini-4") or "orchestrator" in low:
        return "gemini-4", "google", "gemini"
    return "gemini-3", "google", "gemini"


def _human_bucket_label(bucket_id: str) -> str:
    low = bucket_id.strip().lower()
    known = {
        "gemini-weekly": "Gemini 7d",
        "gemini-7d": "Gemini 7d",
        "gemini-5h": "Gemini 5h",
        "gemini-five-hour": "Gemini 5h",
        "gemini-pro-weekly": "Gemini Pro 7d",
        "gemini-pro-5h": "Gemini Pro 5h",
        "gemini-flash-weekly": "Gemini Flash 7d",
        "gemini-flash-5h": "Gemini Flash 5h",
        "claude-weekly": "Claude 7d",
        "claude-5h": "Claude 5h",
        "partner-weekly": "Partner 7d",
        "ai-credits": "AI Credits",
        "g1-credits": "AI Credits",
    }
    if low in known:
        return known[low]
    words = [w for w in re.split(r"[-_]+", low) if w]
    mapped: list[str] = []
    for w in words:
        if w == "weekly":
            mapped.append("7d")
        elif w == "ai":
            mapped.append("AI")
        elif w in ("5h", "7d"):
            mapped.append(w)
        else:
            mapped.append(w.capitalize())
    return " ".join(mapped) or "Gemini"


# ---------------------------------------------------------------------------
# Pure zero-I/O parsers & matrix resolver
# ---------------------------------------------------------------------------


def parse_gemini_models_payload(data: Any) -> dict[str, dict[str, Any]]:
    """Parse a Gemini Developer API ``GET /v1beta/models`` payload.

    Returns a mapping ``{model_id: metadata_dict}`` containing generative
    Gemini models only (excluding embedding/AQA-only endpoints and any
    ``MODEL_PLACEHOLDER_*`` entries). Never raises on malformed input.
    """
    if isinstance(data, (bytes, bytearray)):
        try:
            data = json.loads(data.decode("utf-8", errors="replace"))
        except Exception:
            return {}
    elif isinstance(data, str):
        try:
            data = json.loads(data)
        except Exception:
            return {}

    if not isinstance(data, Mapping):
        return {}
    raw_models = data.get("models")
    if not isinstance(raw_models, list):
        return {}

    out: dict[str, dict[str, Any]] = {}
    for entry in raw_models:
        if not isinstance(entry, Mapping):
            continue
        raw_name = str(entry.get("name") or "").strip()
        stripped = raw_name[7:] if raw_name.startswith("models/") else raw_name
        base_raw = str(entry.get("baseModelId") or "").strip()
        if base_raw.startswith("models/"):
            base_raw = base_raw[7:]
        model_id = (base_raw or stripped).strip().lower()
        if not model_id or _PLACEHOLDER_RE.search(model_id):
            continue
        if not model_id.startswith("gemini-"):
            continue

        methods_raw = entry.get("supportedGenerationMethods")
        methods: tuple[str, ...] = (
            tuple(str(m).strip() for m in methods_raw if isinstance(m, str) and m.strip())
            if isinstance(methods_raw, list)
            else ()
        )
        # Keep models that support generateContent / bidiGenerateContent (or omit methods).
        if methods and not any(
            m in ("generateContent", "bidiGenerateContent", "streamGenerateContent")
            for m in methods
        ):
            continue

        in_lim = _safe_int(entry.get("inputTokenLimit"))
        out_lim = _safe_int(entry.get("outputTokenLimit"))
        disp = _sanitize_text(entry.get("displayName"), max_len=64, strip_urls=True)

        existing = out.get(model_id)
        if existing is not None:
            merged_methods = tuple(dict.fromkeys((*existing["supported_methods"], *methods)))
            existing["supported_methods"] = merged_methods
            if in_lim and (not existing["input_token_limit"] or in_lim > existing["input_token_limit"]):
                existing["input_token_limit"] = in_lim
            if out_lim and (not existing["output_token_limit"] or out_lim > existing["output_token_limit"]):
                existing["output_token_limit"] = out_lim
            if disp and not existing["display_name"]:
                existing["display_name"] = disp
            continue

        out[model_id] = {
            "model_id": model_id,
            "display_name": disp or _human_model_name(model_id),
            "input_token_limit": in_lim,
            "output_token_limit": out_lim,
            "supported_methods": methods,
        }
    return out


def parse_agy_models_output(text: Any) -> tuple[str, ...]:
    """Parse ``agy models`` stdout into deduplicated canonical model IDs.

    Accepts JSON arrays/objects, Markdown/ASCII tables, bullet lists, or plain
    lines. Collapses effort-suffixed variants (e.g. ``gemini-4-neon-xhigh`` ->
    ``gemini-4-neon``) and drops ``MODEL_PLACEHOLDER_*`` tokens.
    """
    if isinstance(text, (bytes, bytearray)):
        text = text.decode("utf-8", errors="replace")
    if not isinstance(text, str):
        return ()
    stripped = text.strip()
    if not stripped:
        return ()

    candidates: list[str] = []

    def _add_candidate(raw_id: str) -> None:
        tok = raw_id.strip().strip("`'\",").lower()
        if not tok or _PLACEHOLDER_RE.search(tok) or "@" in tok:
            return
        if tok.startswith("models/"):
            tok = tok[7:]
        m_eff = _EFFORT_SUFFIX_RE.match(tok)
        if m_eff is not None:
            base = m_eff.group("base")
            if base in _OFFICIAL_BY_ID or base.startswith(("gemini-", "claude-", "gpt-")):
                tok = base
        candidates.append(tok)

    # 1. Try JSON shape first (if future `agy models --json` or JSON stdout is returned).
    if stripped[0] in "[{":
        try:
            parsed = json.loads(stripped)
            items: list[Any] = []
            if isinstance(parsed, list):
                items = parsed
            elif isinstance(parsed, Mapping):
                raw_list = parsed.get("models")
                if isinstance(raw_list, list):
                    items = raw_list
            for item in items:
                if isinstance(item, str):
                    _add_candidate(item)
                elif isinstance(item, Mapping):
                    mid = item.get("id") or item.get("model_id") or item.get("name")
                    if isinstance(mid, str):
                        _add_candidate(mid)
            if candidates:
                return tuple(dict.fromkeys(candidates))
        except Exception:
            pass

    # 2. Line-oriented text / table / bullet output.
    for raw_line in stripped.splitlines():
        line = _PLACEHOLDER_RE.sub("", raw_line).strip()
        if not line or line.startswith(("#", "---", "===", "+--")):
            continue
        matches = _MODEL_ID_TOKEN_RE.findall(line)
        if matches:
            for m in matches:
                _add_candidate(m)
            continue
        if "orchestrator" in line.lower():
            _add_candidate("gemini-pro-orchestrator")

    return tuple(dict.fromkeys(candidates))


def _scrub_value(value: Any, *, depth: int = 0) -> Any:
    if depth > 6:
        return None
    if isinstance(value, Mapping):
        cleaned: dict[str, Any] = {}
        for raw_k, raw_v in value.items():
            k = str(raw_k).strip()
            if not k or k.lower() in _SENSITIVE_KEYS:
                continue
            low_k = k.lower()
            if any(
                bad in low_k
                for bad in ("email", "token", "secret", "password", "cookie", "auth", "api_key", "apikey")
            ):
                continue
            val = _scrub_value(raw_v, depth=depth + 1)
            if val is not None:
                cleaned[k] = val
        return cleaned
    if isinstance(value, list):
        out_list = []
        for item in value[:64]:
            v = _scrub_value(item, depth=depth + 1)
            if v is not None:
                out_list.append(v)
        return out_list
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, float)):
        return value if math.isfinite(float(value)) else None
    if isinstance(value, str):
        # Drop any raw email, API key, bearer token, or placeholder model token.
        if _PLACEHOLDER_RE.fullmatch(value.strip()):
            return ""
        san = _sanitize_text(value, max_len=160)
        return san
    return None


def scrub_statusline_payload(raw: Any) -> dict[str, Any]:
    """Strip PII, paths, titles, credentials, and ``MODEL_PLACEHOLDER_*`` from
    an Antigravity CLI ``statusLine`` JSON payload.

    Returns a clean dict safe to persist to ``0o600``
    :data:`~cc_usage_widget.contracts.ANTIGRAVITY_STATUSLINE_PATH`.
    """
    if isinstance(raw, (bytes, bytearray)):
        try:
            raw = json.loads(raw.decode("utf-8", errors="replace"))
        except Exception:
            return {}
    elif isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            return {}
    if not isinstance(raw, Mapping):
        return {}

    cleaned = _scrub_value(raw)
    if not isinstance(cleaned, dict):
        return {}

    # Belt-and-suspenders: keep only known non-secret telemetry keys at top level.
    allowed_top = {
        "model",
        "version",
        "context_window",
        "exceeds_200k_tokens",
        "product",
        "quota",
        "agent_state",
        "cycle_mode",
        "sandbox",
        "artifact_count",
        "plan_tier",
        "task_count",
        "cost",
        "updated_at",
        "timestamp",
    }
    return {k: v for k, v in cleaned.items() if k in allowed_top}


def parse_statusline_payload(
    data: Any,
    *,
    now: float | None = None,
) -> tuple[str, str, tuple[AntigravityQuotaBucket, ...]]:
    """Parse a (raw or scrubbed) Antigravity CLI ``statusLine`` JSON payload.

    Returns ``(plan_tier, configured_model, quota_buckets)``. Always scrubs
    *data* first so untrusted payloads can never leak emails/paths/tokens.
    """
    moment = time.time() if now is None else float(now)
    clean = scrub_statusline_payload(data)
    if not clean:
        return "", "", ()

    plan_tier = normalize_plan_tier(clean.get("plan_tier"), allow_empty=True)

    configured_model = ""
    raw_model = clean.get("model")
    if isinstance(raw_model, Mapping):
        disp = _sanitize_text(raw_model.get("display_name") or raw_model.get("id"), max_len=64)
        configured_model = disp
    elif isinstance(raw_model, str):
        configured_model = _sanitize_text(raw_model, max_len=64)

    buckets: list[AntigravityQuotaBucket] = []
    raw_quota = clean.get("quota")
    if isinstance(raw_quota, Mapping):
        for raw_bid, raw_entry in sorted(raw_quota.items()):
            bid = _sanitize_text(str(raw_bid), max_len=48)
            if not bid or not isinstance(raw_entry, Mapping):
                continue
            rem_frac = _safe_float(raw_entry.get("remaining_fraction"))
            if rem_frac is not None:
                rem_frac = max(0.0, min(1.0, rem_frac))
            used_pct = _safe_float(raw_entry.get("used_percentage"))
            if used_pct is None:
                used_pct = _safe_float(raw_entry.get("used_pct"))
            if used_pct is None and rem_frac is not None:
                used_pct = round((1.0 - rem_frac) * 100.0, 2)
            elif used_pct is not None:
                used_pct = round(max(0.0, min(100.0, used_pct)), 2)

            rem_amt = _safe_float(raw_entry.get("remaining_amount"))
            anchor = _safe_float(clean.get("updated_at"))
            if anchor is None or anchor <= 0.0:
                anchor = moment
            reset_ep = _parse_iso_epoch(raw_entry.get("reset_time"))
            if reset_ep is None:
                reset_secs = _safe_float(raw_entry.get("reset_in_seconds"))
                if reset_secs is not None and reset_secs > 0.0:
                    reset_ep = anchor + reset_secs
            disabled = bool(raw_entry.get("disabled", False))
            if reset_ep is not None and reset_ep <= moment:
                # Bucket's reset window has already passed: clear stale cap/usage
                # so an unrefreshed statusline.json cannot stay stuck at Capped forever.
                disabled = False
                used_pct = 0.0
                rem_frac = 1.0
                reset_lbl = ""
            else:
                reset_lbl = _format_reset_label(reset_ep, now=moment) if reset_ep is not None else ""
            buckets.append(
                AntigravityQuotaBucket(
                    bucket_id=bid,
                    label=_human_bucket_label(bid),
                    remaining_fraction=rem_frac,
                    used_pct=used_pct,
                    remaining_amount=rem_amt,
                    resets_at_epoch=reset_ep,
                    reset_label=reset_lbl,
                    disabled=disabled,
                )
            )
    return plan_tier, configured_model, tuple(buckets)


def parse_gcp_incidents_payload(
    data: Any,
    *,
    now: float | None = None,
) -> AntigravityServiceHealth:
    """Parse ``https://status.cloud.google.com/incidents.json`` for Gemini/Vertex."""
    moment = time.time() if now is None else float(now)
    if isinstance(data, (bytes, bytearray)):
        try:
            data = json.loads(data.decode("utf-8", errors="replace"))
        except Exception:
            return AntigravityServiceHealth("unknown", 0, "", moment)
    elif isinstance(data, str):
        try:
            data = json.loads(data)
        except Exception:
            return AntigravityServiceHealth("unknown", 0, "", moment)

    if not isinstance(data, list):
        return AntigravityServiceHealth("unknown", 0, "", moment)

    active_gemini: list[Mapping[str, Any]] = []
    for inc in data:
        if not isinstance(inc, Mapping):
            continue
        # Active iff `end` is absent or empty.
        end_val = inc.get("end")
        if isinstance(end_val, str) and end_val.strip():
            continue
        if end_val not in (None, ""):
            continue

        titles: list[str] = []
        svc = inc.get("service_name")
        if isinstance(svc, str):
            titles.append(svc.lower())
        prods = inc.get("affected_products")
        if isinstance(prods, list):
            for p in prods:
                if isinstance(p, Mapping) and isinstance(p.get("title"), str):
                    titles.append(p["title"].lower())
        joined = " ".join(titles)
        if any(marker in joined for marker in _GEMINI_INCIDENT_MARKERS):
            active_gemini.append(inc)

    if not active_gemini:
        return AntigravityServiceHealth(
            status="operational",
            active_incidents=0,
            headline="Vertex Gemini API operational",
            checked_at=moment,
        )

    is_outage = any(
        str(inc.get("status_impact") or "").upper() == "SERVICE_OUTAGE"
        or str(inc.get("severity") or "").lower() == "high"
        for inc in active_gemini
    )
    first = active_gemini[0]
    raw_desc = first.get("external_desc")
    if not raw_desc:
        mru = first.get("most_recent_update")
        if isinstance(mru, Mapping):
            raw_desc = mru.get("text")
    headline = _sanitize_text(raw_desc, max_len=96, strip_urls=True) or (
        "Vertex Gemini API service outage" if is_outage else "Vertex Gemini API degraded"
    )
    return AntigravityServiceHealth(
        status="outage" if is_outage else "degraded",
        active_incidents=len(active_gemini),
        headline=headline,
        checked_at=moment,
    )


def _bucket_is_expired(bucket: AntigravityQuotaBucket, now: float) -> bool:
    return bucket.resets_at_epoch is not None and bucket.resets_at_epoch <= now


def _match_quota_bucket(
    quota_group: str,
    buckets: Sequence[AntigravityQuotaBucket],
    *,
    now: float | None = None,
) -> AntigravityQuotaBucket | None:
    """Pick the most constraining live quota bucket for *quota_group* (``gemini``|``claude``)."""
    matched: list[AntigravityQuotaBucket] = []
    for b in buckets:
        low = b.bucket_id.lower()
        if "credit" in low:
            continue
        if quota_group == "gemini" and ("gemini" in low or low in ("weekly", "5h", "five-hour")):
            matched.append(b)
        elif quota_group == "claude" and ("claude" in low or "partner" in low or "third-party" in low):
            matched.append(b)
    if not matched:
        return None
    def _rank(b: AntigravityQuotaBucket) -> tuple[int, float, int]:
        if now is not None and _bucket_is_expired(b, now):
            return (0, 0.0, 0)
        return (
            1 if b.disabled else 0,
            b.used_pct if b.used_pct is not None else -1.0,
            1 if ("5h" in b.bucket_id.lower() or "five" in b.bucket_id.lower()) else 0,
        )
    return max(matched, key=_rank)


def _parse_iso_date(raw: str | None) -> dt.date | None:
    if not raw or not isinstance(raw, str):
        return None
    try:
        return dt.date.fromisoformat(raw.strip()[:10])
    except ValueError:
        return None


def resolve_model_matrix(
    *,
    plan_tier: str,
    live_api_models: Mapping[str, Mapping[str, Any]] | None,
    cli_models: Sequence[str] | None,
    quota_buckets: Sequence[AntigravityQuotaBucket] | None,
    service_health: AntigravityServiceHealth | None,
    api_key_configured: bool,
    api_http_status: int | None,
    now: float | None = None,
) -> tuple[AntigravityModelRow, ...]:
    """Merge official catalog, live API/CLI probes, quota buckets & GCP health.

    Pure and deterministic. Honest status semantics:
    - Never claims ``ready`` unless confirmed live via Gemini API ``200`` or
      ``agy models`` (and healthy / under quota).
    - Evaluates ``deprecation_date`` against *now* (UTC date): ``== today``
      renders ``sunset_today`` (``"Sunsetting today"``) and ``< today`` renders
      ``retired`` (``"Retired"``, excluded from active ready counts).
    - Expires stale ``statusline.json`` quota bucket caps once
      ``resets_at_epoch <= now`` so past 5h caps never remain stuck forever.
    """
    moment = time.time() if now is None else float(now)
    today_utc = dt.datetime.fromtimestamp(moment, tz=dt.timezone.utc).date()
    eff_plan = normalize_plan_tier(plan_tier)
    api_map: dict[str, Mapping[str, Any]] = {
        str(k).strip().lower(): v for k, v in (live_api_models or {}).items()
    }
    cli_set: set[str] = {str(m).strip().lower() for m in (cli_models or ()) if str(m).strip()}
    buckets = tuple(quota_buckets or ())
    svc_status = service_health.status if service_health is not None else "unknown"
    api_ok = bool(api_key_configured and api_http_status == 200)
    api_auth_err = bool(api_key_configured and api_http_status in (401, 403))

    rows: list[AntigravityModelRow] = []
    seen_ids: set[str] = set()

    def _build_row(
        *,
        model_id: str,
        display_name: str,
        family: str,
        provider: str,
        tier_badge: str,
        context_tokens: int | None,
        output_tokens: int | None,
        thinking_levels: tuple[str, ...],
        plans: tuple[str, ...],
        deprecation_date: str | None,
        quota_group: str,
    ) -> AntigravityModelRow:
        api_meta = api_map.get(model_id)
        in_api = bool(api_ok and api_meta is not None)
        in_cli = model_id in cli_set
        live_verified = bool(in_api or in_cli)

        eff_ctx = context_tokens
        eff_out = output_tokens
        if api_meta is not None:
            if api_meta.get("input_token_limit"):
                eff_ctx = _safe_int(api_meta.get("input_token_limit")) or eff_ctx
            if api_meta.get("output_token_limit"):
                eff_out = _safe_int(api_meta.get("output_token_limit")) or eff_out

        bucket = _match_quota_bucket(quota_group, buckets, now=moment)
        bucket_expired = bucket is not None and _bucket_is_expired(bucket, moment)
        bucket_id = bucket.bucket_id if bucket is not None else None
        used_pct = (
            0.0
            if bucket_expired
            else (bucket.used_pct if bucket is not None else None)
        )
        resets_ep = (
            None
            if bucket_expired
            else (bucket.resets_at_epoch if bucket is not None else None)
        )
        bucket_disabled = bool(bucket is not None and bucket.disabled and not bucket_expired)

        is_google = provider == "google"
        svc_bad = is_google and svc_status in ("degraded", "outage")
        dep_date = _parse_iso_date(deprecation_date)

        if dep_date is not None and dep_date < today_utc:
            status = "retired"
            status_label = "Retired"
        elif bucket is not None and not bucket_expired and (
            bucket_disabled or (used_pct is not None and used_pct >= QUOTA_CAP_PCT)
        ):
            status = "capped"
            status_label = "Capped"
        elif bucket is not None and not bucket_expired and used_pct is not None and used_pct >= QUOTA_WARN_PCT:
            status = "warn"
            status_label = f"{round(used_pct):.0f}%"
        elif svc_bad:
            status = "degraded"
            status_label = "Outage" if svc_status == "outage" else "Degraded"
        elif live_verified:
            status = "ready"
            status_label = "Live API" if (in_api and not in_cli) else "Ready"
        elif api_auth_err and is_google and model_id != "gemini-pro-orchestrator":
            status = "unavailable"
            status_label = "Auth err"
        elif api_ok and is_google and model_id != "gemini-pro-orchestrator":
            if eff_plan != "auto" and eff_plan in plans:
                status = "plan_ok"
                status_label = "Plan ✓"
            else:
                status = "unavailable"
                status_label = "Unavail"
        else:
            if eff_plan == "auto":
                if "free" in plans:
                    status = "plan_ok"
                    status_label = "All Plans"
                elif "pro" in plans:
                    status = "plan_ok"
                    status_label = "Pro+"
                else:
                    status = "locked"
                    status_label = tier_badge or "Ent"
            else:
                if eff_plan in plans:
                    status = "plan_ok"
                    status_label = "Plan ✓"
                else:
                    status = "locked"
                    status_label = tier_badge or "Locked"

        if dep_date is not None and dep_date == today_utc and status in ("ready", "plan_ok"):
            status = "sunset_today"
            status_label = "Sunsetting today"

        return AntigravityModelRow(
            model_id=model_id,
            display_name=display_name,
            family=family,
            provider=provider,
            status=status,
            status_label=status_label,
            tier_badge=tier_badge,
            context_tokens=eff_ctx,
            output_tokens=eff_out,
            thinking_levels=thinking_levels,
            plans=plans,
            deprecation_date=deprecation_date,
            live_verified=live_verified,
            quota_bucket=bucket_id,
            used_pct=used_pct,
            resets_at_epoch=resets_ep,
        )

    # 1. Official curated catalog in canonical order.
    for spec in OFFICIAL_MODELS:
        mid = spec["model_id"]
        seen_ids.add(mid)
        rows.append(
            _build_row(
                model_id=mid,
                display_name=spec["display_name"],
                family=spec["family"],
                provider=spec["provider"],
                tier_badge=spec["tier_badge"],
                context_tokens=spec["context_tokens"],
                output_tokens=spec["output_tokens"],
                thinking_levels=spec["thinking_levels"],
                plans=spec["plans"],
                deprecation_date=spec["deprecation_date"],
                quota_group=spec["quota_group"],
            )
        )

    # 2. Extra live Gemini models returned by Gemini Developer API `/v1beta/models`.
    if api_ok:
        for mid in sorted(api_map):
            if mid in seen_ids or not mid.startswith("gemini-"):
                continue
            seen_ids.add(mid)
            meta = api_map[mid]
            fam, prov, qgrp = _infer_family_provider(mid)
            rows.append(
                _build_row(
                    model_id=mid,
                    display_name=str(meta.get("display_name") or _human_model_name(mid)),
                    family=fam,
                    provider=prov,
                    tier_badge="API",
                    context_tokens=_safe_int(meta.get("input_token_limit")),
                    output_tokens=_safe_int(meta.get("output_token_limit")),
                    thinking_levels=(),
                    plans=("pro", "ultra", "enterprise"),
                    deprecation_date=None,
                    quota_group=qgrp,
                )
            )

    # 3. Extra live models discovered from `agy models` CLI output.
    for mid in cli_models or ():
        norm_id = str(mid).strip().lower()
        if not norm_id or norm_id in seen_ids or _PLACEHOLDER_RE.search(norm_id):
            continue
        seen_ids.add(norm_id)
        fam, prov, qgrp = _infer_family_provider(norm_id)
        rows.append(
            _build_row(
                model_id=norm_id,
                display_name=_human_model_name(norm_id),
                family=fam,
                provider=prov,
                tier_badge="CLI",
                context_tokens=None,
                output_tokens=None,
                thinking_levels=(),
                plans=("pro", "ultra", "enterprise"),
                deprecation_date=None,
                quota_group=qgrp,
            )
        )

    return tuple(rows)


# ---------------------------------------------------------------------------
# Secret-free JSON serialization round-trip
# ---------------------------------------------------------------------------


def snapshot_to_dict(snap: AntigravitySnapshot) -> dict[str, Any]:
    """Serialize *snap* to a secret-free JSON-compatible dict."""
    return {
        "version": 1,
        "generated_at": float(snap.generated_at),
        "probe_mode": str(snap.probe_mode),
        "plan_tier": str(snap.plan_tier),
        "api_key_configured": bool(snap.api_key_configured),
        "api_http_status": snap.api_http_status,
        "api_latency_ms": snap.api_latency_ms,
        "api_error": _sanitize_text(snap.api_error, max_len=120),
        "service_health": {
            "status": str(snap.service_health.status),
            "active_incidents": int(snap.service_health.active_incidents),
            "headline": _sanitize_text(snap.service_health.headline, max_len=120, strip_urls=True),
            "checked_at": float(snap.service_health.checked_at),
        },
        "activity": {
            "app_installed": bool(snap.activity.app_installed),
            "app_version": _sanitize_text(snap.activity.app_version, max_len=32),
            "ide_installed": bool(snap.activity.ide_installed),
            "ide_version": _sanitize_text(snap.activity.ide_version, max_len=32),
            "cli_installed": bool(snap.activity.cli_installed),
            "cli_version": _sanitize_text(snap.activity.cli_version, max_len=32),
            "total_conversations": int(snap.activity.total_conversations),
            "running_conversations": int(snap.activity.running_conversations),
            "active_24h": int(snap.activity.active_24h),
            "active_7d": int(snap.activity.active_7d),
            "configured_model": _sanitize_text(snap.activity.configured_model, max_len=64),
            "model_provider": _sanitize_text(snap.activity.model_provider, max_len=32),
            "use_g1_credits": snap.activity.use_g1_credits,
            "plugin_count": int(snap.activity.plugin_count),
            "conversations_read": bool(snap.activity.conversations_read),
        },
        "quota_buckets": [
            {
                "bucket_id": _sanitize_text(b.bucket_id, max_len=48),
                "label": _sanitize_text(b.label, max_len=48),
                "remaining_fraction": b.remaining_fraction,
                "used_pct": b.used_pct,
                "remaining_amount": b.remaining_amount,
                "resets_at_epoch": b.resets_at_epoch,
                "reset_label": _sanitize_text(b.reset_label, max_len=32),
                "disabled": bool(b.disabled),
            }
            for b in snap.quota_buckets
        ],
        "models": [
            {
                "model_id": _sanitize_text(m.model_id, max_len=80),
                "display_name": _sanitize_text(m.display_name, max_len=64),
                "family": str(m.family),
                "provider": str(m.provider),
                "status": str(m.status),
                "status_label": _sanitize_text(m.status_label, max_len=32),
                "tier_badge": _sanitize_text(m.tier_badge, max_len=24),
                "context_tokens": m.context_tokens,
                "output_tokens": m.output_tokens,
                "thinking_levels": list(m.thinking_levels),
                "plans": list(m.plans),
                "deprecation_date": m.deprecation_date,
                "live_verified": bool(m.live_verified),
                "quota_bucket": m.quota_bucket,
                "used_pct": m.used_pct,
                "resets_at_epoch": m.resets_at_epoch,
            }
            for m in snap.models
        ],
        "notes": [_sanitize_text(n, max_len=140) for n in snap.notes if _sanitize_text(n, max_len=140)],
    }


def snapshot_from_dict(d: Any) -> AntigravitySnapshot | None:
    """Deserialize a snapshot dict produced by :func:`snapshot_to_dict`."""
    if not isinstance(d, Mapping):
        return None
    try:
        gen_at = _safe_float(d.get("generated_at"))
        if gen_at is None:
            return None
        probe_mode = str(d.get("probe_mode") or "local_catalog")
        if probe_mode not in VALID_PROBE_MODES:
            probe_mode = "local_catalog"
        plan_tier = normalize_plan_tier(d.get("plan_tier"))

        raw_sh = d.get("service_health")
        if isinstance(raw_sh, Mapping):
            sh_status = str(raw_sh.get("status") or "unknown")
            if sh_status not in VALID_HEALTH_STATUSES:
                sh_status = "unknown"
            service_health = AntigravityServiceHealth(
                status=sh_status,
                active_incidents=max(0, _safe_int(raw_sh.get("active_incidents")) or 0),
                headline=_sanitize_text(raw_sh.get("headline"), max_len=120, strip_urls=True),
                checked_at=_safe_float(raw_sh.get("checked_at")) or 0.0,
            )
        else:
            service_health = AntigravityServiceHealth("unknown", 0, "", 0.0)

        raw_act = d.get("activity")
        if isinstance(raw_act, Mapping):
            raw_g1 = raw_act.get("use_g1_credits")
            activity = AntigravityLocalActivity(
                app_installed=bool(raw_act.get("app_installed", False)),
                app_version=_sanitize_text(raw_act.get("app_version"), max_len=32),
                ide_installed=bool(raw_act.get("ide_installed", False)),
                ide_version=_sanitize_text(raw_act.get("ide_version"), max_len=32),
                cli_installed=bool(raw_act.get("cli_installed", False)),
                cli_version=_sanitize_text(raw_act.get("cli_version"), max_len=32),
                total_conversations=max(0, _safe_int(raw_act.get("total_conversations")) or 0),
                running_conversations=max(0, _safe_int(raw_act.get("running_conversations")) or 0),
                active_24h=max(0, _safe_int(raw_act.get("active_24h")) or 0),
                active_7d=max(0, _safe_int(raw_act.get("active_7d")) or 0),
                configured_model=_sanitize_text(raw_act.get("configured_model"), max_len=64),
                model_provider=_sanitize_text(raw_act.get("model_provider"), max_len=32),
                use_g1_credits=bool(raw_g1) if isinstance(raw_g1, bool) else None,
                plugin_count=max(0, _safe_int(raw_act.get("plugin_count")) or 0),
                # An older snapshot never said: its counts were not known to be read.
                conversations_read=raw_act.get("conversations_read") is True,
            )
        else:
            activity = AntigravityLocalActivity()

        buckets: list[AntigravityQuotaBucket] = []
        raw_buckets = d.get("quota_buckets")
        if isinstance(raw_buckets, list):
            for rb in raw_buckets:
                if not isinstance(rb, Mapping):
                    continue
                bid = _sanitize_text(rb.get("bucket_id"), max_len=48)
                if not bid:
                    continue
                buckets.append(
                    AntigravityQuotaBucket(
                        bucket_id=bid,
                        label=_sanitize_text(rb.get("label"), max_len=48) or _human_bucket_label(bid),
                        remaining_fraction=_safe_float(rb.get("remaining_fraction")),
                        used_pct=_safe_float(rb.get("used_pct")),
                        remaining_amount=_safe_float(rb.get("remaining_amount")),
                        resets_at_epoch=_safe_float(rb.get("resets_at_epoch")),
                        reset_label=_sanitize_text(rb.get("reset_label"), max_len=32),
                        disabled=bool(rb.get("disabled", False)),
                    )
                )

        models: list[AntigravityModelRow] = []
        raw_models = d.get("models")
        if isinstance(raw_models, list):
            for rm in raw_models:
                if not isinstance(rm, Mapping):
                    continue
                mid = _sanitize_text(rm.get("model_id"), max_len=80).lower()
                if not mid:
                    continue
                fam = str(rm.get("family") or "gemini-3")
                if fam not in VALID_FAMILIES:
                    fam = "gemini-3"
                prov = str(rm.get("provider") or "google")
                if prov not in VALID_PROVIDERS:
                    prov = "google"
                st = str(rm.get("status") or "plan_ok")
                if st not in VALID_STATUSES:
                    st = "plan_ok"
                t_lvls = rm.get("thinking_levels")
                plans = rm.get("plans")
                dep = rm.get("deprecation_date")
                models.append(
                    AntigravityModelRow(
                        model_id=mid,
                        display_name=_sanitize_text(rm.get("display_name"), max_len=64) or _human_model_name(mid),
                        family=fam,
                        provider=prov,
                        status=st,
                        status_label=_sanitize_text(rm.get("status_label"), max_len=32) or st,
                        tier_badge=_sanitize_text(rm.get("tier_badge"), max_len=24),
                        context_tokens=_safe_int(rm.get("context_tokens")),
                        output_tokens=_safe_int(rm.get("output_tokens")),
                        thinking_levels=tuple(str(x) for x in t_lvls) if isinstance(t_lvls, list) else (),
                        plans=tuple(str(x) for x in plans) if isinstance(plans, list) else (),
                        deprecation_date=str(dep) if isinstance(dep, str) and dep.strip() else None,
                        live_verified=bool(rm.get("live_verified", False)),
                        quota_bucket=_sanitize_text(rm.get("quota_bucket"), max_len=48) or None,
                        used_pct=_safe_float(rm.get("used_pct")),
                        resets_at_epoch=_safe_float(rm.get("resets_at_epoch")),
                    )
                )

        raw_notes = d.get("notes")
        notes = (
            tuple(_sanitize_text(n, max_len=140) for n in raw_notes if _sanitize_text(n, max_len=140))
            if isinstance(raw_notes, list)
            else ()
        )
        return AntigravitySnapshot(
            generated_at=gen_at,
            probe_mode=probe_mode,
            plan_tier=plan_tier,
            api_key_configured=bool(d.get("api_key_configured", False)),
            api_http_status=_safe_int(d.get("api_http_status")),
            api_latency_ms=_safe_float(d.get("api_latency_ms")),
            api_error=_sanitize_text(d.get("api_error"), max_len=120),
            service_health=service_health,
            activity=activity,
            quota_buckets=tuple(buckets),
            models=tuple(models),
            notes=notes,
        )
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Atomic 0600 file helpers & Gemini API key management
# ---------------------------------------------------------------------------


def _write_json_atomic_0600(path: Path, payload: Mapping[str, Any]) -> Path:
    target = Path(path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp.json", dir=str(target.parent)
    )
    tmp_path = Path(tmp_name)
    try:
        os.chmod(tmp_path, FILE_MODE)
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, FILE_MODE)
        os.replace(tmp_path, target)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return target


def _validate_base_url(raw: str | None) -> str:
    if not raw or not isinstance(raw, str):
        return DEFAULT_GEMINI_BASE_URL
    cand = raw.strip().rstrip("/")
    if not cand:
        return DEFAULT_GEMINI_BASE_URL
    parsed = urllib.parse.urlparse(cand)
    if parsed.scheme == "https" and parsed.netloc:
        return cand
    if parsed.scheme == "http" and parsed.hostname in ("localhost", "127.0.0.1"):
        return cand
    return DEFAULT_GEMINI_BASE_URL


def _load_gemini_api_key(
    *,
    path: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[str | None, str, str, str]:
    """Return ``(api_key_or_none, source, base_url, error_message)``.

    Never logs or returns key material in ``source`` or ``error_message``.
    Refuses any key file with group/world permissions (mode & 0o077 != 0).
    """
    environ = os.environ if env is None else env
    base_url = _validate_base_url(environ.get("GOOGLE_GEMINI_BASE_URL"))

    for var in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        val = (environ.get(var) or "").strip()
        if val:
            return val, f"env:{var}", base_url, ""

    key_path = Path(GEMINI_API_KEY_PATH if path is None else path).expanduser()
    try:
        st = key_path.lstat()
    except FileNotFoundError:
        return None, "", base_url, ""
    except OSError:
        return None, "file", base_url, "unable to stat gemini_api_key.json"

    if stat.S_ISLNK(st.st_mode):
        return None, "file", base_url, "refused gemini_api_key.json: symlink not allowed"
    if not stat.S_ISREG(st.st_mode):
        return None, "file", base_url, "gemini_api_key.json is not a regular file"
    if stat.S_IMODE(st.st_mode) & 0o077:
        return (
            None,
            "file_insecure",
            base_url,
            "refused gemini_api_key.json: permissions must be 0600 (chmod 600)",
        )

    try:
        parsed = json.loads(key_path.read_text(encoding="utf-8"))
    except Exception:
        return None, "file", base_url, "malformed gemini_api_key.json"

    if not isinstance(parsed, Mapping):
        return None, "file", base_url, "malformed gemini_api_key.json"

    file_base = _validate_base_url(parsed.get("base_url") if isinstance(parsed.get("base_url"), str) else None)
    if not (environ.get("GOOGLE_GEMINI_BASE_URL") or "").strip():
        base_url = file_base

    raw_key = parsed.get("api_key")
    key = raw_key.strip() if isinstance(raw_key, str) else ""
    if not key:
        return None, "file", base_url, ""
    return key, "file", base_url, ""


def save_gemini_api_key(
    api_key: str,
    *,
    path: Path | None = None,
    base_url: str | None = None,
) -> Path:
    """Persist a Gemini Developer API key atomically with ``0o600`` permissions."""
    cleaned = str(api_key or "").strip()
    if not cleaned:
        raise ValueError("Gemini API key must not be empty")
    target = Path(GEMINI_API_KEY_PATH if path is None else path).expanduser()
    payload: dict[str, Any] = {"version": 1, "api_key": cleaned}
    if base_url and str(base_url).strip():
        payload["base_url"] = _validate_base_url(str(base_url))
    return _write_json_atomic_0600(target, payload)


def clear_gemini_api_key(*, path: Path | None = None) -> bool:
    """Remove the stored Gemini API key file if present. Returns True if deleted."""
    target = Path(GEMINI_API_KEY_PATH if path is None else path).expanduser()
    try:
        target.unlink()
        return True
    except FileNotFoundError:
        return False


def gemini_api_key_status(
    *,
    path: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Return non-secret status metadata about Gemini API key configuration."""
    target = Path(GEMINI_API_KEY_PATH if path is None else path).expanduser()
    key, source, base_url, err = _load_gemini_api_key(path=target, env=env)
    return {
        "configured": bool(key),
        "source": source or "none",
        "path": str(target),
        "base_url": base_url,
        "error": err,
    }


def _resolve_hook_python() -> str:
    """Resolve a Python 3.12+ binary for shell hooks instead of bare Apple ``python3``."""
    if sys.version_info >= (3, 12) and sys.executable:
        return sys.executable
    for cand in (
        Path.home() / ".local" / "share" / "uv" / "tools" / "claude-swap" / "bin" / "python3",
        Path("/opt/homebrew/bin/python3"),
        Path("/usr/local/bin/python3"),
    ):
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)
    return shutil.which("python3") or "python3"


def statusline_hook_snippet(*, target_path: Path | None = None) -> str:
    """Return a documented ``~/.gemini/antigravity-cli/settings.json`` ``statusLine``
    snippet that scrubs Antigravity CLI statusline JSON and writes it ``0o600``
    to :data:`~cc_usage_widget.contracts.ANTIGRAVITY_STATUSLINE_PATH`.
    """
    dest = Path(ANTIGRAVITY_STATUSLINE_PATH if target_path is None else target_path).expanduser()
    pkg_parent = str(Path(__file__).resolve().parent.parent)
    py_exe = _resolve_hook_python()
    cmd = (
        f"PYTHONSAFEPATH=1 PYTHONPATH={shlex.quote(pkg_parent)} "
        f"{shlex.quote(py_exe)} -m cc_usage_widget.antigravity "
        f"--ingest-statusline {shlex.quote(str(dest))}"
    )
    snippet = {
        "statusLine": {
            "type": "command",
            "command": cmd,
            "enabled": True,
            "stack_with_default": True,
        }
    }
    return json.dumps(snippet, indent=2)


def ingest_statusline_json(
    raw_text: str | bytes,
    *,
    target_path: Path | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Scrub a raw Antigravity CLI ``statusLine`` payload and persist it ``0o600``."""
    moment = time.time() if now is None else float(now)
    cleaned = scrub_statusline_payload(raw_text)
    if not cleaned:
        return {}
    cleaned["updated_at"] = round(moment, 3)
    dest = Path(ANTIGRAVITY_STATUSLINE_PATH if target_path is None else target_path).expanduser()
    _write_json_atomic_0600(dest, cleaned)
    return cleaned


# ---------------------------------------------------------------------------
# Default HTTP transport (stdlib urllib, zero key logging)
# ---------------------------------------------------------------------------


class _UrllibTransport:
    """Minimal stdlib HTTP GET transport."""

    def get(
        self,
        url: str,
        headers: Mapping[str, str],
        timeout: float,
    ) -> HttpResponse:
        req = urllib.request.Request(url, headers=dict(headers), method="GET")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return HttpResponse(
                    status=int(getattr(resp, "status", 200)),
                    headers={k.lower(): v for k, v in resp.headers.items()},
                    body=resp.read(),
                )
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read()
            except Exception:
                body = b""
            return HttpResponse(
                status=int(getattr(exc, "code", 500)),
                headers={},
                body=body,
            )


def _unpack_transport_response(resp: Any) -> tuple[int, bytes]:
    if isinstance(resp, HttpResponse):
        return int(resp.status), bytes(resp.body)
    if isinstance(resp, tuple) and len(resp) >= 2:
        raw_body = resp[1]
        body_b = raw_body if isinstance(raw_body, (bytes, bytearray)) else str(raw_body).encode("utf-8")
        return int(resp[0]), bytes(body_b)
    status = int(getattr(resp, "status", 0))
    raw_body = getattr(resp, "body", b"")
    body_b = raw_body if isinstance(raw_body, (bytes, bytearray)) else str(raw_body).encode("utf-8")
    return status, bytes(body_b)


# ---------------------------------------------------------------------------
# Documented local & network collectors
# ---------------------------------------------------------------------------


def _read_plist_version(plist_path: Path) -> tuple[bool, str]:
    p = Path(plist_path).expanduser()
    if not p.is_file():
        return False, ""
    try:
        with p.open("rb") as fh:
            info = plistlib.load(fh)
        ver = str(info.get("CFBundleShortVersionString") or info.get("CFBundleVersion") or "").strip()
        return True, _sanitize_text(ver, max_len=32)
    except Exception:
        return True, ""


def _read_config_json(config_path: Path) -> int:
    """Read ONLY non-secret plugin count from ``~/.gemini/config/config.json``.

    Never reads ``globalPermissionGrants`` or any workspace/user paths.
    """
    p = Path(config_path).expanduser()
    if not p.is_file():
        return 0
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return 0
    if not isinstance(data, Mapping):
        return 0
    plugins = data.get("plugins")
    if isinstance(plugins, Mapping):
        return sum(
            1
            for meta in plugins.values()
            if not (isinstance(meta, Mapping) and meta.get("enabled") is False)
        )
    return 0


def _read_cli_settings(settings_path: Path) -> tuple[str, str, bool | None]:
    """Read non-secret fields from ``~/.gemini/antigravity-cli/settings.json``."""
    p = Path(settings_path).expanduser()
    if not p.is_file():
        return "", "", None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return "", "", None
    if not isinstance(data, Mapping):
        return "", "", None
    model = _sanitize_text(data.get("model"), max_len=64)
    provider = _sanitize_text(data.get("modelProvider"), max_len=32)
    g1_raw = data.get("useG1Credits")
    use_g1 = bool(g1_raw) if isinstance(g1_raw, bool) else None
    return model, provider, use_g1


def _read_conversation_aggregates(
    db_path: Path,
    *,
    now: float,
) -> tuple[int, int, int, int]:
    """The four counts of :func:`_read_conversation_counts`, zeros when it read nothing."""
    counts = _read_conversation_counts(db_path, now=now)
    return (0, 0, 0, 0) if counts is None else counts


def _read_conversation_counts(
    db_path: Path,
    *,
    now: float,
) -> tuple[int, int, int, int] | None:
    """Run strictly read-only aggregate ``COUNT(*)`` queries on
    ``conversation_summaries.db``: ``(total, running, active_24h, active_7d)``, or ``None``
    when the database is missing or could not be read (never zeros: a zero is a count read).

    Never selects ``title``, ``preview``, ``workspace_uris``, ``raw_summary``,
    or FTS content tables.
    """
    p = Path(db_path).expanduser()
    if not p.is_file():
        return None
    uri = f"file:{urllib.parse.quote(str(p))}?mode=ro"
    con: sqlite3.Connection | None = None
    try:
        con = sqlite3.connect(uri, uri=True, timeout=1.0)
        cur = con.cursor()
        total = int(cur.execute("SELECT COUNT(*) FROM conversation_summaries").fetchone()[0] or 0)
        running = int(
            cur.execute(
                "SELECT COUNT(*) FROM conversation_summaries "
                "WHERE status = 'CASCADE_RUN_STATUS_RUNNING' OR not_fully_idle = 1"
            ).fetchone()[0]
            or 0
        )
        day_cutoff = dt.datetime.fromtimestamp(now - 86_400.0, dt.timezone.utc).strftime(
            "%Y-%m-%d %H:%M:%S"
        )
        week_cutoff = dt.datetime.fromtimestamp(now - 7 * 86_400.0, dt.timezone.utc).strftime(
            "%Y-%m-%d %H:%M:%S"
        )
        active_24h = int(
            cur.execute(
                "SELECT COUNT(*) FROM conversation_summaries WHERE last_modified_time >= ?",
                (day_cutoff,),
            ).fetchone()[0]
            or 0
        )
        active_7d = int(
            cur.execute(
                "SELECT COUNT(*) FROM conversation_summaries WHERE last_modified_time >= ?",
                (week_cutoff,),
            ).fetchone()[0]
            or 0
        )
        return max(0, total), max(0, running), max(0, active_24h), max(0, active_7d)
    except (sqlite3.Error, OSError, ValueError):
        return None
    finally:
        if con is not None:
            try:
                con.close()
            except Exception:
                pass


def _find_agy_cli(cli_bin: str | Path | None = None) -> str | None:
    if cli_bin is not None:
        p = Path(cli_bin).expanduser()
        return str(p) if p.is_file() and os.access(str(p), os.X_OK) else None
    found = shutil.which("agy")
    if found:
        return found
    default_local = Path.home() / ".local" / "bin" / "agy"
    if default_local.is_file() and os.access(str(default_local), os.X_OK):
        return str(default_local)
    return None


def _probe_agy_cli(
    agy_bin: str,
    *,
    runner: Callable[..., Any],
) -> tuple[str, tuple[str, ...]]:
    """Run documented read-only ``agy --version`` and ``agy models``."""
    version = ""
    models: tuple[str, ...] = ()
    try:
        res_v = runner([agy_bin, "--version"], timeout=CLI_TIMEOUT_SECONDS)
        if int(getattr(res_v, "returncode", 1)) == 0:
            raw_v = getattr(res_v, "stdout", b"")
            txt_v = (
                raw_v.decode("utf-8", errors="replace")
                if isinstance(raw_v, (bytes, bytearray))
                else str(raw_v or "")
            )
            m_ver = re.search(r"\b(\d+\.\d+(?:\.\d+)*)\b", txt_v)
            version = m_ver.group(1) if m_ver else _sanitize_text(txt_v.splitlines()[0], max_len=24) if txt_v.strip() else ""
    except Exception:
        pass

    try:
        res_m = runner([agy_bin, "models"], timeout=CLI_TIMEOUT_SECONDS)
        if int(getattr(res_m, "returncode", 1)) == 0:
            raw_m = getattr(res_m, "stdout", b"")
            models = parse_agy_models_output(raw_m)
    except Exception:
        pass
    return version, models


def _probe_gemini_api(
    *,
    api_key: str,
    base_url: str,
    transport: Any,
) -> tuple[int | None, float | None, str, dict[str, dict[str, Any]]]:
    """Metadata-only ``GET <base_url>/v1beta/models?pageSize=100`` with header auth.

    The API key is ONLY ever placed in ``x-goog-api-key`` (never in the URL,
    never interpolated into any error message or log line).
    """
    url = f"{base_url.rstrip('/')}/v1beta/models?pageSize=100"
    headers = {
        "x-goog-api-key": api_key,
        "Accept": "application/json",
        "User-Agent": "cc-usage-widget",
    }
    t0 = time.monotonic()
    try:
        raw_resp = transport.get(url, headers, HTTP_TIMEOUT_SECONDS)
        latency_ms = round((time.monotonic() - t0) * 1000.0, 1)
        status, body = _unpack_transport_response(raw_resp)
    except TimeoutError:
        return None, None, "timeout", {}
    except urllib.error.URLError:
        return None, None, "offline", {}
    except OSError:
        return None, None, "network error", {}
    except Exception:
        return None, None, "probe error", {}

    if status == 200:
        models = parse_gemini_models_payload(body)
        return status, latency_ms, "", models
    if status in (401, 403):
        return status, latency_ms, f"HTTP {status} (check GEMINI_API_KEY)", {}
    if status == 429:
        return status, latency_ms, "HTTP 429 (rate limited)", {}
    return status, latency_ms, f"HTTP {status}", {}


def _probe_gcp_health(
    *,
    transport: Any,
    now: float,
) -> AntigravityServiceHealth:
    headers = {
        "Accept": "application/json",
        "User-Agent": "cc-usage-widget",
    }
    try:
        raw_resp = transport.get(GCP_INCIDENTS_URL, headers, HTTP_TIMEOUT_SECONDS)
        status, body = _unpack_transport_response(raw_resp)
        if status == 200:
            return parse_gcp_incidents_payload(body, now=now)
    except Exception:
        pass
    return AntigravityServiceHealth("unknown", 0, "", now)


def collect_antigravity_snapshot(
    *,
    enabled: bool = True,
    configured_plan: str = "auto",
    statusline_path: Path | None = None,
    api_key_path: Path | None = None,
    app_plist_path: Path | None = None,
    ide_plist_path: Path | None = None,
    config_json_path: Path | None = None,
    cli_settings_path: Path | None = None,
    summaries_db_path: Path | None = None,
    cli_bin: str | Path | None = None,
    discover_cli: bool = True,
    transport: Any = None,
    runner: Callable[..., Any] | None = None,
    now: Callable[[], float] | float | None = None,
    env: Mapping[str, str] | None = None,
    probe_gcp: bool = True,
) -> AntigravitySnapshot:
    """Collect a fresh, secret-free :class:`AntigravitySnapshot`."""
    moment = (
        time.time()
        if now is None
        else (float(now()) if callable(now) else float(now))
    )

    if not enabled:
        return AntigravitySnapshot(
            generated_at=moment,
            probe_mode="disabled",
            plan_tier=normalize_plan_tier(configured_plan),
            api_key_configured=False,
            api_http_status=None,
            api_latency_ms=None,
            api_error="",
            service_health=AntigravityServiceHealth("unknown", 0, "", 0.0),
            activity=AntigravityLocalActivity(),
            quota_buckets=(),
            models=(),
            notes=("Antigravity monitoring disabled in Settings",),
        )

    http = _UrllibTransport() if transport is None else transport
    exec_fn = spawn_run if runner is None else runner
    notes: list[str] = []

    # 1. Local documented surfaces & aggregate activity.
    app_ok, app_ver = _read_plist_version(DEFAULT_APP_PLIST if app_plist_path is None else app_plist_path)
    ide_ok, ide_ver = _read_plist_version(DEFAULT_IDE_PLIST if ide_plist_path is None else ide_plist_path)
    plugin_count = _read_config_json(DEFAULT_GEMINI_CONFIG_PATH if config_json_path is None else config_json_path)
    cli_model, model_provider, use_g1 = _read_cli_settings(
        DEFAULT_CLI_SETTINGS_PATH if cli_settings_path is None else cli_settings_path
    )
    counts = _read_conversation_counts(
        DEFAULT_SUMMARIES_DB_PATH if summaries_db_path is None else summaries_db_path,
        now=moment,
    )
    total_c, running_c, active_24h, active_7d = (0, 0, 0, 0) if counts is None else counts

    # 2. Optional documented `statusLine` JSON bridge.
    sl_path = Path(ANTIGRAVITY_STATUSLINE_PATH if statusline_path is None else statusline_path).expanduser()
    sl_plan, sl_model, quota_buckets = "", "", ()
    if sl_path.is_file():
        try:
            sl_plan, sl_model, quota_buckets = parse_statusline_payload(
                sl_path.read_text(encoding="utf-8", errors="replace"),
                now=moment,
            )
        except OSError:
            pass

    # 3. Optional Antigravity CLI (`agy --version`, `agy models`).
    resolved_cli = _find_agy_cli(cli_bin) if (cli_bin is not None or discover_cli) else None
    cli_installed = resolved_cli is not None
    cli_version = ""
    cli_models: tuple[str, ...] = ()
    if resolved_cli is not None:
        cli_version, cli_models = _probe_agy_cli(resolved_cli, runner=exec_fn)

    # 4. Optional Gemini Developer API live probe (header auth, never URL query).
    api_key, _key_src, base_url, key_err = _load_gemini_api_key(path=api_key_path, env=env)
    api_key_configured = bool(api_key)
    api_http_status: int | None = None
    api_latency_ms: float | None = None
    api_error = key_err
    live_api_models: dict[str, dict[str, Any]] = {}
    if key_err:
        notes.append(key_err)
    elif api_key is not None:
        api_http_status, api_latency_ms, api_error, live_api_models = _probe_gemini_api(
            api_key=api_key,
            base_url=base_url,
            transport=http,
        )
        if api_error:
            notes.append(f"Gemini API: {api_error}")

    # 5. Public zero-auth Google Cloud Service Health feed.
    service_health = (
        _probe_gcp_health(transport=http, now=moment)
        if probe_gcp
        else AntigravityServiceHealth("unknown", 0, "", moment)
    )
    if service_health.status in ("degraded", "outage") and service_health.headline:
        notes.append(service_health.headline)

    # Effective plan: explicit user setting overrides auto; live statusline fills auto.
    cfg_plan = normalize_plan_tier(configured_plan)
    plan_tier = cfg_plan if cfg_plan != "auto" else (sl_plan or "auto")

    # Determine honest probe mode.
    api_live = bool(api_key_configured and api_http_status == 200)
    cli_live = bool(cli_models)
    if api_live and cli_live:
        probe_mode = "live_api+cli"
    elif api_live:
        probe_mode = "live_api"
    elif cli_live:
        probe_mode = "cli_live"
    elif quota_buckets or sl_plan or sl_model:
        probe_mode = "statusline"
    else:
        probe_mode = "local_catalog"

    if probe_mode == "local_catalog" and not api_key_configured and not cli_installed:
        notes.append("Catalog mode: set GEMINI_API_KEY or install agy CLI for live probes")

    models = resolve_model_matrix(
        plan_tier=plan_tier,
        live_api_models=live_api_models,
        cli_models=cli_models,
        quota_buckets=quota_buckets,
        service_health=service_health,
        api_key_configured=api_key_configured,
        api_http_status=api_http_status,
        now=moment,
    )

    activity = AntigravityLocalActivity(
        app_installed=app_ok,
        app_version=app_ver,
        ide_installed=ide_ok,
        ide_version=ide_ver,
        cli_installed=cli_installed,
        cli_version=cli_version,
        total_conversations=total_c,
        running_conversations=running_c,
        active_24h=active_24h,
        active_7d=active_7d,
        configured_model=sl_model or cli_model,
        model_provider=model_provider,
        use_g1_credits=use_g1,
        plugin_count=plugin_count,
        conversations_read=counts is not None,
    )

    return AntigravitySnapshot(
        generated_at=moment,
        probe_mode=probe_mode,
        plan_tier=plan_tier,
        api_key_configured=api_key_configured,
        api_http_status=api_http_status,
        api_latency_ms=api_latency_ms,
        api_error=api_error,
        service_health=service_health,
        activity=activity,
        quota_buckets=quota_buckets,
        models=models,
        notes=tuple(dict.fromkeys(notes)),
    )


# ---------------------------------------------------------------------------
# Background-safe paced monitor
# ---------------------------------------------------------------------------


class AntigravityMonitor:
    """Thread-safe paced collector with atomic ``0o600`` snapshot cache."""

    def __init__(
        self,
        *,
        snapshot_path: Path | None = None,
        statusline_path: Path | None = None,
        api_key_path: Path | None = None,
        app_plist_path: Path | None = None,
        ide_plist_path: Path | None = None,
        config_json_path: Path | None = None,
        cli_settings_path: Path | None = None,
        summaries_db_path: Path | None = None,
        cli_bin: str | Path | None = None,
        discover_cli: bool = True,
        transport: Any = None,
        runner: Callable[..., Any] | None = None,
        now: Callable[[], float] | None = None,
        settings: Callable[[], Mapping[str, Any]] | Mapping[str, Any] | None = None,
        log: Callable[[str], Any] | None = None,
        env: Mapping[str, str] | None = None,
        probe_gcp: bool = True,
    ) -> None:
        self._snapshot_path = Path(
            ANTIGRAVITY_SNAPSHOT_PATH if snapshot_path is None else snapshot_path
        ).expanduser()
        self._statusline_path = statusline_path
        self._api_key_path = api_key_path
        self._app_plist_path = app_plist_path
        self._ide_plist_path = ide_plist_path
        self._config_json_path = config_json_path
        self._cli_settings_path = cli_settings_path
        self._summaries_db_path = summaries_db_path
        self._cli_bin = cli_bin
        self._discover_cli = discover_cli
        self._transport = transport
        self._runner = runner
        self._now = time.time if now is None else now
        self._settings = settings
        self._log = log
        self._env = env
        self._probe_gcp = probe_gcp

        self._lock = threading.Lock()
        self._refresh_cond = threading.Condition(self._lock)
        self._refreshing: bool = False
        self._last_poll_at: float = 0.0
        self._last_log_sig: tuple[Any, ...] | None = None
        self._diagnostics: list[str] = []
        self._cached: AntigravitySnapshot | None = self._load_cached()

    def _emit_log(self, msg: str) -> None:
        safe = _sanitize_text(msg, max_len=200)
        if not safe:
            return
        self._diagnostics.append(safe)
        if len(self._diagnostics) > 50:
            self._diagnostics = self._diagnostics[-50:]
        if callable(self._log):
            try:
                self._log(safe)
            except Exception:
                pass

    def _read_settings(self) -> Mapping[str, Any]:
        if callable(self._settings):
            try:
                res = self._settings()
                return res if isinstance(res, Mapping) else {}
            except Exception:
                return {}
        if isinstance(self._settings, Mapping):
            return self._settings
        return {}

    def _load_cached(self) -> AntigravitySnapshot | None:
        if not self._snapshot_path.is_file():
            return None
        try:
            raw = json.loads(self._snapshot_path.read_text(encoding="utf-8"))
        except Exception:
            return None
        return snapshot_from_dict(raw)

    def _save_cached(self, snap: AntigravitySnapshot) -> None:
        try:
            _write_json_atomic_0600(self._snapshot_path, snapshot_to_dict(snap))
        except OSError as exc:
            self._emit_log(f"antigravity snapshot save failed: {exc.strerror or 'os error'}")

    def diagnostics(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(self._diagnostics)

    def snapshot(self) -> AntigravitySnapshot | None:
        """Return the latest cached snapshot without performing network I/O."""
        with self._lock:
            return self._cached

    def refresh(self, *, force: bool = False) -> AntigravitySnapshot:
        """Refresh the snapshot respecting poll interval pacing unless *force*."""
        cfg = self._read_settings()
        enabled = bool(cfg.get("antigravity_enabled", True))
        plan = normalize_plan_tier(cfg.get("antigravity_plan", "auto"))
        interval = float(cfg.get("antigravity_poll_interval_seconds", 300) or 300)
        interval = max(60.0, min(3600.0, interval))
        moment = float(self._now())

        with self._lock:
            if not enabled:
                snap = collect_antigravity_snapshot(
                    enabled=False,
                    configured_plan=plan,
                    now=moment,
                )
                self._cached = snap
                self._last_poll_at = moment
                return snap

            if self._refreshing:
                # Coalesce concurrent refresh callers onto the in-flight probe
                # rather than launching duplicate parallel HTTP/CLI probes.
                deadline = time.monotonic() + 15.0
                while self._refreshing:
                    rem = deadline - time.monotonic()
                    if rem <= 0.0:
                        break
                    self._refresh_cond.wait(timeout=rem)
                if self._cached is not None:
                    return self._cached

            if (
                not force
                and self._cached is not None
                and self._last_poll_at > 0.0
                and (moment - self._last_poll_at) < interval
            ):
                return self._cached

            self._refreshing = True

        try:
            snap = collect_antigravity_snapshot(
                enabled=True,
                configured_plan=plan,
                statusline_path=self._statusline_path,
                api_key_path=self._api_key_path,
                app_plist_path=self._app_plist_path,
                ide_plist_path=self._ide_plist_path,
                config_json_path=self._config_json_path,
                cli_settings_path=self._cli_settings_path,
                summaries_db_path=self._summaries_db_path,
                cli_bin=self._cli_bin,
                discover_cli=self._discover_cli,
                transport=self._transport,
                runner=self._runner,
                now=moment,
                env=self._env,
                probe_gcp=self._probe_gcp,
            )
        except BaseException:
            with self._lock:
                self._refreshing = False
                self._refresh_cond.notify_all()
            raise

        with self._lock:
            self._cached = snap
            self._last_poll_at = moment
            self._save_cached(snap)
            ready_count = sum(
                1 for m in snap.models if m.status in ("ready", "plan_ok", "sunset_today")
            )
            log_sig = (
                snap.probe_mode,
                snap.plan_tier,
                len(snap.models),
                snap.service_health.status,
                ready_count,
            )
            if log_sig != self._last_log_sig:
                self._last_log_sig = log_sig
                self._emit_log(
                    f"antigravity refresh mode={snap.probe_mode} plan={snap.plan_tier} "
                    f"models={len(snap.models)} ready={ready_count} "
                    f"health={snap.service_health.status}"
                )
            self._refreshing = False
            self._refresh_cond.notify_all()
            return snap


# ---------------------------------------------------------------------------
# CLI entrypoint for the documented `statusLine` bridge hook
# ---------------------------------------------------------------------------


def _main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] == "--ingest-statusline":
        target = Path(args[1]).expanduser() if len(args) > 1 else ANTIGRAVITY_STATUSLINE_PATH
        raw = sys.stdin.read()
        cleaned = ingest_statusline_json(raw, target_path=target)
        plan, model, buckets = parse_statusline_payload(cleaned)
        parts: list[str] = ["AGY"]
        if plan:
            parts.append(plan.title())
        if model:
            parts.append(model)
        if buckets:
            b0 = buckets[0]
            if b0.used_pct is not None:
                parts.append(f"{b0.label} {round(100.0 - b0.used_pct):.0f}% free")
        sys.stdout.write(" · ".join(parts) + "\n")
        return 0

    snap = collect_antigravity_snapshot()
    sys.stdout.write(json.dumps(snapshot_to_dict(snap), indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
