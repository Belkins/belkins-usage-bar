"""Comprehensive unit & privacy tests for Belkins Usage Panel updater core.

Covers:
  1. `contracts.py`: `APP_BRAND`, `WIDGET_VERSION`, `APP_REPO`,
     `UPDATE_CHECK_PATH`, `UPDATE_CHECK_TTL_SECONDS`,
     `UPDATE_CHECK_FAILURE_TTL_SECONDS`, and `SETTINGS_DEFAULTS["update_check_enabled"]`.
  2. `updater.py`:
     - `parse_semver`, `normalize_version`, `is_newer_version` (leading `v`,
       final vs prerelease `-rc1`/`b1`, equal, older, 2-part vs 3-part vs 4-part,
       build metadata, malformed/non-string inputs).
     - `BELKINS_MOCK_UPDATE_VERSION` instant preview with ZERO network & disk I/O.
     - `BELKINS_UPDATE_CHECK=0/false/off/no` disable mode & `enabled=False`.
     - `CC_USAGE_WIDGET_NO_REVEAL=1` offline test-safety guard (and `BELKINS_UPDATE_CHECK=1` override).
     - GitHub Releases live parse, 6h success cache hit, 30m failure backoff,
       `0o600` file permissions, atomic write hygiene, and `clear_update_cache()`.
     - Engine-only update (`claude-swap` via read-only cache & PyPI fallback)
       and combined panel + engine update formatting (zero raw `claude-swap`/`cswap` leaks).
     - `UpdateMonitor` cold `snapshot()`, TTL pacing, `force=True`, disable toggle,
       and `BELKINS_MOCK_UPDATE_VERSION` immediate preview.
     - Privacy canary: planted secrets, API keys, OAuth tokens, and emails in
       mock release payloads/URLs never leak into `update_check.json` or formatted notices.
  3. Packaging & ignore hygiene: `.gitignore` and `package.sh` leak-guard regex
     include `update_check.json`.

Run directly (bare stdlib Python with warnings as errors)::

    CC_USAGE_WIDGET_NO_REVEAL=1 python3 -W error tests/test_updater_core.py
"""

from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
import traceback
from pathlib import Path
from typing import Any

os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cc_usage_widget import contracts  # noqa: E402
from cc_usage_widget import updater  # noqa: E402


class _FakeTransport:
    """Deterministic HTTP transport recording every requested URL & header set."""

    def __init__(self, routes: dict[str, updater.HttpResponse | Exception]) -> None:
        self._routes = dict(routes)
        self.calls: list[tuple[str, dict[str, str], float]] = []

    def get(self, url: str, headers: dict[str, str], timeout: float) -> updater.HttpResponse:
        self.calls.append((url, dict(headers), float(timeout)))
        for prefix, outcome in self._routes.items():
            if prefix in url:
                if isinstance(outcome, Exception):
                    raise outcome
                return outcome
        return updater.HttpResponse(404, {}, b"{}")


def _gh_release_response(
    tag: str,
    *,
    name: str = "",
    html_url: str | None = None,
    draft: bool = False,
    prerelease: bool = False,
    status: int = 200,
) -> updater.HttpResponse:
    url = html_url if html_url is not None else f"https://github.com/{contracts.APP_REPO}/releases/tag/{tag}"
    body = {
        "tag_name": tag,
        "name": name or f"Belkins Usage Panel {tag}",
        "html_url": url,
        "draft": draft,
        "prerelease": prerelease,
    }
    return updater.HttpResponse(status, {"content-type": "application/json"}, json.dumps(body).encode("utf-8"))


def _pypi_response(version: str, *, status: int = 200) -> updater.HttpResponse:
    body = {"info": {"version": version}}
    return updater.HttpResponse(status, {"content-type": "application/json"}, json.dumps(body).encode("utf-8"))


# ---------------------------------------------------------------------------
# 1. Contracts & settings exports
# ---------------------------------------------------------------------------


