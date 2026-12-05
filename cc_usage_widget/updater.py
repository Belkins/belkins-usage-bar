"""Canonical version & non-blocking update checker for Belkins Usage Panel.

Stdlib-only, privacy-first, offline-safe update checker unifying:

1. **Belkins Usage Panel releases** via public GitHub Releases API
   (``https://api.github.com/repos/Belkins/belkins-usage-bar/releases/latest``).
2. **Underlying ``claude-swap`` runtime versions** via read-only inspection of
   ``~/.claude-swap-backup/cache/update_check.json`` (when fresh) or public PyPI
   metadata (``https://pypi.org/pypi/claude-swap/json``).

Both are surfaced under a single **Belkins Usage Panel** update experience
(``bswap update`` / one-click popover Update) without leaking raw upstream
``claude-swap`` / ``cswap`` branding.

Controls & test isolation
-------------------------
* ``BELKINS_MOCK_UPDATE_VERSION`` (e.g. ``1.5.0`` or ``v1.5.0``): synthesizes
  an immediate preview :class:`UpdateInfo` with zero network or disk I/O.
* ``BELKINS_UPDATE_CHECK``: ``0`` / ``false`` / ``off`` / ``no`` disables
  checking (``source="disabled"``); ``1`` / ``true`` / ``on`` / ``yes``
  explicitly allows checks even when ``CC_USAGE_WIDGET_NO_REVEAL=1``.
* ``CC_USAGE_WIDGET_NO_REVEAL=1``: skips network I/O (and real home-dir cache
  reads) unless ``BELKINS_MOCK_UPDATE_VERSION`` is set, ``BELKINS_UPDATE_CHECK``
  is explicitly enabled, or a custom ``transport`` is injected.
* ``CC_USAGE_WIDGET_UPDATE_CHECK``: overrides :data:`UPDATE_CHECK_PATH`.

Privacy & durability invariants
-------------------------------
* Zero credentials, OAuth tokens, API keys, emails, or workspace paths are ever
  sent in requests, logged, rendered, or written to ``update_check.json``.
* ``update_check.json`` is written atomically via ``mkstemp``
  (``.update_check.json.*.tmp.json``) + ``0o600`` + ``fsync`` + ``os.replace``.
"""

from __future__ import annotations

import json
import math
import os
import re
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from importlib import metadata as importlib_metadata
from pathlib import Path
from typing import Any, Final, NamedTuple

from .contracts import (
    APP_BRAND,
    APP_REPO,
    UPDATE_CHECK_FAILURE_TTL_SECONDS,
    UPDATE_CHECK_PATH,
    UPDATE_CHECK_TTL_SECONDS,
    WIDGET_VERSION,
)

__all__ = [
    # constants
    "APP_BRAND",
    "WIDGET_VERSION",
    "APP_REPO",
    "UPDATE_CHECK_PATH",
    "UPDATE_CHECK_TTL_SECONDS",
    "UPDATE_CHECK_FAILURE_TTL_SECONDS",
    "GITHUB_LATEST_RELEASE_URL",
    "GITHUB_RELEASES_WEB_URL",
    "PYPI_CSWAP_URL",
    "ENV_UPDATE_CHECK",
    "ENV_MOCK_UPDATE_VERSION",
    "ENV_NO_REVEAL",
    "HTTP_TIMEOUT_SECONDS",
    # transport & version types
    "HttpResponse",
    "UrllibTransport",
    "ParsedVersion",
    "UpdateInfo",
    # semver helpers
    "parse_semver",
    "normalize_version",
    "is_newer_version",
    # update API
    "check_for_updates",
    "clear_update_cache",
    "format_cli_update_notice",
    "format_ui_update_headline",
    "update_info_to_dict",
    "UpdateMonitor",
]


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

GITHUB_LATEST_RELEASE_URL: Final[str] = (
    f"https://api.github.com/repos/{APP_REPO}/releases/latest"
)
GITHUB_RELEASES_WEB_URL: Final[str] = (
    f"https://github.com/{APP_REPO}/releases/latest"
)
PYPI_CSWAP_URL: Final[str] = "https://pypi.org/pypi/claude-swap/json"

ENV_UPDATE_CHECK: Final[str] = "BELKINS_UPDATE_CHECK"
ENV_MOCK_UPDATE_VERSION: Final[str] = "BELKINS_MOCK_UPDATE_VERSION"
ENV_NO_REVEAL: Final[str] = "CC_USAGE_WIDGET_NO_REVEAL"
ENV_UPDATE_CHECK_PATH: Final[str] = "CC_USAGE_WIDGET_UPDATE_CHECK"

