"""Regression tests for the polished offline HTML Command Center (``dashboard.py``).

Verifies:
  1. Brand unification (``APP_BRAND`` -> ``Belkins Usage Panel — Command Center``
     in ``<title>`` & ``<h1>``, zero ``"Usage Bar dashboard"``, updated companion
     docstring).
  2. Navigation, accessibility & print excellence (``<a class="skip" href="#main">``,
     ``<main id="main">``, ``<nav class="toc" aria-label="Dashboard sections">``
     whose every ``#id`` anchor resolves to a unique ``id="..."`` in both full
     and partial variants, ``:focus-visible``, ``@media print``).
  3. Date-aware Antigravity sunset rendering across ``2026-11-29`` (``Sunset Nov 30``),
     ``2026-11-30`` (``Sunsetting today``), and ``2026-12-01`` (``Retired Nov 30``,
     crit/muted badge, never green ``Ready``, excluded from Ready KPI count).
  4. Hardened atomic ``0o600`` writes via ``tempfile.mkstemp`` + ``os.fdopen`` +
     ``fsync`` + ``os.replace``: symlink-follow immunity, zero ``.tmp`` orphans
     on success or error, and intact prior target on failed replace.
  5. Strict zero-external-resource invariant: ZERO occurrences of all 6
     ``FORBIDDEN_SUBSTRINGS`` across every rendered variant.

Run directly::

    CC_USAGE_WIDGET_NO_REVEAL=1 ~/.local/share/uv/tools/claude-swap/bin/python -W error tests/test_dashboard_polish.py
    CC_USAGE_WIDGET_NO_REVEAL=1 python3 -W error tests/test_dashboard_polish.py
"""

from __future__ import annotations

import datetime as dt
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

from cc_usage_widget import dashboard as dash  # noqa: E402
from cc_usage_widget.contracts import (  # noqa: E402
    APP_BRAND,
    VENDOR_CLAUDE,
    VENDOR_CODEX,
    AccountRow,
    DayRollup,
    ModelUsage,
    day_keys_back,
    local_day_key,
    make_vendor_key,
)
from cc_usage_widget.dashboard import (  # noqa: E402
    EMPTY_MARKER,
    build_dashboard,
    render_dashboard,
    write_dashboard,
)
from cc_usage_widget.history import HistoryStore  # noqa: E402
from cc_usage_widget.pricing import DEFAULT_PRICING  # noqa: E402
from cc_usage_widget.rollup import DailyRollupStore  # noqa: E402

FORBIDDEN_SUBSTRINGS = ("<script", "http", "<link", "<img", "@import", "url(")
EXPECTED_TITLE = f"{APP_BRAND} — Command Center"


def _local_epoch(year: int, month: int, day: int, hour: int = 12, minute: int = 0) -> float:
    return dt.datetime(year, month, day, hour, minute, 0).timestamp()


NOW_PRE_SUNSET = _local_epoch(2026, 11, 29, 12, 0)
NOW_SUNSET_DAY = _local_epoch(2026, 11, 30, 12, 0)
NOW_POST_SUNSET = _local_epoch(2026, 12, 1, 12, 0)


def _assert_no_forbidden(page: str, label: str = "dashboard") -> None:
    lowered = page.lower()
    for bad in FORBIDDEN_SUBSTRINGS:
        assert bad not in lowered, f"forbidden substring {bad!r} leaked into {label}"


def _store(root: Path) -> DailyRollupStore:
    return DailyRollupStore(path=root / "rollups.json", keep_days=30)


def _iso_utc(epoch: float) -> str:
    return dt.datetime.fromtimestamp(epoch, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True, slots=True)
class _ModelRow:
    model_id: str
    display_name: str
    family: str
    provider: str
    status: str
    status_label: str = ""
    tier_badge: str = ""
    context_tokens: int | None = 1_000_000
    thinking_levels: tuple[str, ...] = ("low", "medium", "high")
    plans: tuple[str, ...] = ("pro", "ultra", "enterprise")
    deprecation_date: str | None = None
    live_verified: bool = True
    used_pct: float | None = None


