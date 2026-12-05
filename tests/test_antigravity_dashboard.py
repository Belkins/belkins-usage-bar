"""Tests for the Antigravity & Gemini Models section in ``cc_usage_widget.dashboard``.

Verifies:
  - Regression safety with ``antigravity=None`` and ``probe_mode="disabled"``
    (section cleanly omitted, existing dashboard & empty state intact).
  - ``probe_mode="local_catalog"`` (local surfaces, activity counts, Gemini 4/3
    and Partner matrix, deprecation tag, setup hint, ``MODEL_PLACEHOLDER_*``
    filtering, and zero ``http`` strings).
  - ``probe_mode="live_api+cli"`` with live quota buckets, active ``degraded``
    incident, deprecation badge, XSS/HTML-injection escaping, and email/API-key/
    token/placeholder redaction.
  - Dict-shaped duck-typed snapshots, ``cli_live`` / ``statusline`` / ``outage``
    modes, dark/light CSS token parity, byte stability, ``0o600`` writes via
    ``build_dashboard``, and zero ``FORBIDDEN_SUBSTRINGS`` across every output.

Run directly::

    CC_USAGE_WIDGET_NO_REVEAL=1 ~/.local/share/uv/tools/claude-swap/bin/python tests/test_antigravity_dashboard.py
"""

from __future__ import annotations

import html as html_lib
import os
import re
import sys
import tempfile
import traceback
from dataclasses import dataclass
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")

from cc_usage_widget.contracts import (  # noqa: E402
    AccountRow,
    DayRollup,
    ModelUsage,
    local_day_key,
)
from cc_usage_widget.dashboard import (  # noqa: E402
    ANTIGRAVITY_HEADING,
    EMPTY_MARKER,
    build_dashboard,
    render_dashboard,
)
from cc_usage_widget.pricing import DEFAULT_PRICING  # noqa: E402
from cc_usage_widget.rollup import DailyRollupStore  # noqa: E402

NOW = 1_795_176_000.0
TODAY = local_day_key(NOW)
FORBIDDEN_SUBSTRINGS = ("<script", "http", "<link", "<img", "@import", "url(")


# ---------------------------------------------------------------------------
# Duck-typed AntigravitySnapshot test doubles (matches board #38 / #40 contract)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _ModelRow:
    model_id: str
    display_name: str
    family: str
    provider: str
    status: str
    status_label: str = ""
    tier_badge: str = ""
    context_tokens: int | None = None
    output_tokens: int | None = None
    thinking_levels: tuple[str, ...] | str = ()
    plans: tuple[str, ...] | str = ()
    deprecation_date: str | None = None
    live_verified: bool = False
    quota_bucket: str | None = None
    used_pct: float | None = None
    resets_at_epoch: float | None = None


@dataclass(frozen=True, slots=True)
class _QuotaBucket:
    bucket_id: str
    label: str
    remaining_fraction: float | None = None
    used_pct: float | None = None
    remaining_amount: str | float | int | None = None
    resets_at_epoch: float | None = None
    reset_label: str = ""
    disabled: bool = False


@dataclass(frozen=True, slots=True)
class _ServiceHealth:
    status: str
    active_incidents: int = 0
    headline: str = ""
    checked_at: float | None = NOW


@dataclass(frozen=True, slots=True)
class _LocalActivity:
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
    use_g1_credits: bool = False
    plugin_count: int = 0


@dataclass(frozen=True, slots=True)
class _AntigravitySnapshot:
    generated_at: float
    probe_mode: str
    plan_tier: str = "auto"
    api_key_configured: bool = False
    api_http_status: int | None = None
    api_latency_ms: float | int | None = None
    api_error: str | None = None
    service_health: _ServiceHealth | None = None
    activity: _LocalActivity | None = None
    quota_buckets: tuple[_QuotaBucket, ...] = ()
    models: tuple[_ModelRow, ...] = ()
    notes: tuple[str, ...] = ()


def _store(root: Path) -> DailyRollupStore:
    return DailyRollupStore(path=root / "rollups.json", keep_days=30)


def _assert_no_forbidden(page: str) -> None:
    lowered = page.lower()
    for bad in FORBIDDEN_SUBSTRINGS:
        assert bad not in lowered, f"forbidden substring {bad!r} leaked into rendered HTML"


def _extract_agy_section(page: str) -> str:
    marker = 'id="antigravity-gemini"'
    assert marker in page, "Antigravity & Gemini Models section missing from HTML"
    return page.split(marker, 1)[1].split("</section>", 1)[0]