HTTP_TIMEOUT_SECONDS: Final[float] = 2.5
CACHE_FILE_MODE: Final[int] = 0o600
CACHE_SCHEMA_VERSION: Final[int] = 1
CSWAP_CACHE_TTL_SECONDS: Final[float] = 86_400.0
_MAX_BODY_BYTES: Final[int] = 262_144

_DISABLED_VALUES: Final[frozenset[str]] = frozenset({"0", "false", "off", "no"})
_ENABLED_VALUES: Final[frozenset[str]] = frozenset({"1", "true", "on", "yes"})

_SEMVER_RE = re.compile(
    r"^\s*v?(\d+(?:\.\d+)*)"
    r"(?:[-_.]?(alpha|beta|preview|pre|rc|a|b|c)[-_.]?(\d+)?)?"
    r"(?:\+[A-Za-z0-9.-]+)?\s*$",
    re.IGNORECASE,
)
_PRE_RANKS: Final[Mapping[str, int]] = {
    "alpha": 0,
    "a": 0,
    "beta": 1,
    "b": 1,
    "preview": 2,
    "pre": 2,
    "rc": 2,
    "c": 2,
}
_FINAL_RANK: Final[int] = 3

# Privacy defense-in-depth scrubbers for external release metadata.
_EMAIL_RE = re.compile(r"[^\s@<>\"']+@[^\s@<>\"']+\.[^\s@<>\"']+")
_SECRET_RE = re.compile(
    r"\b(?:AIza[0-9A-Za-z_\-]{12,}|gh[pousr]_[0-9A-Za-z_]{12,}|"
    r"github_pat_[0-9A-Za-z_]{12,}|sk-[A-Za-z0-9_\-]{12,}|"
    r"Bearer\s+\S+)\b",
    re.IGNORECASE,
)
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]+")


def _log_noop(_message: str) -> None:
    return None


# ---------------------------------------------------------------------------
# Transport
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class HttpResponse:
    """Minimal HTTP response shape shared by tests and :class:`UrllibTransport`."""

    status: int
    headers: Mapping[str, str]
    body: bytes


class UrllibTransport:
    """Stdlib ``urllib.request`` GET transport with short timeout & size cap."""

    def get(
        self,
        url: str,
        headers: Mapping[str, str],
        timeout: float = HTTP_TIMEOUT_SECONDS,
    ) -> HttpResponse:
        req = urllib.request.Request(url, headers=dict(headers), method="GET")
        try:
            with urllib.request.urlopen(req, timeout=float(timeout)) as resp:
                status = int(getattr(resp, "status", 200) or 200)
                body = resp.read(_MAX_BODY_BYTES)
                resp_headers = dict(resp.headers.items()) if resp.headers else {}
                return HttpResponse(status=status, headers=resp_headers, body=body)
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read(_MAX_BODY_BYTES)
            except Exception:
                body = b""
            resp_headers = dict(exc.headers.items()) if exc.headers else {}
            return HttpResponse(status=int(exc.code), headers=resp_headers, body=body)


def _transport_get(
    transport: Any,
    url: str,
    headers: Mapping[str, str],
    timeout: float,
) -> HttpResponse | None:
    try:
        getter = getattr(transport, "get", None)
        if callable(getter):
            resp = getter(url, headers, timeout)
        elif callable(transport):
            resp = transport(url, headers, timeout)
        else:
            return None
    except Exception:
        return None
    if isinstance(resp, HttpResponse):
        return resp
    if isinstance(resp, tuple) and len(resp) >= 2:
        try:
            status = int(resp[0])
            raw_body = resp[1] if len(resp) == 2 else resp[2]
            body_bytes = (
                raw_body.encode("utf-8") if isinstance(raw_body, str) else bytes(raw_body or b"")
            )
            return HttpResponse(status=status, headers={}, body=body_bytes)
        except Exception:
            return None
    status_attr = getattr(resp, "status", None)
    body_attr = getattr(resp, "body", None)
    if status_attr is not None and body_attr is not None:
        try:
            body_bytes = (
                body_attr.encode("utf-8")
                if isinstance(body_attr, str)
                else bytes(body_attr)
            )
            return HttpResponse(
                status=int(status_attr),
                headers=dict(getattr(resp, "headers", None) or {}),
                body=body_bytes,
            )
        except Exception:
            return None
    return None


# ---------------------------------------------------------------------------
# Semver parsing & comparison
# ---------------------------------------------------------------------------


class ParsedVersion(NamedTuple):
    """Comparable semantic / PEP-440 version tuple.

    ``release`` is normalized to at least 3 numeric segments (so ``1.4`` and
    ``1.4.0`` compare equal while ``1.4.0.1 > 1.4.0``). ``pre_rank`` is
    :data:`_FINAL_RANK` (``3``) for final releases so ``1.5.0 > 1.5.0rc1``.
    """

    release: tuple[int, ...]
    pre_rank: int
    pre_number: int

    @property
    def is_prerelease(self) -> bool:
        return self.pre_rank < _FINAL_RANK