@dataclass(frozen=True, slots=True)
class _ServiceHealth:
    status: str = "operational"
    active_incidents: int = 0
    headline: str = ""


@dataclass(frozen=True, slots=True)
class _LocalActivity:
    app_installed: bool = True
    app_version: str = "2.35.2"
    active_24h: int = 18
    running_conversations: int = 2
    total_conversations: int = 120


@dataclass(frozen=True, slots=True)
class _AgySnapshot:
    generated_at: float
    probe_mode: str = "live_api+cli"
    plan_tier: str = "pro"
    api_key_configured: bool = True
    api_http_status: int | None = 200
    api_latency_ms: float | None = 95.0
    service_health: _ServiceHealth | None = None
    activity: _LocalActivity | None = None
    quota_buckets: tuple[Any, ...] = ()
    models: tuple[_ModelRow, ...] = ()
    notes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class _StubWorkflowPart:
    name: str
    agents: int
    total_tokens: int
    usd: float
    unpriced_tokens: int = 0


@dataclass(frozen=True, slots=True)
class _StubWorkflowRun:
    label: str
    days: tuple[str, ...]
    agents: int
    usage: ModelUsage
    usd: float
    unpriced_tokens: int = 0
    phases: tuple[_StubWorkflowPart, ...] = ()
    models: tuple[_StubWorkflowPart, ...] = ()
    agent_rows: tuple[_StubWorkflowPart, ...] = ()


def _sunset_snapshot(generated_at: float) -> _AgySnapshot:
    return _AgySnapshot(
        generated_at=generated_at,
        probe_mode="live_api+cli",
        plan_tier="pro",
        service_health=_ServiceHealth(status="operational"),
        activity=_LocalActivity(),
        models=(
            _ModelRow(
                model_id="gemini-4-neon",
                display_name="Gemini 4 Neon",
                family="gemini-4",
                provider="google",
                status="ready",
                status_label="Ready",
                tier_badge="Default",
                deprecation_date=None,
                live_verified=True,
                used_pct=18.0,
            ),
            _ModelRow(
                model_id="gemini-4-argon",
                display_name="Gemini 4 Argon",
                family="gemini-4",
                provider="google",
                status="ready",
                status_label="Ready",
                deprecation_date="2026-11-30",
                live_verified=True,
                used_pct=42.0,
            ),
            _ModelRow(
                model_id="gemini-3.8-flash",
                display_name="Gemini 3.8 Flash",
                family="gemini-3",
                provider="google",
                status="plan_ok",
                status_label="Plan ✓",
                deprecation_date="2026-11-30",
                live_verified=False,
            ),
            _ModelRow(
                model_id="gemini-3.9-early",
                display_name="Gemini 3.9 Early",
                family="gemini-3",
                provider="google",
                status="ready",
                status_label="Ready",
                deprecation_date="2026-12-05",
                live_verified=True,
            ),
        ),
    )


def _sample_fleet(now: float) -> tuple[tuple[AccountRow, ...], tuple[AccountRow, ...]]:
    claude = (
        AccountRow(
            slot=1,
            alias="ops-alpha",
            email="alpha@belkins.io",
            is_active=True,
            five_hour_pct=30.0,
            seven_day_pct=65.0,
            five_hour_resets_at=_iso_utc(now + 2 * 3600),
            seven_day_resets_at=_iso_utc(now + 3 * 86_400),
            scoped_windows=(("Fable", 92.0),),
            scoped_resets_at=(("Fable", _iso_utc(now + 4 * 3600)),),
            plan_type="claude_max_20x",
            vendor=VENDOR_CLAUDE,
        ),
    )
    codex = (
        AccountRow(
            slot=-1,
            alias="codex-main",
            email="codex@belkins.io",
            is_active=True,
            seven_day_pct=100.0,
            seven_day_resets_at=_iso_utc(now + 12 * 3600),
            soonest_reset_at=now + 12 * 3600,
            plan_type="pro",
            vendor=VENDOR_CODEX,
            switchable=False,
            reset_credits_available=2,
            reset_credits_usable=1,
        ),
    )
    return claude, codex