def test_contracts_exports_and_settings_defaults() -> None:
    assert contracts.APP_BRAND == "Belkins Usage Panel"
    assert contracts.WIDGET_VERSION == "1.6.1"
    assert contracts.APP_REPO == "Belkins/belkins-usage-bar"
    assert contracts.UPDATE_CHECK_PATH.name == "update_check.json"
    assert contracts.UPDATE_CHECK_TTL_SECONDS == 21_600.0
    assert contracts.UPDATE_CHECK_FAILURE_TTL_SECONDS == 1_800.0
    for name in (
        "APP_BRAND",
        "WIDGET_VERSION",
        "APP_REPO",
        "UPDATE_CHECK_PATH",
        "UPDATE_CHECK_TTL_SECONDS",
        "UPDATE_CHECK_FAILURE_TTL_SECONDS",
    ):
        assert name in contracts.__all__, name

    assert contracts.SETTINGS_DEFAULTS["update_check_enabled"] is True
    norm_default = contracts.normalize_settings(None)
    assert norm_default["update_check_enabled"] is True
    norm_off = contracts.normalize_settings({"update_check_enabled": False})
    assert norm_off["update_check_enabled"] is False
    norm_bad = contracts.normalize_settings({"update_check_enabled": "junk"})
    assert norm_bad["update_check_enabled"] is True


# ---------------------------------------------------------------------------
# 2. Semver parsing & comparison
# ---------------------------------------------------------------------------


def test_parse_semver_and_is_newer_version() -> None:
    p140 = updater.parse_semver("1.4.0")
    pv140 = updater.parse_semver("v1.4.0")
    p14 = updater.parse_semver("1.4")
    assert p140 is not None and p140 == pv140 == p14
    assert p140.release == (1, 4, 0)
    assert not p140.is_prerelease

    p_rc = updater.parse_semver("v1.5.0-rc1")
    p_beta = updater.parse_semver("1.5.0b1")
    assert p_rc is not None and p_rc.is_prerelease
    assert p_beta is not None and p_beta.is_prerelease
    assert p_rc > p_beta

    # Build metadata ignored, leading V normalized
    assert updater.parse_semver("V1.4.0+build.42") == p140
    assert updater.normalize_version("  v1.5.2 ") == "1.5.2"

    # Malformed & non-string rejected
    for bad in ("", "   ", "latest", "1.4.0-garbage", "v1.2.3.foo", None, 123, True):
        assert updater.parse_semver(bad) is None, bad
        assert updater.normalize_version(bad) is None, bad

    # Final vs final
    assert updater.is_newer_version("1.5.0", "1.4.0") is True
    assert updater.is_newer_version("v1.5.0", "1.4.0") is True
    assert updater.is_newer_version("1.4.1", "1.4.0") is True
    assert updater.is_newer_version("1.4.0.1", "1.4.0") is True
    assert updater.is_newer_version("1.4.0", "1.4.0") is False
    assert updater.is_newer_version("1.4", "1.4.0") is False
    assert updater.is_newer_version("1.3.9", "1.4.0") is False

    # Final installation ignores prereleases
    assert updater.is_newer_version("1.5.0-rc1", "1.4.0") is False
    assert updater.is_newer_version("1.5.0b1", "1.4.0") is False
    assert updater.is_newer_version("1.5.0-alpha.2", "1.4.0") is False

    # Prerelease installation sees newer prerelease and final
    assert updater.is_newer_version("1.5.0-rc1", "1.5.0b1") is True
    assert updater.is_newer_version("1.5.0", "1.5.0-rc1") is True
    assert updater.is_newer_version("1.5.0b1", "1.5.0-rc1") is False

    # Malformed never raises or triggers update
    assert updater.is_newer_version("not-a-ver", "1.4.0") is False
    assert updater.is_newer_version("1.5.0", "not-a-ver") is False


# ---------------------------------------------------------------------------
# 3. Mock mode, disable switches & NO_REVEAL offline guard
# ---------------------------------------------------------------------------