def parse_semver(version: Any) -> ParsedVersion | None:
    """Parse a semantic/PEP-440 version string, returning ``None`` if invalid.

    Accepts an optional leading ``v``/``V`` and optional prerelease tag
    (``-rc1``, ``b1``, ``-alpha.2``, ``pre1``, etc.). Rejects booleans,
    non-strings, empty strings, and malformed text.
    """
    if not isinstance(version, str):
        return None
    raw = version.strip()
    if not raw or len(raw) > 64:
        return None
    match = _SEMVER_RE.match(raw)
    if match is None:
        return None
    try:
        parts = [int(seg) for seg in match.group(1).split(".")]
    except ValueError:
        return None
    if not parts:
        return None
    while len(parts) > 3 and parts[-1] == 0:
        parts.pop()
    while len(parts) < 3:
        parts.append(0)
    pre_tag = match.group(2)
    if pre_tag is None:
        return ParsedVersion(tuple(parts), _FINAL_RANK, 0)
    pre_rank = _PRE_RANKS[pre_tag.lower()]
    pre_num = int(match.group(3) or 0)
    return ParsedVersion(tuple(parts), pre_rank, pre_num)


def normalize_version(version: Any) -> str | None:
    """Return a clean version string without leading ``v``, or ``None`` if invalid."""
    if parse_semver(version) is None:
        return None
    raw = str(version).strip()
    if raw and raw[0] in ("v", "V"):
        raw = raw[1:].strip()
    return raw or None


def is_newer_version(latest: Any, current: Any) -> bool:
    """Return ``True`` iff *latest* is strictly newer than *current*.

    Final-release installations never advertise prerelease versions
    (e.g. ``1.5.0-rc1`` or ``1.5.0b1`` will not trigger an update notice for
    someone running final ``1.4.0``). Installations already running a
    prerelease still hear about newer prereleases and the final release.
    """
    latest_v = parse_semver(latest)
    current_v = parse_semver(current)
    if latest_v is None or current_v is None:
        return False
    if latest_v.is_prerelease and not current_v.is_prerelease:
        return False
    return latest_v > current_v


# ---------------------------------------------------------------------------
# Frozen UpdateInfo contract & serialization
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class UpdateInfo:
    """Immutable result of one Belkins Usage Panel update check."""

    brand: str = APP_BRAND
    current_version: str = WIDGET_VERSION
    latest_version: str | None = None
    update_available: bool = False
    panel_update_available: bool = False
    engine_current_version: str | None = None
    engine_latest_version: str | None = None
    engine_update_available: bool = False
    release_url: str = GITHUB_RELEASES_WEB_URL
    release_name: str = ""
    checked_at: float = 0.0
    source: str = "offline"
    is_mock: bool = False


def update_info_to_dict(info: UpdateInfo) -> dict[str, Any]:
    """Serialize *info* into a plain JSON-safe dict."""
    return {
        "brand": info.brand,
        "current_version": info.current_version,
        "latest_version": info.latest_version,
        "update_available": bool(info.update_available),
        "panel_update_available": bool(info.panel_update_available),
        "engine_current_version": info.engine_current_version,
        "engine_latest_version": info.engine_latest_version,
        "engine_update_available": bool(info.engine_update_available),
        "release_url": info.release_url,
        "release_name": info.release_name,
        "checked_at": float(info.checked_at),
        "source": info.source,
        "is_mock": bool(info.is_mock),
    }


def format_cli_update_notice(info: UpdateInfo | None) -> str | None:
    """Format a single Belkins Usage Panel CLI update notice, or ``None``."""
    if info is None or not info.update_available:
        return None
    brand = info.brand or APP_BRAND
    cur = normalize_version(info.current_version) or WIDGET_VERSION
    if info.panel_update_available or info.is_mock:
        latest = normalize_version(info.latest_version)
        if not latest:
            return None
        return (
            f"A newer version of {brand} is available (v{latest}). "
            f"You are using v{cur}. Run `bswap update` to update."
        )
    if info.engine_update_available:
        eng_latest = normalize_version(info.engine_latest_version)
        if not eng_latest:
            return None
        eng_cur = normalize_version(info.engine_current_version) or "unknown"
        eng_cur_label = f"v{eng_cur}" if eng_cur != "unknown" else "unknown"
        return (
            f"A newer version of {brand} is available (v{cur} · runtime v{eng_latest}). "
            f"You are using v{cur} (runtime {eng_cur_label}). Run `bswap update` to update."
        )
    return None