def _extract_toc_hrefs(page: str) -> list[str]:
    m = re.search(r'<nav class="toc"[^>]*>(.*?)</nav>', page, re.DOTALL)
    assert m is not None, "expected <nav class=\"toc\"> in rendered page"
    return re.findall(r'href="#([^"]+)"', m.group(1))


def _extract_all_ids(page: str) -> list[str]:
    return re.findall(r'\bid="([^"]+)"', page)


def _extract_row_for_model(page: str, model_id: str) -> str:
    sec = page.split('id="antigravity-gemini"', 1)[1].split("</section>", 1)[0]
    rows = re.findall(r"<tr[^>]*>.*?</tr>", sec, re.DOTALL)
    for row in rows:
        if model_id in row:
            return row
    raise AssertionError(f"row for {model_id!r} not found in Antigravity matrix")


# ---------------------------------------------------------------------------
# 1. Brand Unification & Stale Docstring Fix
# ---------------------------------------------------------------------------


def test_brand_unification_in_title_h1_and_companion_docstring() -> None:
    """APP_BRAND drives <title> and <h1>; zero stale 'Usage Bar dashboard' copy."""
    assert dash.APP_BRAND == APP_BRAND == "Belkins Usage Panel"

    doc = dash._belkins_dex_section.__doc__ or ""
    assert "8-stage" in doc and "14-badge" in doc, doc
    assert "5-stage" not in doc and "8-badge" not in doc, doc

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        empty_page = render_dashboard(None, _store(root), (), (), now=NOW_SUNSET_DAY)
        _assert_no_forbidden(empty_page, "empty page")
        assert f"<title>{EXPECTED_TITLE}</title>" in empty_page
        assert f"<h1>{EXPECTED_TITLE}</h1>" in empty_page
        assert "Usage Bar dashboard" not in empty_page

        store = _store(root)
        today = local_day_key(NOW_SUNSET_DAY)
        store.merge([DayRollup(day=today, models={"claude-fable-5-2": ModelUsage(input=10_000)})])
        full_page = render_dashboard(
            None,
            store,
            (),
            (),
            now=NOW_SUNSET_DAY,
            pricing=DEFAULT_PRICING,
            antigravity=_sunset_snapshot(NOW_SUNSET_DAY),
        )
        _assert_no_forbidden(full_page, "full branded page")
        assert f"<title>{EXPECTED_TITLE}</title>" in full_page
        assert f"<h1>{EXPECTED_TITLE}</h1>" in full_page
        assert "Usage Bar dashboard" not in full_page


# ---------------------------------------------------------------------------
# 2. Navigation TOC, Accessibility, Print CSS & Anchor Integrity
# ---------------------------------------------------------------------------