def _catalog_snapshot() -> _AntigravitySnapshot:
    return _AntigravitySnapshot(
        generated_at=NOW,
        probe_mode="local_catalog",
        plan_tier="pro",
        api_key_configured=False,
        service_health=_ServiceHealth(status="operational", active_incidents=0, headline=""),
        activity=_LocalActivity(
            app_installed=True,
            app_version="2.35.2",
            ide_installed=True,
            ide_version="2.5.5",
            cli_installed=False,
            total_conversations=442,
            running_conversations=4,
            active_24h=124,
            active_7d=251,
            configured_model="MODEL_PLACEHOLDER_M535",
            plugin_count=10,
        ),
        quota_buckets=(),
        models=(
            _ModelRow(
                model_id="gemini-4-neon",
                display_name="Gemini 4 Neon",
                family="gemini-4",
                provider="google",
                status="plan_ok",
                status_label="Plan ✓",
                tier_badge="Default",
                context_tokens=1_000_000,
                output_tokens=65_536,
                thinking_levels=("low", "medium", "high", "xhigh"),
                plans=("pro", "ultra", "enterprise"),
            ),
            _ModelRow(
                model_id="gemini-4-carbon",
                display_name="Gemini 4 Carbon",
                family="gemini-4",
                provider="google",
                status="plan_ok",
                status_label="Plan ✓",
                context_tokens=1_000_000,
                thinking_levels=("low", "medium", "high"),
                plans=("pro", "ultra", "enterprise"),
            ),
            _ModelRow(
                model_id="gemini-4-hydrogen",
                display_name="Gemini 4 Hydrogen",
                family="gemini-4",
                provider="google",
                status="plan_ok",
                status_label="Plan ✓",
                context_tokens=1_000_000,
                thinking_levels=("low", "medium", "high", "xhigh"),
                plans=("free", "plus", "pro", "ultra", "enterprise"),
            ),
            _ModelRow(
                model_id="gemini-4-argon",
                display_name="Gemini 4 Argon",
                family="gemini-4",
                provider="google",
                status="plan_ok",
                status_label="Plan ✓",
                context_tokens=1_000_000,
                thinking_levels=("low", "medium", "high"),
                plans=("pro", "ultra", "enterprise"),
                deprecation_date="2026-11-30",
            ),
            _ModelRow(
                model_id="gemini-3.8-flash",
                display_name="Gemini 3.8 Flash",
                family="gemini-3",
                provider="google",
                status="plan_ok",
                status_label="Plan ✓",
                context_tokens=1_000_000,
                plans=("free", "plus", "pro", "ultra", "enterprise"),
                deprecation_date="2026-11-30",
            ),
            _ModelRow(
                model_id="claude-opus-5-5",
                display_name="Claude Opus 5.5",
                family="partner",
                provider="anthropic",
                status="locked",
                status_label="Pro+",
                context_tokens=200_000,
                plans=("pro", "ultra", "enterprise"),
            ),
            # Placeholder decoy that MUST NEVER be rendered
            _ModelRow(
                model_id="MODEL_PLACEHOLDER_M999",
                display_name="MODEL_PLACEHOLDER_M999",
                family="gemini-4",
                provider="google",
                status="ready",
                status_label="Ready",
            ),
        ),
        notes=(),
    )