def format_ui_update_headline(info: UpdateInfo | None) -> str:
    """Format a concise menu-bar UI headline for an available update."""
    if info is None or not info.update_available:
        return ""
    brand = info.brand or APP_BRAND
    if info.panel_update_available or info.is_mock:
        latest = normalize_version(info.latest_version)
        if latest:
            return f"{brand} v{latest} Ready"
    return f"{brand} Update Ready"


# ---------------------------------------------------------------------------
# Sanitization & atomic cache helpers
# ---------------------------------------------------------------------------


def _sanitize_text(value: Any, *, max_len: int = 100) -> str:
    if not isinstance(value, str):
        return ""
    text = _CTRL_RE.sub(" ", value)
    text = _EMAIL_RE.sub("", text)
    text = _SECRET_RE.sub("", text)
    text = " ".join(text.split())
    if len(text) > max_len:
        text = text[: max(1, max_len - 1)].rstrip() + "…"
    return text


def _sanitize_release_url(value: Any) -> str:
    """Accept only clean ``https://github.com/...`` URLs (no userinfo/query)."""
    if not isinstance(value, str):
        return GITHUB_RELEASES_WEB_URL
    raw = value.strip()
    if not raw or len(raw) > 256:
        return GITHUB_RELEASES_WEB_URL
    try:
        parsed = urllib.parse.urlsplit(raw)
    except ValueError:
        return GITHUB_RELEASES_WEB_URL
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or host != "github.com":
        return GITHUB_RELEASES_WEB_URL
    if parsed.username or parsed.password:
        return GITHUB_RELEASES_WEB_URL
    path = _CTRL_RE.sub("", parsed.path or "")
    if not path.startswith(f"/{APP_REPO}/") or "@" in path:
        return GITHUB_RELEASES_WEB_URL
    return f"https://github.com{path}"


def _resolve_cache_path(
    cache_path: Path | None,
    env_map: Mapping[str, str],
) -> Path:
    if cache_path is not None:
        return Path(cache_path)
    raw_env = str(env_map.get(ENV_UPDATE_CHECK_PATH, "") or "").strip()
    if raw_env:
        return Path(raw_env).expanduser()
    return UPDATE_CHECK_PATH


def _default_cswap_cache_path() -> Path:
    try:
        if "claude_swap" in sys.modules and sys.modules["claude_swap"] is None:
            raise ImportError("claude_swap masked")
        from claude_swap import paths as cswap_paths  # noqa: PLC0415

        return Path(cswap_paths.get_backup_root()) / "cache" / "update_check.json"
    except Exception:
        return Path.home() / ".claude-swap-backup" / "cache" / "update_check.json"


def _detect_engine_version(
    engine_version_fn: Callable[[], str | None] | None = None,
    *,
    allow_metadata: bool = True,
) -> str | None:
    """Return the installed ``claude-swap`` runtime version, or ``None``."""
    if engine_version_fn is not None:
        try:
            return normalize_version(engine_version_fn())
        except Exception:
            return None
    if "claude_swap" in sys.modules:
        mod = sys.modules["claude_swap"]
        if mod is None:
            return None
        ver = normalize_version(getattr(mod, "__version__", None))
        if ver:
            return ver
    if not allow_metadata:
        return None
    try:
        ver = normalize_version(importlib_metadata.version("claude-swap"))
        if ver:
            return ver
    except Exception:
        pass
    try:
        import claude_swap as cswap_pkg  # noqa: PLC0415

        return normalize_version(getattr(cswap_pkg, "__version__", None))
    except Exception:
        return None


def _read_cswap_cached_latest(
    path: Path | None,
    *,
    now: float,
    ttl_seconds: float = CSWAP_CACHE_TTL_SECONDS,
) -> str | None:
    """Read upstream ``claude-swap``'s update cache read-only if fresh."""
    if path is None:
        return None
    try:
        if not path.is_file() or path.is_symlink():
            return None
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(raw, Mapping):
        return None
    ts = raw.get("timestamp")
    if isinstance(ts, bool) or not isinstance(ts, (int, float)):
        return None
    age = float(now) - float(ts)
    if not math.isfinite(age) or age < 0.0 or age >= ttl_seconds:
        return None
    return normalize_version(raw.get("data"))


def _read_cache_entry(path: Path) -> dict[str, Any] | None:
    try:
        if not path.is_file() or path.is_symlink():
            return None
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(raw, dict):
        return None
    ts = raw.get("checked_at")
    if isinstance(ts, bool) or not isinstance(ts, (int, float)):
        return None
    if not math.isfinite(float(ts)):
        return None
    return raw