def test_toc_anchors_resolve_across_all_variants_and_empty_state() -> None:
    """Every <a href="#id"> in <nav class="toc"> resolves to a real, unique id."""
    now = NOW_PRE_SUNSET
    today = local_day_key(now)
    prev_day = day_keys_back(today, 4)[0]
    fable = "claude-fable-5-2"
    sol = make_vendor_key(VENDOR_CODEX, "gpt-5.6-sol")
    astra = make_vendor_key(VENDOR_CODEX, "gpt-6-astra")
    unpriced = make_vendor_key(VENDOR_CODEX, "codex-auto-review")

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        store = _store(root)
        store.merge(
            [
                DayRollup(
                    day=today,
                    models={
                        fable: ModelUsage(
                            input=500_000,
                            output=250_000,
                            cache_read=2_000_000,
                            cache_write_5m=100_000,
                        ),
                        astra: ModelUsage(input=300_000, output=50_000),
                        unpriced: ModelUsage(input=400_000),
                    },
                ),
                DayRollup(day=prev_day, models={sol: ModelUsage(input=200_000, output=40_000)}),
            ]
        )
        history = HistoryStore(root / "history.sqlite")
        history.upsert_projects(
            [(today, "belkins-panel", DayRollup(day=today, models={fable: ModelUsage(input=400_000)}))],
            DEFAULT_PRICING,
        )
        wf_run = _StubWorkflowRun(
            label="wf_demo · belkins-panel",
            days=(today,),
            agents=2,
            usage=ModelUsage(input=100_000, output=20_000),
            usd=2.40,
            phases=(_StubWorkflowPart("Build", 2, 120_000, 2.40),),
        )
        claude_accts, codex_rows = _sample_fleet(now)

        # Variant A: FULL dashboard (all sections including Reset Radar + Antigravity)
        full_page = render_dashboard(
            history,
            store,
            codex_rows,
            claude_accts,
            now=now,
            pricing=DEFAULT_PRICING,
            workflow_runs=(wf_run,),
            monthly_subscription_usd=200.0,
            antigravity=_sunset_snapshot(now),
        )
        _assert_no_forbidden(full_page, "full variant")
        assert '<nav class="toc" aria-label="Dashboard sections">' in full_page
        full_hrefs = _extract_toc_hrefs(full_page)
        full_ids = _extract_all_ids(full_page)
        assert len(full_ids) == len(set(full_ids)), f"duplicate HTML id found: {full_ids}"
        assert len(full_hrefs) >= 12, f"expected full TOC pills, got {full_hrefs}"
        for target in full_hrefs:
            assert target in full_ids, f"broken TOC anchor #{target} in full variant"
        for required_id in (
            "overview",
            "roi",
            "fleet-reset-radar",
            "antigravity-gemini",
            "quota-windows",
            "models",
            "projects",
            "workflows",
            "belkins-dex",
        ):
            assert required_id in full_hrefs, f"TOC missing #{required_id}"
            assert f'<section id="{required_id}">' in full_page

        # Live operational sections are promoted ahead of historical tables.
        assert full_page.index('id="fleet-reset-radar"') < full_page.index('id="models"')
        assert full_page.index('id="antigravity-gemini"') < full_page.index('id="projects"')

        # Variant B: WITHOUT antigravity and WITHOUT reset_radar / accounts
        no_live_page = render_dashboard(
            history,
            store,
            (),
            (),
            now=now,
            pricing=DEFAULT_PRICING,
            antigravity=None,
        )
        _assert_no_forbidden(no_live_page, "no-live variant")
        no_live_hrefs = _extract_toc_hrefs(no_live_page)
        no_live_ids = _extract_all_ids(no_live_page)
        assert len(no_live_ids) == len(set(no_live_ids)), f"duplicate id: {no_live_ids}"
        assert "fleet-reset-radar" not in no_live_hrefs
        assert "antigravity-gemini" not in no_live_hrefs
        assert 'id="fleet-reset-radar"' not in no_live_page
        assert 'id="antigravity-gemini"' not in no_live_page
        assert "overview" in no_live_hrefs and "models" in no_live_hrefs and "projects" in no_live_hrefs
        for target in no_live_hrefs:
            assert target in no_live_ids, f"broken TOC anchor #{target} in no-live variant"

        # Variant C: Antigravity-only (no usage, no accounts)
        agy_only_page = render_dashboard(
            None,
            _store(root / "empty_store"),
            (),
            (),
            now=now,
            antigravity=_sunset_snapshot(now),
        )
        _assert_no_forbidden(agy_only_page, "antigravity-only variant")
        agy_hrefs = _extract_toc_hrefs(agy_only_page)
        agy_ids = _extract_all_ids(agy_only_page)
        assert agy_hrefs == ["antigravity-gemini"], agy_hrefs
        assert "antigravity-gemini" in agy_ids

        # Variant D: Completely empty state -> no TOC, no dangling anchors
        empty_page = render_dashboard(None, _store(root / "truly_empty"), (), (), now=now)
        _assert_no_forbidden(empty_page, "empty variant")
        assert EMPTY_MARKER in empty_page
        assert '<nav class="toc"' not in empty_page
        assert '<main id="main">' in empty_page

        # Byte stability on identical inputs
        full_page_2 = render_dashboard(
            history,
            store,
            codex_rows,
            claude_accts,
            now=now,
            pricing=DEFAULT_PRICING,
            workflow_runs=(wf_run,),
            monthly_subscription_usd=200.0,
            antigravity=_sunset_snapshot(now),
        )
        assert full_page == full_page_2