def test_mock_override_zero_network_and_zero_disk_io() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        cache = Path(tmp) / "update_check.json"
        transport = _FakeTransport(
            {"api.github.com": RuntimeError("network must not be called in mock mode")}
        )
        info = updater.check_for_updates(
            cache_path=cache,
            transport=transport,
            clock=lambda: 1_700_000_000.0,
            env={"BELKINS_MOCK_UPDATE_VERSION": "v1.5.0"},
        )
        assert info.brand == "Belkins Usage Panel"
        assert info.current_version == contracts.WIDGET_VERSION
        assert info.latest_version == "1.5.0"
        assert info.update_available is True
        assert info.panel_update_available is True
        assert info.is_mock is True
        assert info.source == "mock"
        assert info.release_url == f"https://github.com/{contracts.APP_REPO}/releases/tag/v1.5.0"
        assert transport.calls == []
        assert not cache.exists()

        notice = updater.format_cli_update_notice(info)
        assert notice == (
            f"A newer version of Belkins Usage Panel is available (v1.5.0). "
            f"You are using v{contracts.WIDGET_VERSION}. Run `bswap update` to update."
        )
        assert updater.format_ui_update_headline(info) == "Belkins Usage Panel v1.5.0 Ready"


def test_disable_env_and_enabled_false_skip_all_io() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        cache = Path(tmp) / "update_check.json"
        transport = _FakeTransport({"api.github.com": RuntimeError("must not hit network")})

        for flag_val in ("0", "false", "OFF", "no"):
            info = updater.check_for_updates(
                cache_path=cache,
                transport=transport,
                clock=lambda: 1_700_000_000.0,
                env={"BELKINS_UPDATE_CHECK": flag_val},
            )
            assert info.source == "disabled", flag_val
            assert info.update_available is False
            assert updater.format_cli_update_notice(info) is None
            assert updater.format_ui_update_headline(info) == ""

        info_off = updater.check_for_updates(
            enabled=False,
            cache_path=cache,
            transport=transport,
            clock=lambda: 1_700_000_000.0,
            env={},
        )
        assert info_off.source == "disabled"
        assert info_off.update_available is False
        assert transport.calls == []
        assert not cache.exists()


def test_no_reveal_offline_guard_avoids_network_and_cache_writes() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        cache = Path(tmp) / "update_check.json"
        # No injected transport + CC_USAGE_WIDGET_NO_REVEAL=1 -> must stay completely offline.
        info = updater.check_for_updates(
            cache_path=cache,
            transport=None,
            clock=lambda: 1_700_000_000.0,
            env={"CC_USAGE_WIDGET_NO_REVEAL": "1"},
            engine_version_fn=lambda: "1.3.0",
        )
        assert info.source == "offline"
        assert info.update_available is False
        assert not cache.exists()


# ---------------------------------------------------------------------------
# 4. GitHub Releases live parse, 6h cache hit, 30m backoff, 0o600 & clear
# ---------------------------------------------------------------------------


def test_github_release_fetch_cache_hit_0600_and_clear() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        cache = Path(tmp) / "update_check.json"
        now = [1_700_000_000.0]
        transport = _FakeTransport(
            {
                "api.github.com": _gh_release_response("v1.5.0", name="v1.5.0 — Branded Update"),
                "pypi.org": _pypi_response("1.3.0"),
            }
        )

        # First call hits GitHub + PyPI and writes 0o600 cache
        info1 = updater.check_for_updates(
            current_version="1.4.0",
            cache_path=cache,
            cswap_cache_path=Path(tmp) / "absent_cswap_cache.json",
            transport=transport,
            clock=lambda: now[0],
            env={},
            engine_version_fn=lambda: "1.3.0",
        )
        assert info1.source == "github"
        assert info1.update_available is True
        assert info1.panel_update_available is True
        assert info1.engine_update_available is False
        assert info1.latest_version == "1.5.0"
        assert info1.release_url == f"https://github.com/{contracts.APP_REPO}/releases/tag/v1.5.0"
        assert len(transport.calls) == 2
        gh_url, gh_headers, gh_timeout = transport.calls[0]
        assert gh_url == updater.GITHUB_LATEST_RELEASE_URL
        assert gh_headers.get("Accept") == "application/vnd.github+json"
        assert gh_headers.get("User-Agent") == "Belkins-Usage-Panel/1.4.0"
        assert "Authorization" not in gh_headers
        assert gh_timeout == updater.HTTP_TIMEOUT_SECONDS

        # Verify 0o600 permissions & no leftover tmp files
        assert cache.is_file()
        mode = stat.S_IMODE(cache.stat().st_mode)
        assert mode == 0o600, oct(mode)
        leftovers = [p.name for p in Path(tmp).iterdir() if ".tmp." in p.name]
        assert not leftovers, leftovers

        # Second call 5h later -> served from cache (zero new HTTP calls)
        now[0] += 5 * 3600.0
        info2 = updater.check_for_updates(
            current_version="1.4.0",
            cache_path=cache,
            cswap_cache_path=Path(tmp) / "absent_cswap_cache.json",
            transport=transport,
            clock=lambda: now[0],
            env={},
            engine_version_fn=lambda: "1.3.0",
        )
        assert info2.source == "cache"
        assert info2.update_available is True
        assert info2.latest_version == "1.5.0"
        assert len(transport.calls) == 2

        # After 6h TTL expires -> re-fetches
        now[0] += 2 * 3600.0
        info3 = updater.check_for_updates(
            current_version="1.4.0",
            cache_path=cache,
            cswap_cache_path=Path(tmp) / "absent_cswap_cache.json",
            transport=transport,
            clock=lambda: now[0],
            env={},
            engine_version_fn=lambda: "1.3.0",
        )
        assert info3.source == "github"
        assert len(transport.calls) == 4

        # clear_update_cache removes file cleanly and is idempotent
        updater.clear_update_cache(cache)
        assert not cache.exists()
        updater.clear_update_cache(cache)  # no-op when absent