def _atomic_write_cache(
    path: Path,
    payload: Mapping[str, Any],
    *,
    log: Callable[[str], None] = _log_noop,
) -> bool:
    """Atomically write *payload* to *path* at mode ``0o600``. Never raises."""
    tmp_path: Path | None = None
    try:
        encoded = json.dumps(dict(payload), indent=2, sort_keys=True).encode("utf-8")
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=".update_check.json.",
            suffix=".tmp.json",
            dir=str(path.parent),
        )
        tmp_path = Path(tmp_name)
        try:
            try:
                os.fchmod(fd, CACHE_FILE_MODE)
            except (AttributeError, OSError):
                os.chmod(tmp_path, CACHE_FILE_MODE)
            os.write(fd, encoded)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.chmod(tmp_path, CACHE_FILE_MODE)
        os.replace(tmp_path, path)
        tmp_path = None
        return True
    except Exception as exc:
        log(f"update cache write failed: {type(exc).__name__}")
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
        return False


def clear_update_cache(path: Path | None = None) -> None:
    """Delete the cached update-check file so the next check fetches fresh data."""
    target = UPDATE_CHECK_PATH if path is None else Path(path)
    try:
        target.unlink(missing_ok=True)
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Remote fetchers (public, unauthenticated, short-timeout, never raise)
# ---------------------------------------------------------------------------


def _fetch_github_latest(
    transport: Any,
    *,
    current_version: str,
    timeout: float,
) -> tuple[bool, str | None, str, str]:
    """Return ``(ok, latest_version, release_url, release_name)``."""
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": f"Belkins-Usage-Panel/{current_version}",
    }
    resp = _transport_get(transport, GITHUB_LATEST_RELEASE_URL, headers, timeout)
    if resp is None or resp.status != 200:
        return False, None, GITHUB_RELEASES_WEB_URL, ""
    try:
        data = json.loads(resp.body.decode("utf-8", errors="replace"))
    except Exception:
        return False, None, GITHUB_RELEASES_WEB_URL, ""
    if not isinstance(data, Mapping):
        return False, None, GITHUB_RELEASES_WEB_URL, ""
    if bool(data.get("draft", False)):
        return False, None, GITHUB_RELEASES_WEB_URL, ""
    tag = normalize_version(data.get("tag_name"))
    if tag is None:
        return False, None, GITHUB_RELEASES_WEB_URL, ""
    # GitHub /releases/latest already filters prereleases, but honor the flag defensively.
    if bool(data.get("prerelease", False)):
        cur_parsed = parse_semver(current_version)
        if cur_parsed is not None and not cur_parsed.is_prerelease:
            return True, None, GITHUB_RELEASES_WEB_URL, ""
    release_url = _sanitize_release_url(data.get("html_url"))
    release_name = _sanitize_text(data.get("name"), max_len=100)
    return True, tag, release_url, release_name


def _fetch_pypi_cswap_latest(
    transport: Any,
    *,
    current_version: str,
    timeout: float,
) -> str | None:
    headers = {
        "Accept": "application/json",
        "User-Agent": f"Belkins-Usage-Panel/{current_version}",
    }
    resp = _transport_get(transport, PYPI_CSWAP_URL, headers, timeout)
    if resp is None or resp.status != 200:
        return None
    try:
        data = json.loads(resp.body.decode("utf-8", errors="replace"))
    except Exception:
        return None
    if not isinstance(data, Mapping):
        return None
    info = data.get("info")
    if not isinstance(info, Mapping):
        return None
    return normalize_version(info.get("version"))


# ---------------------------------------------------------------------------
# Core update check API
# ---------------------------------------------------------------------------


def _build_info(
    *,
    current_version: str,
    latest_version: str | None,
    engine_current_version: str | None,
    engine_latest_version: str | None,
    release_url: str,
    release_name: str,
    checked_at: float,
    source: str,
    is_mock: bool = False,
) -> UpdateInfo:
    panel_avail = is_newer_version(latest_version, current_version)
    engine_avail = is_newer_version(engine_latest_version, engine_current_version)
    update_avail = bool(panel_avail or engine_avail or is_mock)
    return UpdateInfo(
        brand=APP_BRAND,
        current_version=current_version,
        latest_version=latest_version,
        update_available=update_avail,
        panel_update_available=bool(panel_avail or is_mock),
        engine_current_version=engine_current_version,
        engine_latest_version=engine_latest_version,
        engine_update_available=engine_avail,
        release_url=_sanitize_release_url(release_url),
        release_name=_sanitize_text(release_name, max_len=100),
        checked_at=float(checked_at),
        source=source,
        is_mock=is_mock,
    )