def test_accessibility_skip_link_focus_visible_and_print_css() -> None:
    """Verifies skip-to-content link, <main id="main">, :focus-visible, and @media print."""
    with tempfile.TemporaryDirectory() as tmp:
        page = render_dashboard(None, _store(Path(tmp)), (), (), now=NOW_SUNSET_DAY)

    _assert_no_forbidden(page, "a11y/print check")
    assert '<a class="skip" href="#main">Skip to content</a>' in page
    assert '<main id="main">' in page
    assert page.index('class="skip"') < page.index("<header>") < page.index('<main id="main">')

    assert ":focus-visible{outline:2px solid var(--accent);outline-offset:2px}" in page
    assert "@media print{" in page

    print_css = page.split("@media print{", 1)[1].split("</style>", 1)[0]
    assert "color-scheme:light" in print_css
    assert "background:#ffffff" in print_css
    assert "color:#111111" in print_css
    assert ".toc,.skip{display:none!important}" in print_css
    assert "break-inside:avoid" in print_css
    for selector in ("section", ".card", ".rr-gantt-wrap"):
        assert selector in print_css, f"@media print missing break-inside selector {selector!r}"


# ---------------------------------------------------------------------------
# 3. Date-Aware Antigravity Sunset Status (2026-11-29 / 2026-11-30 / 2026-12-01)
# ---------------------------------------------------------------------------


def test_date_aware_antigravity_sunset_across_before_today_and_after() -> None:
    """Verifies Sunset Nov 30 (Nov 29), Sunsetting today (Nov 30), and Retired Nov 30 (Dec 1)."""
    # 1) 2026-11-29 -> future sunset ("Sunset Nov 30", model still Ready)
    pre_page = render_dashboard(
        None,
        None,
        (),
        (),
        now=NOW_PRE_SUNSET,
        antigravity=_sunset_snapshot(NOW_PRE_SUNSET),
    )
    _assert_no_forbidden(pre_page, "2026-11-29 sunset page")
    pre_argon = _extract_row_for_model(pre_page, "gemini-4-argon")
    pre_flash = _extract_row_for_model(pre_page, "gemini-3.8-flash")
    pre_early = _extract_row_for_model(pre_page, "gemini-3.9-early")
    assert "Sunset Nov 30" in pre_argon
    assert 'title="Sunset 2026-11-30"' in pre_argon
    assert "agy-tag-sunset" in pre_argon
    assert 'class="agy-pill agy-pill-ready">Ready<' in pre_argon
    assert "Sunset Nov 30" in pre_flash
    assert "Sunset Dec 5" in pre_early  # no leading zero in day
    assert "Sunsetting today" not in pre_page
    assert "Retired Nov 30" not in pre_page
    assert "2 / 2 Gemini 4 Ready" in pre_page

    # 2) 2026-11-30 -> sunsetting today (amber warning badge)
    today_page = render_dashboard(
        None,
        None,
        (),
        (),
        now=NOW_SUNSET_DAY,
        antigravity=_sunset_snapshot(NOW_SUNSET_DAY),
    )
    _assert_no_forbidden(today_page, "2026-11-30 sunset page")
    today_argon = _extract_row_for_model(today_page, "gemini-4-argon")
    today_flash = _extract_row_for_model(today_page, "gemini-3.8-flash")
    today_neon = _extract_row_for_model(today_page, "gemini-4-neon")
    assert "Sunsetting today" in today_argon
    assert "agy-tag-sunset-today" in today_argon
    assert 'class="agy-pill agy-pill-warn">Sunsetting today<' in today_argon
    assert "agy-pill-ready" not in today_argon
    assert "Sunsetting today" in today_flash
    assert "agy-pill-warn" in today_flash
    # Non-deprecated models stay healthy green Ready
    assert 'class="agy-pill agy-pill-ready">Ready<' in today_neon

    # 3) 2026-12-01 -> retired ("Retired Nov 30", crit/muted badge, NEVER green Ready)
    post_page = render_dashboard(
        None,
        None,
        (),
        (),
        now=NOW_POST_SUNSET,
        antigravity=_sunset_snapshot(NOW_POST_SUNSET),
    )
    _assert_no_forbidden(post_page, "2026-12-01 retired page")
    post_argon = _extract_row_for_model(post_page, "gemini-4-argon")
    post_flash = _extract_row_for_model(post_page, "gemini-3.8-flash")
    post_neon = _extract_row_for_model(post_page, "gemini-4-neon")
    assert "Retired Nov 30" in post_argon
    assert "agy-tag-retired" in post_argon
    assert "agy-pill-retired" in post_argon
    assert ">Retired<" in post_argon
    assert "agy-row-retired" in post_argon
    assert "agy-pill-ready" not in post_argon
    assert ">Ready<" not in post_argon
    assert "Retired Nov 30" in post_flash
    assert "agy-pill-retired" in post_flash
    assert "Plan ✓" not in post_flash
    # Retired gemini-4-argon is excluded from active Gemini 4 Ready KPI count (only Neon counts)
    assert "1 / 2 Gemini 4 Ready" in post_page
    assert 'class="agy-pill agy-pill-ready">Ready<' in post_neon

    # Direct helper fallback checks (generated_at fallback, explicit retired status, malformed date)
    ref = dash._agy_reference_date({"generated_at": NOW_POST_SUNSET}, now=None)
    assert ref == dt.date(2026, 12, 1)
    st_bad, lbl_bad, _, _ = dash._agy_sunset_info("Q4 2026", today=dt.date(2026, 11, 30))
    assert st_bad == "sunset_future" and lbl_bad == "Sunset Q4 2026"

    explicit_retired_snap = _AgySnapshot(
        generated_at=NOW_PRE_SUNSET,
        probe_mode="live_api",
        service_health=_ServiceHealth(status="operational"),
        models=(
            _ModelRow(
                model_id="gemini-legacy-0",
                display_name="Gemini Legacy 0",
                family="gemini-3",
                provider="google",
                status="retired",
                status_label="Retired",
                deprecation_date=None,
                live_verified=False,
            ),
        ),
    )
    ret_page = render_dashboard(None, None, (), (), now=NOW_PRE_SUNSET, antigravity=explicit_retired_snap)
    _assert_no_forbidden(ret_page, "explicit retired status page")
    ret_row = _extract_row_for_model(ret_page, "gemini-legacy-0")
    assert "agy-pill-retired" in ret_row and ">Retired<" in ret_row
    assert "agy-pill-ready" not in ret_row and ">Ready<" not in ret_row