def test_offline_failure_30m_backoff() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        cache = Path(tmp) / "update_check.json"
        now = [1_700_000_000.0]
        transport = _FakeTransport(
            {
                "api.github.com": ConnectionError("network unreachable"),
                "pypi.org": TimeoutError("timed out"),
            }
        )

        # First call fails offline and caches failure for 30m
        info1 = updater.check_for_updates(
            current_version="1.4.0",
            cache_path=cache,
            cswap_cache_path=Path(tmp) / "absent.json",
            transport=transport,
            clock=lambda: now[0],
            env={},
            engine_version_fn=lambda: "1.3.0",
        )
        assert info1.source == "offline"
        assert info1.update_available is False
        assert len(transport.calls) == 2

        # 20 minutes later -> inside 30m failure TTL, served from cache (no HTTP calls)
        now[0] += 20 * 60.0
        info2 = updater.check_for_updates(
            current_version="1.4.0",
            cache_path=cache,
            cswap_cache_path=Path(tmp) / "absent.json",
            transport=transport,
            clock=lambda: now[0],
            env={},
            engine_version_fn=lambda: "1.3.0",
        )
        assert info2.source == "cache"
        assert info2.update_available is False
        assert len(transport.calls) == 2

        # 15 more minutes later (35m total > 30m failure TTL) -> retries!
        now[0] += 15 * 60.0
        transport._routes["api.github.com"] = _gh_release_response("v1.5.1")
        info3 = updater.check_for_updates(
            current_version="1.4.0",
            cache_path=cache,
            cswap_cache_path=Path(tmp) / "absent.json",
            transport=transport,
            clock=lambda: now[0],
            env={},
            engine_version_fn=lambda: "1.3.0",
        )
        assert info3.source == "github"
        assert info3.update_available is True
        assert info3.latest_version == "1.5.1"
        assert len(transport.calls) == 4


# ---------------------------------------------------------------------------
# 5. Engine-only & combined panel+engine unified branding
# ---------------------------------------------------------------------------