def _mock_info_from_env(
    env_map: Mapping[str, str],
    *,
    current_version: str,
    engine_version_fn: Callable[[], str | None] | None,
    now: float,
) -> UpdateInfo | None:
    raw_mock = str(env_map.get(ENV_MOCK_UPDATE_VERSION, "") or "").strip()
    if not raw_mock:
        return None
    mock_ver = normalize_version(raw_mock)
    if mock_ver is None:
        return None
    # Pure in-memory engine version read when mocking — zero disk/network I/O.
    eng_cur = _detect_engine_version(engine_version_fn, allow_metadata=False)
    return UpdateInfo(
        brand=APP_BRAND,
        current_version=current_version,
        latest_version=mock_ver,
        update_available=True,
        panel_update_available=True,
        engine_current_version=eng_cur,
        engine_latest_version=None,
        engine_update_available=False,
        release_url=f"https://github.com/{APP_REPO}/releases/tag/v{mock_ver}",
        release_name=f"{APP_BRAND} v{mock_ver}",
        checked_at=float(now),
        source="mock",
        is_mock=True,
    )


def _check_enabled_flag(
    env_map: Mapping[str, str],
    *,
    enabled: bool,
) -> tuple[bool, bool]:
    """Return ``(is_enabled, explicitly_forced_by_env)``."""
    raw_flag = str(env_map.get(ENV_UPDATE_CHECK, "") or "").strip().lower()
    if raw_flag in _DISABLED_VALUES:
        return False, False
    if raw_flag in _ENABLED_VALUES:
        return True, True
    return bool(enabled), False


def check_for_updates(
    *,
    force: bool = False,
    enabled: bool = True,
    current_version: str = WIDGET_VERSION,
    cache_path: Path | None = None,
    cswap_cache_path: Path | None = None,
    transport: Any | None = None,
    clock: Callable[[], float] | None = None,
    env: Mapping[str, str] | None = None,
    engine_version_fn: Callable[[], str | None] | None = None,
    ttl_seconds: float = UPDATE_CHECK_TTL_SECONDS,
    failure_ttl_seconds: float = UPDATE_CHECK_FAILURE_TTL_SECONDS,
    timeout: float = HTTP_TIMEOUT_SECONDS,
    log: Callable[[str], None] = _log_noop,
) -> UpdateInfo:
    """Check whether a newer Belkins Usage Panel (or runtime) release is ready.

    Never raises. Honors mock override, disable switches, test-safety offline
    guard, 6h success cache TTL, and 30m failure backoff TTL.
    """
    env_map: Mapping[str, str] = os.environ if env is None else env
    now_fn = time.time if clock is None else clock
    try:
        now = float(now_fn())
    except Exception:
        now = time.time()
    cur_ver = normalize_version(current_version) or WIDGET_VERSION

    # 1. Instant preview/mock override: zero network & zero disk I/O.
    mock_info = _mock_info_from_env(
        env_map,
        current_version=cur_ver,
        engine_version_fn=engine_version_fn,
        now=now,
    )
    if mock_info is not None:
        return mock_info

    # 2. Explicit disable check (BELKINS_UPDATE_CHECK=0 or setting off).
    is_enabled, explicit_env_on = _check_enabled_flag(env_map, enabled=enabled)
    if not is_enabled:
        eng_cur = _detect_engine_version(engine_version_fn, allow_metadata=False)
        return UpdateInfo(
            brand=APP_BRAND,
            current_version=cur_ver,
            latest_version=None,
            update_available=False,
            panel_update_available=False,
            engine_current_version=eng_cur,
            engine_latest_version=None,
            engine_update_available=False,
            release_url=GITHUB_RELEASES_WEB_URL,
            release_name="",
            checked_at=now,
            source="disabled",
            is_mock=False,
        )

    no_reveal = str(env_map.get(ENV_NO_REVEAL, "") or "").strip() == "1"
    resolved_cache = _resolve_cache_path(cache_path, env_map)
    resolved_cswap_cache = (
        Path(cswap_cache_path)
        if cswap_cache_path is not None
        else (None if no_reveal and not explicit_env_on and transport is None else _default_cswap_cache_path())
    )
    eng_cur = _detect_engine_version(
        engine_version_fn,
        allow_metadata=(not no_reveal or explicit_env_on or transport is not None),
    )

    # 3. Fresh cache hit (skipped when force=True).
    if not force:
        cached = _read_cache_entry(resolved_cache)
        if cached is not None:
            checked_at = float(cached["checked_at"])
            cached_ok = bool(cached.get("ok", False))
            ttl = float(ttl_seconds if cached_ok else failure_ttl_seconds)
            age = now - checked_at
            if 0.0 <= age < ttl:
                cached_latest = normalize_version(cached.get("latest_version"))
                cached_eng = normalize_version(cached.get("engine_latest_version"))
                if cached_eng is None:
                    cached_eng = _read_cswap_cached_latest(resolved_cswap_cache, now=now)
                return _build_info(
                    current_version=cur_ver,
                    latest_version=cached_latest,
                    engine_current_version=eng_cur,
                    engine_latest_version=cached_eng,
                    release_url=str(cached.get("release_url") or GITHUB_RELEASES_WEB_URL),
                    release_name=str(cached.get("release_name") or ""),
                    checked_at=checked_at,
                    source="cache",
                    is_mock=False,
                )

    # 4. Test-safety offline guard: avoid live network I/O under CC_USAGE_WIDGET_NO_REVEAL=1.
    if no_reveal and not explicit_env_on and transport is None:
        cswap_cached = _read_cswap_cached_latest(resolved_cswap_cache, now=now)
        return _build_info(
            current_version=cur_ver,
            latest_version=None,
            engine_current_version=eng_cur,
            engine_latest_version=cswap_cached,
            release_url=GITHUB_RELEASES_WEB_URL,
            release_name="",
            checked_at=now,
            source="engine" if is_newer_version(cswap_cached, eng_cur) else "offline",
            is_mock=False,
        )

    # 5. Online lookup (GitHub Releases + read-only cswap cache / PyPI fallback).
    active_transport = UrllibTransport() if transport is None else transport
    gh_ok, gh_latest, release_url, release_name = _fetch_github_latest(
        active_transport,
        current_version=cur_ver,
        timeout=timeout,
    )

    cswap_cached = _read_cswap_cached_latest(resolved_cswap_cache, now=now)
    if force and eng_cur is not None:
        pypi_latest = _fetch_pypi_cswap_latest(
            active_transport,
            current_version=cur_ver,
            timeout=timeout,
        )
        eng_latest = pypi_latest or cswap_cached
    else:
        eng_latest = cswap_cached
        if eng_latest is None and eng_cur is not None:
            eng_latest = _fetch_pypi_cswap_latest(
                active_transport,
                current_version=cur_ver,
                timeout=timeout,
            )

    cache_payload: dict[str, Any] = {
        "schema_version": CACHE_SCHEMA_VERSION,
        "checked_at": now,
        "ok": bool(gh_ok),
        "latest_version": gh_latest,
        "release_url": _sanitize_release_url(release_url),
        "release_name": _sanitize_text(release_name, max_len=100),
        "engine_latest_version": eng_latest,
    }
    _atomic_write_cache(resolved_cache, cache_payload, log=log)

    panel_avail = is_newer_version(gh_latest, cur_ver)
    engine_avail = is_newer_version(eng_latest, eng_cur)
    if panel_avail:
        source = "github"
    elif engine_avail:
        source = "engine"
    elif gh_ok:
        source = "github"
    else:
        source = "offline"

    return _build_info(
        current_version=cur_ver,
        latest_version=gh_latest,
        engine_current_version=eng_cur,
        engine_latest_version=eng_latest,
        release_url=release_url,
        release_name=release_name,
        checked_at=now,
        source=source,
        is_mock=False,
    )