# ---------------------------------------------------------------------------
# 4. Atomic 0o600 Write Hardening & Zero .tmp Orphans on Error
# ---------------------------------------------------------------------------


def test_atomic_0600_write_symlink_safety_and_zero_tmp_orphans_on_error() -> None:
    """build_dashboard / write_dashboard uses unique mkstemp + fsync + 0600 and cleans up on error."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        target = root / "dashboard.html"
        decoy = root / "decoy.txt"
        decoy.write_text("DO_NOT_OVERWRITE", encoding="utf-8")

        # Plant a symlink at the old fixed temp filename; hardened write MUST NOT follow it.
        fixed_tmp_link = root / "dashboard.html.tmp"
        fixed_tmp_link.symlink_to(decoy)

        mkstemp_calls: list[tuple[str | None, str | None, str | None]] = []
        fsync_calls: list[int] = []
        orig_mkstemp = tempfile.mkstemp
        orig_fsync = os.fsync

        def _spy_mkstemp(*args: Any, **kwargs: Any) -> tuple[int, str]:
            mkstemp_calls.append((kwargs.get("prefix"), kwargs.get("suffix"), kwargs.get("dir")))
            return orig_mkstemp(*args, **kwargs)

        def _spy_fsync(fd: int) -> None:
            fsync_calls.append(fd)
            orig_fsync(fd)

        tempfile.mkstemp = _spy_mkstemp  # type: ignore[assignment]
        os.fsync = _spy_fsync  # type: ignore[assignment]
        try:
            store = _store(root)
            today = local_day_key(NOW_SUNSET_DAY)
            store.merge([DayRollup(day=today, models={"claude-fable-5-2": ModelUsage(input=5_000)})])
            written = build_dashboard(
                None,
                store,
                (),
                (),
                now=NOW_SUNSET_DAY,
                pricing=DEFAULT_PRICING,
                path=target,
                antigravity=_sunset_snapshot(NOW_SUNSET_DAY),
            )
        finally:
            tempfile.mkstemp = orig_mkstemp  # type: ignore[assignment]
            os.fsync = orig_fsync  # type: ignore[assignment]

        assert written == target
        assert target.exists()
        assert oct(target.stat().st_mode & 0o777) == "0o600"
        assert decoy.read_text(encoding="utf-8") == "DO_NOT_OVERWRITE", (
            "fixed dashboard.html.tmp symlink was followed!"
        )
        assert mkstemp_calls == [(".dashboard.html.", ".tmp", str(root))], mkstemp_calls
        assert len(fsync_calls) == 1, fsync_calls
        content = target.read_text(encoding="utf-8")
        _assert_no_forbidden(content, "written dashboard.html")
        assert EXPECTED_TITLE in content

        # Remove planted symlink so orphan assertion checks strictly real temp files.
        fixed_tmp_link.unlink()
        assert not list(root.glob("*.tmp")), f"unexpected .tmp files left behind: {list(root.iterdir())}"

        # Error during os.replace -> propagates error, preserves prior file, leaves ZERO .tmp orphans.
        prior_bytes = target.read_bytes()
        orig_replace = os.replace

        def _boom_replace(src: Any, dst: Any) -> None:
            raise OSError("simulated replace failure")

        os.replace = _boom_replace  # type: ignore[assignment]
        try:
            raised = False
            try:
                write_dashboard("<!doctype html><html><body>broken</body></html>", target)
            except OSError as exc:
                raised = "simulated replace failure" in str(exc)
            assert raised, "expected OSError from failing os.replace"
        finally:
            os.replace = orig_replace  # type: ignore[assignment]

        assert target.read_bytes() == prior_bytes, "failed replace must preserve previous dashboard.html"
        assert not [p for p in root.iterdir() if p.name.endswith(".tmp")], (
            f"orphan .tmp left after replace failure: {list(root.iterdir())}"
        )

        # Error during os.fsync -> propagates error, closes fd cleanly, leaves ZERO .tmp orphans.
        def _boom_fsync(_fd: int) -> None:
            raise OSError("simulated fsync failure")

        os.fsync = _boom_fsync  # type: ignore[assignment]
        try:
            raised_fsync = False
            try:
                build_dashboard(None, store, (), (), now=NOW_SUNSET_DAY, path=target)
            except OSError as exc:
                raised_fsync = "simulated fsync failure" in str(exc)
            assert raised_fsync, "expected OSError from failing os.fsync"
        finally:
            os.fsync = orig_fsync  # type: ignore[assignment]

        assert target.read_bytes() == prior_bytes
        assert not [p for p in root.iterdir() if p.name.endswith(".tmp")], (
            f"orphan .tmp left after fsync failure: {list(root.iterdir())}"
        )

        # Error before os.fdopen (e.g. os.fchmod fails) -> closes raw fd cleanly & removes .tmp orphan.
        orig_fchmod = os.fchmod

        def _boom_fchmod(_fd: int, _mode: int) -> None:
            raise OSError("simulated fchmod failure")

        os.fchmod = _boom_fchmod  # type: ignore[assignment]
        try:
            raised_fchmod = False
            try:
                write_dashboard("<!doctype html><html><body>nope</body></html>", target)
            except OSError as exc:
                raised_fchmod = "simulated fchmod failure" in str(exc)
            assert raised_fchmod, "expected OSError from failing os.fchmod"
        finally:
            os.fchmod = orig_fchmod  # type: ignore[assignment]

        assert target.read_bytes() == prior_bytes
        assert not [p for p in root.iterdir() if p.name.endswith(".tmp")], (
            f"orphan .tmp left after fchmod failure: {list(root.iterdir())}"
        )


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