def _live_degraded_snapshot() -> _AntigravitySnapshot:
    return _AntigravitySnapshot(
        generated_at=NOW,
        probe_mode="live_api+cli",
        plan_tier="ultra",
        api_key_configured=True,
        api_http_status=200,
        api_latency_ms=142,
        api_error=None,
        service_health=_ServiceHealth(
            status="degraded",
            active_incidents=1,
            headline=(
                "Vertex Gemini API elevated errors <script>alert(1)</script> "
                "HTTP 503 details at https://status.cloud.google.com/incidents/42"
            ),
        ),
        activity=_LocalActivity(
            app_installed=True,
            app_version="2.35.2",
            ide_installed=True,
            ide_version="2.5.5",
            cli_installed=True,
            cli_version="0.9.1",
            total_conversations=500,
            running_conversations=3,
            active_24h=96,
            active_7d=210,
            configured_model="gemini-4-neon",
            plugin_count=10,
        ),
        quota_buckets=(
            _QuotaBucket(
                bucket_id="gemini4_5h",
                label="Gemini 4 Frontier (5h)",
                remaining_fraction=0.12,
                used_pct=88.0,
                resets_at_epoch=NOW + 2 * 3600 + 30 * 60,
                reset_label="14:30",
                disabled=False,
            ),
            _QuotaBucket(
                bucket_id="gemini4_weekly",
                label="Gemini 4 Weekly",
                remaining_fraction=0.0,
                used_pct=100.0,
                resets_at_epoch=NOW + 3 * 86_400,
                reset_label="Thu 09:00",
                disabled=True,
            ),
            _QuotaBucket(
                bucket_id="gemini3_flash",
                label="Gemini 3 Flash",
                remaining_fraction=0.75,
                used_pct=None,
                remaining_amount="750 req",
                resets_at_epoch=NOW + 5 * 3600,
                reset_label="",
                disabled=False,
            ),
        ),
        models=(
            _ModelRow(
                model_id="gemini-4-neon",
                display_name="Gemini 4 Neon",
                family="gemini-4",
                provider="google",
                status="ready",
                status_label="Live API",
                tier_badge="Default",
                context_tokens=1_048_576,
                thinking_levels=("low", "medium", "high", "xhigh"),
                plans=("pro", "ultra", "enterprise"),
                live_verified=True,
                quota_bucket="gemini4_5h",
                used_pct=88.0,
            ),
            _ModelRow(
                model_id="gemini-4-carbon",
                display_name="Gemini 4 Carbon",
                family="gemini-4",
                provider="google",
                status="warn",
                status_label="Warn",
                context_tokens=1_000_000,
                thinking_levels=("low", "medium", "high"),
                plans=("pro", "ultra", "enterprise"),
                live_verified=True,
                used_pct=91.0,
            ),
            _ModelRow(
                model_id="gemini-4-hydrogen",
                display_name="Gemini 4 Hydrogen",
                family="gemini-4",
                provider="google",
                status="capped",
                status_label="Capped",
                context_tokens=1_000_000,
                thinking_levels=("low", "medium", "high", "xhigh"),
                plans=("free", "plus", "pro", "ultra", "enterprise"),
                live_verified=True,
                used_pct=100.0,
            ),
            _ModelRow(
                model_id="gemini-4-argon",
                display_name="Gemini 4 Argon",
                family="gemini-4",
                provider="google",
                status="degraded",
                status_label="Degraded",
                context_tokens=1_000_000,
                thinking_levels=("low", "medium", "high"),
                plans=("pro", "ultra", "enterprise"),
                deprecation_date="2026-11-30",
                live_verified=True,
            ),
            _ModelRow(
                model_id="gemini-3.8-live",
                display_name="Gemini 3.8 Live",
                family="gemini-3",
                provider="google",
                status="unavailable",
                status_label="Unavailable",
                context_tokens=128_000,
                plans=("api", "enterprise"),
                live_verified=False,
            ),
        ),
        notes=(
            "Note for secret.user@belkins.io key AIzaSyD_FakeSecretKey1234567890abcdef "
            "<script>alert(1)</script> <img src=x onerror=alert(1)> https://evil.example/a",
            "Token Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig and MODEL_PLACEHOLDER_M535",
        ),
    )


# ---------------------------------------------------------------------------
# 1. Regression: antigravity=None and probe_mode="disabled"
# ---------------------------------------------------------------------------