# ---------------------------------------------------------------------------
# Background-worker monitor (mirrors AntigravityMonitor)
# ---------------------------------------------------------------------------


class UpdateMonitor:
    """Thread-safe, TTL-paced update monitor for :class:`BackgroundWorker`.

    * :meth:`snapshot` never performs network I/O (returns mock, in-memory
      state, or fresh on-disk cache).
    * :meth:`refresh` respects ``ttl_seconds`` (6h) after a successful check and
      ``failure_ttl_seconds`` (30m) after an offline failure unless
      ``force=True``.
    """

    def __init__(
        self,
        *,
        settings: Callable[[], Mapping[str, Any]] | None = None,
        cache_path: Path | None = None,
        cswap_cache_path: Path | None = None,
        current_version: str = WIDGET_VERSION,
        transport: Any | None = None,
        clock: Callable[[], float] | None = None,
        env: Mapping[str, str] | None = None,
        engine_version_fn: Callable[[], str | None] | None = None,
        ttl_seconds: float = UPDATE_CHECK_TTL_SECONDS,
        failure_ttl_seconds: float = UPDATE_CHECK_FAILURE_TTL_SECONDS,
        timeout: float = HTTP_TIMEOUT_SECONDS,
        log: Callable[[str], None] = _log_noop,
    ) -> None:
        self._settings = settings
        self._cache_path = cache_path
        self._cswap_cache_path = cswap_cache_path
        self._current_version = normalize_version(current_version) or WIDGET_VERSION
        self._transport = transport
        self._clock = time.time if clock is None else clock
        self._env = env
        self._engine_version_fn = engine_version_fn
        self._ttl_seconds = float(ttl_seconds)
        self._failure_ttl_seconds = float(failure_ttl_seconds)
        self._timeout = float(timeout)
        self._log = log
        self._lock = threading.Lock()
        self._last: UpdateInfo | None = None
        self._last_checked_at: float = -1.0
        self._last_ok: bool = False

    def _is_enabled(self) -> bool:
        if self._settings is None:
            return True
        try:
            cfg = self._settings()
            if isinstance(cfg, Mapping):
                return bool(cfg.get("update_check_enabled", True))
        except Exception:
            pass
        return True

    def _env_map(self) -> Mapping[str, str]:
        return os.environ if self._env is None else self._env

    def snapshot(self) -> UpdateInfo | None:
        """Return the latest known :class:`UpdateInfo` without network I/O."""
        env_map = self._env_map()
        now = float(self._clock())
        mock = _mock_info_from_env(
            env_map,
            current_version=self._current_version,
            engine_version_fn=self._engine_version_fn,
            now=now,
        )
        if mock is not None:
            return mock

        is_enabled, _ = _check_enabled_flag(env_map, enabled=self._is_enabled())
        if not is_enabled:
            return None

        with self._lock:
            if self._last is not None:
                return self._last

        # Cold read of on-disk cache only (zero network).
        resolved_cache = _resolve_cache_path(self._cache_path, env_map)
        cached = _read_cache_entry(resolved_cache)
        if cached is None:
            return None
        checked_at = float(cached["checked_at"])
        cached_ok = bool(cached.get("ok", False))
        ttl = self._ttl_seconds if cached_ok else self._failure_ttl_seconds
        age = now - checked_at
        if not (0.0 <= age < ttl):
            return None
        eng_cur = _detect_engine_version(self._engine_version_fn, allow_metadata=False)
        info = _build_info(
            current_version=self._current_version,
            latest_version=normalize_version(cached.get("latest_version")),
            engine_current_version=eng_cur,
            engine_latest_version=normalize_version(cached.get("engine_latest_version")),
            release_url=str(cached.get("release_url") or GITHUB_RELEASES_WEB_URL),
            release_name=str(cached.get("release_name") or ""),
            checked_at=checked_at,
            source="cache",
            is_mock=False,
        )
        with self._lock:
            self._last = info
            self._last_checked_at = checked_at
            self._last_ok = cached_ok
        return info

    def refresh(self, *, force: bool = False) -> UpdateInfo:
        """Refresh update status off the main thread, respecting TTL pacing."""
        env_map = self._env_map()
        now = float(self._clock())

        mock = _mock_info_from_env(
            env_map,
            current_version=self._current_version,
            engine_version_fn=self._engine_version_fn,
            now=now,
        )
        if mock is not None:
            with self._lock:
                self._last = mock
                self._last_checked_at = now
                self._last_ok = True
            return mock

        enabled = self._is_enabled()
        is_enabled, _ = _check_enabled_flag(env_map, enabled=enabled)
        if not is_enabled:
            info = check_for_updates(
                force=False,
                enabled=False,
                current_version=self._current_version,
                cache_path=self._cache_path,
                cswap_cache_path=self._cswap_cache_path,
                transport=self._transport,
                clock=lambda: now,
                env=env_map,
                engine_version_fn=self._engine_version_fn,
                ttl_seconds=self._ttl_seconds,
                failure_ttl_seconds=self._failure_ttl_seconds,
                timeout=self._timeout,
                log=self._log,
            )
            with self._lock:
                self._last = None
                self._last_checked_at = -1.0
                self._last_ok = False
            return info

        if not force:
            with self._lock:
                last = self._last
                last_at = self._last_checked_at
                last_ok = self._last_ok
            if last is not None and not last.is_mock and last_at >= 0.0:
                ttl = self._ttl_seconds if last_ok else self._failure_ttl_seconds
                age = now - last_at
                if 0.0 <= age < ttl:
                    return last

        info = check_for_updates(
            force=force,
            enabled=enabled,
            current_version=self._current_version,
            cache_path=self._cache_path,
            cswap_cache_path=self._cswap_cache_path,
            transport=self._transport,
            clock=lambda: now,
            env=env_map,
            engine_version_fn=self._engine_version_fn,
            ttl_seconds=self._ttl_seconds,
            failure_ttl_seconds=self._failure_ttl_seconds,
            timeout=self._timeout,
            log=self._log,
        )
        ok = info.source in {"github", "engine", "mock"} or (
            info.source == "cache" and info.latest_version is not None
        )
        with self._lock:
            self._last = info
            self._last_checked_at = info.checked_at if info.checked_at > 0 else now
            self._last_ok = ok
        return info