def test_engine_only_and_combined_update_formatting() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        now = 1_700_000_000.0
        cache = Path(tmp) / "update_check.json"
        cswap_cache = Path(tmp) / "cswap_update_check.json"
        cswap_cache.write_text(
            json.dumps({"timestamp": now - 120.0, "data": "1.3.0"}),
            encoding="utf-8",
        )
        # Panel is current (1.4.0), engine is older (1.2.0 < 1.3.0)
        transport = _FakeTransport(
            {
                "api.github.com": _gh_release_response("v1.4.0"),
                "pypi.org": RuntimeError("cswap cache is fresh; PyPI must not be called"),
            }
        )
        info_eng = updater.check_for_updates(
            current_version="1.4.0",
            cache_path=cache,
            cswap_cache_path=cswap_cache,
            transport=transport,
            clock=lambda: now,
            env={},
            engine_version_fn=lambda: "1.2.0",
        )
        assert info_eng.update_available is True
        assert info_eng.panel_update_available is False
        assert info_eng.engine_update_available is True
        assert info_eng.engine_current_version == "1.2.0"
        assert info_eng.engine_latest_version == "1.3.0"
        assert info_eng.source == "engine"
        # Fresh cswap cache avoided PyPI call
        assert len(transport.calls) == 1

        notice_eng = updater.format_cli_update_notice(info_eng)
        assert notice_eng == (
            "A newer version of Belkins Usage Panel is available (v1.4.0 · runtime v1.3.0). "
            "You are using v1.4.0 (runtime v1.2.0). Run `bswap update` to update."
        )
        assert "claude-swap" not in notice_eng.lower()
        assert "cswap" not in notice_eng.lower()
        assert updater.format_ui_update_headline(info_eng) == "Belkins Usage Panel Update Ready"

        # Combined panel (1.5.0) + engine (1.3.0) -> unified single panel notice
        transport2 = _FakeTransport(
            {
                "api.github.com": _gh_release_response("v1.5.0"),
                "pypi.org": _pypi_response("1.3.0"),
            }
        )
        info_both = updater.check_for_updates(
            force=True,
            current_version="1.4.0",
            cache_path=cache,
            cswap_cache_path=Path(tmp) / "absent.json",
            transport=transport2,
            clock=lambda: now,
            env={},
            engine_version_fn=lambda: "1.2.0",
        )
        assert info_both.update_available is True
        assert info_both.panel_update_available is True
        assert info_both.engine_update_available is True
        assert info_both.source == "github"
        notice_both = updater.format_cli_update_notice(info_both)
        assert notice_both == (
            "A newer version of Belkins Usage Panel is available (v1.5.0). "
            "You are using v1.4.0. Run `bswap update` to update."
        )
        assert updater.format_ui_update_headline(info_both) == "Belkins Usage Panel v1.5.0 Ready"

        as_dict = updater.update_info_to_dict(info_both)
        assert as_dict["brand"] == "Belkins Usage Panel"
        assert as_dict["panel_update_available"] is True
        assert as_dict["engine_update_available"] is True
        assert json.loads(json.dumps(as_dict))["latest_version"] == "1.5.0"


# ---------------------------------------------------------------------------
# 6. UpdateMonitor TTL pacing, force=True, cold snapshot & mock mode
# ---------------------------------------------------------------------------


def test_update_monitor_ttl_pacing_and_force_refresh() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        cache = Path(tmp) / "update_check.json"
        now = [1_700_000_000.0]
        settings_state: dict[str, Any] = {"update_check_enabled": True}
        transport = _FakeTransport(
            {
                "api.github.com": _gh_release_response("v1.4.0"),
                "pypi.org": _pypi_response("1.3.0"),
            }
        )
        mon = updater.UpdateMonitor(
            settings=lambda: settings_state,
            cache_path=cache,
            cswap_cache_path=Path(tmp) / "absent.json",
            current_version="1.4.0",
            transport=transport,
            clock=lambda: now[0],
            env={},
            engine_version_fn=lambda: "1.3.0",
        )
        # Before first refresh, cold snapshot is None (no network)
        assert mon.snapshot() is None
        assert transport.calls == []

        # First refresh fetches live
        r1 = mon.refresh(force=False)
        assert r1.source == "github"
        assert r1.update_available is False
        assert len(transport.calls) == 2

        # Second refresh within 6h returns in-memory cached snapshot with zero calls
        now[0] += 3600.0
        r2 = mon.refresh(force=False)
        assert r2 is r1
        assert len(transport.calls) == 2

        # Force refresh bypasses TTL and picks up newly published release
        transport._routes["api.github.com"] = _gh_release_response("v1.6.0")
        r3 = mon.refresh(force=True)
        assert r3.latest_version == "1.6.0"
        assert r3.update_available is True
        assert len(transport.calls) == 4

        # Cold second monitor instance loads fresh disk cache via snapshot() with zero network
        mon2 = updater.UpdateMonitor(
            settings=lambda: settings_state,
            cache_path=cache,
            cswap_cache_path=Path(tmp) / "absent.json",
            current_version="1.4.0",
            transport=_FakeTransport({"api.github.com": RuntimeError("no network on snapshot")}),
            clock=lambda: now[0] + 60.0,
            env={},
            engine_version_fn=lambda: "1.3.0",
        )
        cold = mon2.snapshot()
        assert cold is not None
        assert cold.source == "cache"
        assert cold.latest_version == "1.6.0"
        assert cold.update_available is True

        # Disabling via settings clears snapshot and prevents network calls
        settings_state["update_check_enabled"] = False
        r_disabled = mon.refresh(force=True)
        assert r_disabled.source == "disabled"
        assert r_disabled.update_available is False
        assert mon.snapshot() is None
        assert len(transport.calls) == 4