def test_antigravity_none_omits_section_cleanly() -> None:
    """Default antigravity=None preserves existing dashboard and empty state."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        empty_page = render_dashboard(None, _store(root), (), (), now=NOW, antigravity=None)
        _assert_no_forbidden(empty_page)
        assert EMPTY_MARKER in empty_page
        assert 'id="antigravity-gemini"' not in empty_page
        assert html_lib.escape(ANTIGRAVITY_HEADING) not in empty_page
        assert not re.search(r"\$\d", empty_page)

        store = _store(root)
        store.merge([DayRollup(day=TODAY, models={"claude-fable-5-2": ModelUsage(input=12_000)})])
        acct = AccountRow(slot=1, alias="alpha", email="", is_active=True, seven_day_pct=25.0)
        full_page = render_dashboard(
            None, store, (), (acct,), now=NOW, pricing=DEFAULT_PRICING, antigravity=None
        )
        _assert_no_forbidden(full_page)
        assert "<h2>Windows</h2>" in full_page
        assert "<h2>Quota windows</h2>" in full_page
        assert 'id="antigravity-gemini"' not in full_page
        assert html_lib.escape(ANTIGRAVITY_HEADING) not in full_page


def test_antigravity_disabled_omits_section_cleanly() -> None:
    """probe_mode='disabled' omits the Antigravity section even if fields are populated."""
    disabled_snap = _AntigravitySnapshot(
        generated_at=NOW,
        probe_mode="disabled",
        plan_tier="pro",
        service_health=_ServiceHealth(status="operational"),
        activity=_LocalActivity(app_installed=True, app_version="2.35.2"),
        models=_catalog_snapshot().models,
    )
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        page_obj = render_dashboard(None, _store(root), (), (), now=NOW, antigravity=disabled_snap)
        page_dict = render_dashboard(
            None, _store(root), (), (), now=NOW, antigravity={"probe_mode": "disabled"}
        )

    for page in (page_obj, page_dict):
        _assert_no_forbidden(page)
        assert EMPTY_MARKER in page
        assert 'id="antigravity-gemini"' not in page
        assert html_lib.escape(ANTIGRAVITY_HEADING) not in page


# ---------------------------------------------------------------------------
# 2. Local Catalog Mode
# ---------------------------------------------------------------------------


def test_antigravity_local_catalog_renders_surfaces_activity_matrix_and_hint() -> None:
    """local_catalog renders KPI cards, surfaces, activity, Gemini 4/3 matrix, and setup hint."""
    snap = _catalog_snapshot()
    with tempfile.TemporaryDirectory() as tmp:
        page = render_dashboard(None, _store(Path(tmp)), (), (), now=NOW, antigravity=snap)

    _assert_no_forbidden(page)
    assert 'class="banner"' not in page
    assert "MODEL_PLACEHOLDER_" not in page

    sec = _extract_agy_section(page)
    assert html_lib.escape(ANTIGRAVITY_HEADING) in sec

    # 4 KPI cards
    assert len(re.findall(r'class="agy-kpi(?:\s|")', sec)) == 4, (
        "expected exactly 4 KPI cards in Antigravity strip"
    )
    assert "4 / 4 Gemini 4 Plan ✓" in sec
    assert "Local Catalog" in sec
    assert ">Pro<" in sec
    assert "Operational" in sec
    assert "App v2.35.2" in sec and "IDE v2.5.5" in sec
    assert "124/24h" in sec and "4 running" in sec

    # No quota buckets subheading when empty
    assert "Live Antigravity Quota Buckets" not in sec

    # Setup hint present without any http URLs
    assert "GEMINI_API_KEY" in sec
    assert "agy" in sec

    # Availability Matrix columns & rows
    for header in ("Model", "Family", "Context &amp; Thinking", "Plans", "Availability"):
        assert header in sec, f"missing matrix header {header!r}"
    assert "Gemini 4 Neon" in sec and "gemini-4-neon" in sec
    assert "Gemini 4 Carbon" in sec and "Gemini 4 Hydrogen" in sec
    assert "Gemini 4 Argon" in sec and "Gemini 3.8 Flash" in sec
    assert "Claude Opus 5.5" in sec
    assert ">Gemini 4<" in sec and ">Gemini 3<" in sec and ">Partner<" in sec
    assert "1M · xhigh" in sec
    assert "All plans" in sec
    assert "Pro / Ultra / Ent" in sec
    assert "Sunset 2026-11-30" in sec
    assert "Plan ✓" in sec and "Pro+" in sec


# ---------------------------------------------------------------------------
# 3. Live API + CLI Mode, Quota Buckets, Degraded Incident, Deprecation, XSS & Privacy
# ---------------------------------------------------------------------------


def test_antigravity_live_api_cli_buckets_degraded_and_xss_escaping() -> None:
    """live_api+cli renders live KPI, quota bars, degraded incident, deprecation, and escapes XSS."""
    snap = _live_degraded_snapshot()
    with tempfile.TemporaryDirectory() as tmp:
        page = render_dashboard(None, _store(Path(tmp)), (), (), now=NOW, antigravity=snap)

    _assert_no_forbidden(page)
    assert 'class="banner"' not in page

    # XSS neutralized & escaped text preserved
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    assert "&lt;img src=x onerror=alert(1)&gt;" in page

    # Secrets, emails, and placeholder tokens stripped completely
    for secret in (
        "secret.user@belkins.io",
        "@belkins.io",
        "AIzaSyD_FakeSecretKey1234567890abcdef",
        "eyJhbGci",
        "MODEL_PLACEHOLDER_M535",
    ):
        assert secret not in page, f"sensitive string {secret!r} leaked into dashboard HTML"

    sec = _extract_agy_section(page)

    # KPI strip checks
    assert "2 / 4 Gemini 4 Ready" in sec
    assert "Live Verified" in sec
    assert "Live API + CLI · 142ms" in sec
    assert ">Ultra<" in sec
    assert "Degraded" in sec and "1 active" in sec
    assert "CLI v0.9.1" in sec and "96/24h" in sec and "3 running" in sec

    # Active incident callout
    assert "agy-callout-warn" in sec
    assert "Vertex Gemini API elevated errors" in sec

    # Live Quota Buckets
    assert "Live Antigravity Quota Buckets" in sec
    assert "Gemini 4 Frontier (5h)" in sec and "88% used" in sec and "12% left" in sec
    assert "width:88.0%" in sec
    assert "2h 30m" in sec
    assert "Gemini 4 Weekly" in sec and "100% used" in sec and "capped" in sec
    assert "width:100.0%" in sec
    assert "Gemini 3 Flash" in sec and "25% used" in sec and "75% left" in sec and "750 req" in sec
    assert "width:25.0%" in sec

    # Availability matrix pills, deprecation tag, and quota %
    for pill in ("Live API", "Warn", "Capped", "Degraded", "Unavailable"):
        assert f">{pill}<" in sec, f"missing availability pill {pill!r}"
    assert "Sunset 2026-11-30" in sec
    assert "88%" in sec and "91%" in sec and "100%" in sec


# ---------------------------------------------------------------------------
# 4. Dict Duck-Typing, Theme Tokens, Byte Stability, Outage/Other Modes, build_dashboard
# ---------------------------------------------------------------------------


def test_dict_snapshot_modes_theme_tokens_byte_stability_and_build_dashboard() -> None:
    """Dict snapshots, cli_live/statusline/outage modes, light+dark tokens, byte stability, 0600 write."""
    dict_snap: dict[str, Any] = {
        "generated_at": NOW,
        "probe_mode": "statusline",
        "plan_tier": "enterprise",
        "api_key_configured": False,
        "api_error": "HTTP 429 rate limited at https://generativelanguage.googleapis.com/v1beta/models",
        "service_health": {
            "status": "outage",
            "active_incidents": 2,
            "headline": "Major Gemini regional outage",
        },
        "activity": {
            "app_installed": True,
            "app_version": "2.35",
            "cli_installed": True,
            "cli_version": "1.0.0",
            "active_24h": 42,
            "running_conversations": 1,
        },
        "quota_buckets": [
            {
                "bucket_id": "ent_pool",
                "label": "Enterprise Pool",
                "used_pct": 33.0,
                "resets_at_epoch": NOW + 3600,
                "reset_label": "in 1h",
            }
        ],
        "models": [
            {
                "model_id": "gemini-4-neon",
                "display_name": "Gemini 4 Neon",
                "family": "gemini-4",
                "provider": "google",
                "status": "ready",
                "context_tokens": 1_000_000,
                "thinking_levels": "Low/Med/High/Extra",
                "plans": ["enterprise"],
                "live_verified": True,
            }
        ],
        "notes": [],
    }

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        store = _store(root)
        first = render_dashboard(None, store, (), (), now=NOW, antigravity=dict_snap)
        second = render_dashboard(None, store, (), (), now=NOW, antigravity=dict_snap)
        assert first == second, "Antigravity dashboard output must be byte-stable"
        _assert_no_forbidden(first)

        sec = _extract_agy_section(first)
        assert "StatusLine" in sec
        assert "Enterprise" in sec
        assert "Outage" in sec and "2 active" in sec
        assert "agy-callout-crit" in sec
        assert "Enterprise Pool" in sec and "33% used" in sec
        assert "Gemini 4 Neon" in sec

        # Dark & light CSS token parity
        head, _, tail = first.partition("@media (prefers-color-scheme: dark)")
        for token in (
            "--agy-accent:",
            "--agy-accent-bg:",
            "--agy-ready:",
            "--agy-ready-bg:",
            "--agy-warn:",
            "--agy-warn-bg:",
            "--agy-crit:",
            "--agy-crit-bg:",
            "--agy-partner:",
            "--agy-partner-bg:",
            "--agy-muted-bg:",
            "--rr-agy:",
        ):
            assert token in head, f"light :root missing {token}"
            assert token in tail, f"dark theme override missing {token}"

        # cli_live mode check
        cli_snap = dict(dict_snap, probe_mode="cli_live", api_error=None)
        cli_page = render_dashboard(None, store, (), (), now=NOW, antigravity=cli_snap)
        _assert_no_forbidden(cli_page)
        assert "CLI Live" in _extract_agy_section(cli_page)

        # build_dashboard writes 0600 file and forwards antigravity=
        out_path = build_dashboard(
            None,
            store,
            (),
            (),
            now=NOW,
            pricing=DEFAULT_PRICING,
            path=root / "dashboard.html",
            antigravity=_live_degraded_snapshot(),
        )
        assert out_path.exists()
        assert oct(out_path.stat().st_mode & 0o777) == "0o600"
        written = out_path.read_text(encoding="utf-8")
        _assert_no_forbidden(written)
        assert 'id="antigravity-gemini"' in written
        assert "Live API + CLI · 142ms" in written


def test_live_api_default_status_labels_css_injection_scrub_and_reset_radar_vendor() -> None:
    """live_api mode default labels, @import/url(/key scrubbing, and Antigravity ResetEvent rendering."""
    import xml.etree.ElementTree as ET
    from cc_usage_widget import dashboard as dash

    snap = _AntigravitySnapshot(
        generated_at=NOW,
        probe_mode="live_api",
        plan_tier="pro",
        api_key_configured=True,
        api_http_status=200,
        api_latency_ms=142,
        service_health=_ServiceHealth(
            status="operational",
            headline="Healthy @import url(javascript:alert(1)) x-goog-api-key:SECRET_KEY_12345",
        ),
        activity=_LocalActivity(app_installed=True, app_version="2.35"),
        models=(
            _ModelRow("gemini-4-neon", "Gemini 4 Neon", "gemini-4", "google", "ready", live_verified=True),
            _ModelRow("gemini-4-carbon", "Gemini 4 Carbon", "gemini-4", "google", "plan_ok"),
            _ModelRow("gemini-4-hydrogen", "Gemini 4 Hydrogen", "gemini-4", "google", "warn"),
            _ModelRow("gemini-4-argon", "Gemini 4 Argon", "gemini-4", "google", "capped"),
            _ModelRow("gemini-3.8-flash", "Gemini 3.8 Flash", "gemini-3", "google", "degraded"),
            _ModelRow("claude-opus-5-5", "Claude Opus 5.5", "partner", "anthropic", "locked"),
            _ModelRow("gemini-3.8-live", "Gemini 3.8 Live", "gemini-3", "google", "unavailable"),
        ),
    )

    agy_ev = dash._FallbackResetEvent(
        vendor="antigravity",
        slot=0,
        alias="Antigravity",
        window="Gemini 4 (5h)",
        used_pct=88.0,
        free_pct=12.0,
        resets_at_epoch=NOW + 3 * 3600,
        seconds_until=3 * 3600,
        reset_label="15:00",
        countdown_label="3h",
        kind="unlock",
    )
    radar = dash._FallbackFleetResetRadar(
        generated_at=NOW,
        events=(agy_ev,),
        unlocks=(agy_ev,),
        perishable=(),
        credits=dash._FallbackResetCreditsSummary(0, 0, 0, ()),
        capacity=dash._FallbackFleetCapacitySummary(0.0, 0, 0, None, 0.0, 0, 0, None, 0.0),
        recommendation=None,
    )

    page = render_dashboard(None, None, (), (), now=NOW, reset_radar=radar, antigravity=snap)
    _assert_no_forbidden(page)
    assert "SECRET_KEY_12345" not in page

    sec = _extract_agy_section(page)
    assert "Live API · 142ms" in sec
    for default_pill in ("Live API", "Plan ✓", "Warn", "Capped", "Degraded", "Pro+", "Unavailable"):
        assert f">{default_pill}<" in sec, f"missing default pill {default_pill!r}"

    # Verify Antigravity ResetEvent renders valid SVG + schedule row in Reset Radar
    rr_sec = page.split('id="fleet-reset-radar"', 1)[1].split("</section>", 1)[0]
    assert "Antigravity" in rr_sec and "rr-v-agy" in rr_sec and "rr-svg-v-agy" in rr_sec
    svg_full = '<svg class="rr-gantt"' + rr_sec.split('<svg class="rr-gantt"', 1)[1].split("</svg>", 1)[0] + "</svg>"
    assert ET.fromstring(svg_full).tag == "svg"


# ---------------------------------------------------------------------------
# Runner (pytest is absent from the claude-swap venv)
# ---------------------------------------------------------------------------


def _tests() -> list[tuple[str, Any]]:
    items = [
        (name, obj)
        for name, obj in globals().items()
        if name.startswith("test_") and callable(obj)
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
    if failures:
        print("failed: " + ", ".join(failures))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