# ---------------------------------------------------------------------------
# 7. Privacy canary & packaging/ignore audit
# ---------------------------------------------------------------------------


def test_privacy_canary_never_leaks_into_cache_or_notices() -> None:
    email_canary = "founder.secret@belkins-private.example"
    key_canary = "AIzaSySECRET_CANARY_KEY_9876543210"
    gh_token_canary = "ghp_SECRET_TOKEN_CANARY_1234567890"
    bearer_canary = "Bearer sk-ant-SECRET_OAUTH_99999999"

    with tempfile.TemporaryDirectory() as tmp:
        cache = Path(tmp) / "update_check.json"
        poisoned_url = (
            f"https://github.com/{contracts.APP_REPO}/releases/tag/v1.5.0"
            f"?token={gh_token_canary}&email={email_canary}"
        )
        poisoned_name = (
            f"Release v1.5.0 by {email_canary} key={key_canary} {bearer_canary}"
        )
        transport = _FakeTransport(
            {
                "api.github.com": _gh_release_response(
                    "v1.5.0",
                    name=poisoned_name,
                    html_url=poisoned_url,
                ),
                "pypi.org": _pypi_response("1.3.0"),
            }
        )
        info = updater.check_for_updates(
            current_version="1.4.0",
            cache_path=cache,
            cswap_cache_path=Path(tmp) / "absent.json",
            transport=transport,
            clock=lambda: 1_700_000_000.0,
            env={},
            engine_version_fn=lambda: "1.3.0",
        )
        assert info.update_available is True
        assert info.release_url == f"https://github.com/{contracts.APP_REPO}/releases/tag/v1.5.0"

        blob = (
            cache.read_text(encoding="utf-8")
            + repr(info)
            + json.dumps(updater.update_info_to_dict(info))
            + (updater.format_cli_update_notice(info) or "")
            + updater.format_ui_update_headline(info)
        )
        for canary in (email_canary, key_canary, gh_token_canary, bearer_canary):
            assert canary not in blob, f"Canary leaked: {canary}"


def test_gitignore_and_package_sh_guard_update_check_json() -> None:
    repo = Path(__file__).resolve().parents[1]
    gitignore = (repo / ".gitignore").read_text(encoding="utf-8")
    assert "update_check.json" in gitignore.splitlines(), ".gitignore missing update_check.json"

    pkg_sh = (repo / "package.sh").read_text(encoding="utf-8")
    assert r"update_check\.json" in pkg_sh, "package.sh leak guard missing update_check.json"


def test_corrupt_cache_non_github_url_prerelease_and_masked_cswap() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        now = [1_700_000_000.0]
        cache = Path(tmp) / "update_check.json"

        # Corrupt JSON cache -> ignored cleanly and replaced
        cache.write_text("{not valid json", encoding="utf-8")
        transport = _FakeTransport(
            {
                "api.github.com": _gh_release_response(
                    "v1.5.0",
                    html_url="https://evil.example/phishing",
                ),
            }
        )
        sentinel = object()
        orig_cswap = sys.modules.get("claude_swap", sentinel)
        sys.modules["claude_swap"] = None  # type: ignore[assignment]
        try:
            info = updater.check_for_updates(
                current_version="1.4.0",
                cache_path=cache,
                cswap_cache_path=Path(tmp) / "absent.json",
                transport=transport,
                clock=lambda: now[0],
                env={},
            )
        finally:
            if orig_cswap is sentinel:
                sys.modules.pop("claude_swap", None)
            else:
                sys.modules["claude_swap"] = orig_cswap  # type: ignore[assignment]

        assert info.update_available is True
        assert info.engine_current_version is None
        assert info.release_url == updater.GITHUB_RELEASES_WEB_URL

        # Prerelease & draft releases on GitHub never trigger notice on final 1.4.0
        t_pre = _FakeTransport(
            {"api.github.com": _gh_release_response("v1.5.0-rc1", prerelease=True)}
        )
        info_pre = updater.check_for_updates(
            force=True,
            current_version="1.4.0",
            cache_path=cache,
            cswap_cache_path=Path(tmp) / "absent.json",
            transport=t_pre,
            clock=lambda: now[0],
            env={},
            engine_version_fn=lambda: "1.3.0",
        )
        assert info_pre.update_available is False

        t_draft = _FakeTransport(
            {"api.github.com": _gh_release_response("v1.5.0", draft=True)}
        )
        info_draft = updater.check_for_updates(
            force=True,
            current_version="1.4.0",
            cache_path=cache,
            cswap_cache_path=Path(tmp) / "absent.json",
            transport=t_draft,
            clock=lambda: now[0],
            env={},
            engine_version_fn=lambda: "1.3.0",
        )
        assert info_draft.update_available is False
        assert info_draft.source == "offline"

        # Rate-limited HTTP 403 -> graceful offline result, never raises
        t_403 = _FakeTransport(
            {"api.github.com": updater.HttpResponse(403, {}, b'{"message":"rate limit"}')}
        )
        info_403 = updater.check_for_updates(
            force=True,
            current_version="1.4.0",
            cache_path=cache,
            cswap_cache_path=Path(tmp) / "absent.json",
            transport=t_403,
            clock=lambda: now[0],
            env={},
            engine_version_fn=lambda: "1.3.0",
        )
        assert info_403.source == "offline"
        assert info_403.update_available is False


def test_update_monitor_failure_backoff_and_mock_preview() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        now = [1_700_000_000.0]
        cache = Path(tmp) / "update_check.json"
        t_fail = _FakeTransport({"api.github.com": TimeoutError("offline")})
        mon = updater.UpdateMonitor(
            cache_path=cache,
            cswap_cache_path=Path(tmp) / "absent.json",
            current_version="1.4.0",
            transport=t_fail,
            clock=lambda: now[0],
            env={},
            engine_version_fn=lambda: None,
        )
        r1 = mon.refresh()
        assert r1.source == "offline"
        assert len(t_fail.calls) == 1

        # Inside 30m backoff -> no new network call
        now[0] += 10 * 60.0
        r2 = mon.refresh()
        assert r2 is r1
        assert len(t_fail.calls) == 1

        # Past 30m backoff -> retries cleanly
        now[0] += 25 * 60.0
        t_fail._routes["api.github.com"] = _gh_release_response("v1.5.0")
        r3 = mon.refresh()
        assert r3.source == "github"
        assert r3.update_available is True
        assert len(t_fail.calls) == 2

        # Mock monitor returns synthetic preview immediately in snapshot() & refresh()
        mon_mock = updater.UpdateMonitor(
            cache_path=Path(tmp) / "never_created.json",
            transport=_FakeTransport({"api.github.com": RuntimeError("no network")}),
            clock=lambda: now[0],
            env={"BELKINS_MOCK_UPDATE_VERSION": "1.5.0"},
        )
        snap = mon_mock.snapshot()
        assert snap is not None and snap.is_mock is True and snap.latest_version == "1.5.0"
        ref = mon_mock.refresh()
        assert ref.is_mock is True and ref.source == "mock"
        assert not (Path(tmp) / "never_created.json").exists()


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


def _tests() -> list[tuple[str, Any]]:
    items = [
        (name, value)
        for name, value in globals().items()
        if name.startswith("test_") and callable(value)
    ]
    return sorted(items, key=lambda pair: pair[1].__code__.co_firstlineno)


def main() -> int:
    failures: list[str] = []
    tests = _tests()
    for name, func in tests:
        try:
            func()
        except Exception:
            failures.append(name)
            print(f"FAIL  {name}")
            print(traceback.format_exc().rstrip())
        else:
            print(f"pass  {name}")
    total = len(tests)
    print(f"\n{total - len(failures)} passed, {len(failures)} failed, out of {total}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
