"""Comprehensive UI & integration tests for Antigravity, Belkins 7-Tab Bar,
Hub AGY Strip, Settings Strategy/Plan/Module controls, and cswap v1.2 Badges.

Covers:
  1. `themes/__init__.py`: `ThemeActions` defaulted callbacks
     (`open_antigravity_app`, `refresh_antigravity`, `set_autoswitch_strategy`).
  2. `themes/belkins.py`:
     - Spacious 5-tab primary bar at `W = 360.0` (`bar_w = 336.0 pt`), `sum(_TAB_WIDTHS) == 336.0`,
       exact `on_click_x` hit-testing for `"antigravity"` (`AGY`) and every tab,
       zero tab label truncation/overlap, and Gemini Sapphire-Blue palette roles.
     - Dark (DarkAqua) & Light (Aqua) AppKit rendering across all 7 tabs
       (`party`, `claude`, `codex`, `antigravity`, `dex`, `shop`, `config`) +
       both AGY sub-tabs (`gemini`, `all`), with unique block keys.
     - `AGY` tab: Header (plan tier, probe mode, `↻` refresh click), Status & Activity
       (surfaces, zero-PII activity, GCP health + incident headline, live quota bucket
       gauge bars, `local_catalog` setup hint), Models Availability Matrix (`24pt` rows,
       in-place `Gemini` vs `All + Partner` sub-tab toggle, status pills, sunset &
       context/effort meta, zero `MODEL_PLACEHOLDER_*`/email/key leaks), and Quick Actions
       (`Open App`, `Refresh`, `Copy Key Cmd`, `Copy Hook Cmd`).
     - Hub tab compact 36pt Antigravity strip across all 4 views (`luxury`, `detailed`,
       `bento`, `cleanmymac`), click routing to `"antigravity"`, clean hide when disabled
       or `None`.
     - Settings tab: `AGY: ON/OFF` toggle in `MODULES`, `AGY PLAN` 5-segment selector,
       and `STRATEGY` 4-segment selector (`best`, `weekly-first`, `consume-first`,
       `priority-consume-first`) with optimistic UI state.
     - Claude Party tab `cswap v1.2` badges: `P<tier>`, `LAPSED`, and
       `re-login in Xd` / `re-login in Xh` (within 7 days only) on active hero & standby rows.
  3. `app.py`:
     - `UiSnapshot.antigravity` default `None` + `autoswitch_strategy` default `"best"`.
     - `BackgroundWorker`: `AntigravityMonitor` cadence polling, zero I/O when
       `antigravity_enabled=False`, `_CMD_REFRESH` & `_CMD_REFRESH_ANTIGRAVITY`,
       `_CMD_SET_AUTOSWITCH_STRATEGY`, `antigravity=` forwarding to
       `build_fleet_reset_radar` and `build_dashboard`.
     - `title_show_antigravity=False` byte-identical title vs `True` (`✦G4` / `✦G4!`).
     - Fork-free `contracts.spawn_run` usage in `copy_text` and `_open_antigravity_app`.

Run directly::

    CC_USAGE_WIDGET_NO_REVEAL=1 ~/.local/share/uv/tools/claude-swap/bin/python tests/test_antigravity_ui.py
"""

from __future__ import annotations

import datetime as dt
import os
import subprocess
import sys
import tempfile
import traceback
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")

from cc_usage_widget import antigravity as agy_mod  # noqa: E402
from cc_usage_widget import app as app_mod  # noqa: E402
from cc_usage_widget import belkins_game  # noqa: E402
from cc_usage_widget import card_base  # noqa: E402
from cc_usage_widget.contracts import (  # noqa: E402
    SETTINGS_DEFAULTS,
    VENDOR_CLAUDE,
    VENDOR_CODEX,
    AccountRow,
    normalize_settings,
)
from cc_usage_widget.themes import ThemeActions  # noqa: E402
from cc_usage_widget.themes import belkins as belkins_theme  # noqa: E402

NOW = dt.datetime(2026, 11, 20, 14, 0, tzinfo=dt.timezone.utc).timestamp()


# ---------------------------------------------------------------------------
# Helpers & Recording Pen
# ---------------------------------------------------------------------------


def _iso(epoch: float) -> str:
    return dt.datetime.fromtimestamp(epoch, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class _RecPen:
    """Recording Pen stand-in capturing every text, pill, and fitted string."""

    hl = False

    def __init__(self) -> None:
        self._m = belkins_theme._Measure()
        self.texts: list[str] = []
        self.fitted_texts: list[tuple[str, str]] = []
        self.pills: list[tuple[str, str, str]] = []
        self.symbols: list[str] = []
        self.bars: list[tuple[float, float, float]] = []

    def width(self, *a: Any, **k: Any) -> float:
        return self._m.width(*a, **k)

    def fit(self, *a: Any, **k: Any) -> str:
        return self._m.fit(*a, **k)

    def text(
        self,
        s: str,
        x: float,
        y: float,
        size: float,
        weight: Any = "regular",
        role: Any = "label",
        *,
        mono: bool = False,
        right: bool = False,
        center: bool = False,
        maxw: float | None = None,
        code: bool = False,
        kern: float | None = None,
        rounded: bool = False,
    ) -> float:
        if s:
            self.texts.append(s)
            fitted = self._m.fit(
                s, size, weight, maxw, mono=mono, code=code, kern=kern, rounded=rounded
            )
            self.fitted_texts.append((s, fitted))
        return self._m.text(
            s,
            x,
            y,
            size,
            weight,
            role,
            mono=mono,
            right=right,
            center=center,
            maxw=maxw,
            code=code,
            kern=kern,
            rounded=rounded,
        )

    def chip(self, text_s: str, *a: Any, **k: Any) -> float:
        if text_s:
            self.texts.append(text_s)
        return self._m.chip(text_s, *a, **k)

    def pill(
        self,
        text_s: str,
        x: float,
        y: float,
        size: float = 10.0,
        *,
        role: Any = "accent_tag",
        bg: Any = "accent_pill",
        weight: Any = "semibold",
    ) -> float:
        if text_s:
            self.texts.append(text_s)
            self.pills.append((text_s, str(role), str(bg)))
        return self._m.pill(text_s, x, y, size, role=role, bg=bg, weight=weight)

    def symbol(self, name: str, *a: Any, **k: Any) -> float:
        if name:
            self.symbols.append(name)
        return self._m.symbol(name, *a, **k)

    def _noop(self, *a: Any, **k: Any) -> None:
        return None

    rrect = panel = bar = circle = line = _noop


def _paint_blocks(blocks: list[Any]) -> _RecPen:
    rec = _RecPen()
    for blk in blocks:
        if blk.paint is not None:
            blk.paint(rec, belkins_theme.W, blk.height)
    return rec


def _claude(
    slot: int,
    alias: str,
    *,
    is_active: bool = False,
    five_hour_pct: float | None = 25.0,
    seven_day_pct: float | None = 40.0,
    scoped_windows: tuple[tuple[str, float], ...] = (("Fable", 35.0),),
    priority: int = 0,
    plan_expired: bool = False,
    login_expires_at: float | None = None,
    plan_type: str = "claude_max_20x",
    disabled: bool = False,
) -> AccountRow:
    return AccountRow(
        slot=slot,
        alias=alias,
        email=f"{alias}@example.test",
        is_active=is_active,
        five_hour_pct=five_hour_pct,
        seven_day_pct=seven_day_pct,
        scoped_windows=scoped_windows,
        five_hour_resets_at=_iso(NOW + 3 * 3600),
        seven_day_resets_at=_iso(NOW + 4 * 86400),
        scoped_resets_at=(("Fable", _iso(NOW + 4 * 86400)),) if scoped_windows else (),
        vendor=VENDOR_CLAUDE,
        switchable=True,
        plan_type=plan_type,
        disabled=disabled,
        priority=priority,
        plan_expired=plan_expired,
        login_expires_at=login_expires_at,
    )


def _codex(slot: int, alias: str, *, is_active: bool = False, seven_day_pct: float = 20.0) -> AccountRow:
    return AccountRow(
        slot=slot,
        alias=alias,
        email=f"{alias}@codex.test",
        is_active=is_active,
        five_hour_pct=None,
        seven_day_pct=seven_day_pct,
        seven_day_resets_at=_iso(NOW + 3 * 86400),
        soonest_reset_at=NOW + 3 * 86400,
        vendor=VENDOR_CODEX,
        switchable=False,
        plan_type="pro",
    )


def _sample_agy_snapshot(
    *,
    probe_mode: str = "live_api",
    plan_tier: str = "pro",
    health_status: str = "operational",
    health_headline: str = "",
    api_http_status: int | None = 200,
    api_latency_ms: float | None = 118.0,
    api_error: str = "",
    with_buckets: bool = True,
    with_capped_model: bool = False,
    with_dirty_row: bool = False,
) -> agy_mod.AntigravitySnapshot:
    buckets: tuple[agy_mod.AntigravityQuotaBucket, ...] = ()
    if with_buckets:
        buckets = (
            agy_mod.AntigravityQuotaBucket(
                bucket_id="gemini-5h",
                label="Gemini 5h",
                remaining_fraction=0.62,
                used_pct=38.0,
                remaining_amount=None,
                resets_at_epoch=NOW + 2 * 3600,
                reset_label="16:00",
                disabled=False,
            ),
            agy_mod.AntigravityQuotaBucket(
                bucket_id="gemini-weekly",
                label="Gemini 7d",
                remaining_fraction=0.12,
                used_pct=88.0,
                remaining_amount=None,
                resets_at_epoch=NOW + 3 * 86400,
                reset_label="Mon 14:00",
                disabled=False,
            ),
        )
    models: list[agy_mod.AntigravityModelRow] = [
        agy_mod.AntigravityModelRow(
            model_id="gemini-4-neon",
            display_name="Gemini 4 Neon",
            family="gemini-4",
            provider="google",
            status="capped" if with_capped_model else ("ready" if probe_mode == "live_api" else "plan_ok"),
            status_label="Capped" if with_capped_model else ("Ready" if probe_mode == "live_api" else "Plan ✓"),
            tier_badge="Pro+",
            context_tokens=1_048_576,
            output_tokens=65_536,
            thinking_levels=("low", "medium", "high", "xhigh"),
            plans=("pro", "ultra", "enterprise"),
            deprecation_date=None,
            live_verified=(probe_mode == "live_api"),
            quota_bucket="gemini-5h",
            used_pct=100.0 if with_capped_model else 38.0,
            resets_at_epoch=NOW + 2 * 3600,
        ),
        agy_mod.AntigravityModelRow(
            model_id="gemini-4-carbon",
            display_name="Gemini 4 Carbon",
            family="gemini-4",
            provider="google",
            status="warn",
            status_label="88%",
            tier_badge="Pro+",
            context_tokens=1_048_576,
            output_tokens=65_536,
            thinking_levels=("low", "medium", "high"),
            plans=("pro", "ultra", "enterprise"),
            deprecation_date=None,
            live_verified=True,
            quota_bucket="gemini-weekly",
            used_pct=88.0,
            resets_at_epoch=NOW + 3 * 86400,
        ),
        agy_mod.AntigravityModelRow(
            model_id="gemini-4-argon",
            display_name="Gemini 4 Argon",
            family="gemini-4",
            provider="google",
            status="degraded" if health_status != "operational" else "plan_ok",
            status_label="Degraded" if health_status != "operational" else "Plan ✓",
            tier_badge="Pro+",
            context_tokens=1_048_576,
            output_tokens=65_536,
            thinking_levels=("low", "medium", "high"),
            plans=("pro", "ultra", "enterprise"),
            deprecation_date="2026-11-30",
            live_verified=False,
            quota_bucket=None,
            used_pct=None,
            resets_at_epoch=None,
        ),
        agy_mod.AntigravityModelRow(
            model_id="gemini-3.6-flash",
            display_name="Gemini 3.6 Flash",
            family="gemini-3",
            provider="google",
            status="locked",
            status_label="Ent",
            tier_badge="Ent",
            context_tokens=1_048_576,
            output_tokens=65_536,
            thinking_levels=("low", "medium", "high"),
            plans=("enterprise",),
            deprecation_date=None,
            live_verified=False,
            quota_bucket=None,
            used_pct=None,
            resets_at_epoch=None,
        ),
        agy_mod.AntigravityModelRow(
            model_id="claude-opus-5-5",
            display_name="Claude Opus 5.5",
            family="partner",
            provider="anthropic",
            status="unavailable",
            status_label="Unavail",
            tier_badge="Pro+",
            context_tokens=200_000,
            output_tokens=64_000,
            thinking_levels=("low", "medium", "high", "max"),
            plans=("pro", "ultra", "enterprise"),
            deprecation_date=None,
            live_verified=False,
            quota_bucket=None,
            used_pct=None,
            resets_at_epoch=None,
        ),
    ]
    if with_dirty_row:
        models.append(
            agy_mod.AntigravityModelRow(
                model_id="MODEL_PLACEHOLDER_M535",
                display_name="MODEL_PLACEHOLDER_M535",
                family="gemini-4",
                provider="google",
                status="ready",
                status_label="Ready",
                tier_badge="Pro+",
                context_tokens=None,
                output_tokens=None,
                thinking_levels=(),
                plans=("pro",),
                deprecation_date=None,
                live_verified=False,
                quota_bucket=None,
                used_pct=None,
                resets_at_epoch=None,
            )
        )
    return agy_mod.AntigravitySnapshot(
        generated_at=NOW,
        probe_mode=probe_mode,
        plan_tier=plan_tier,
        api_key_configured=(probe_mode in ("live_api", "live_api+cli")),
        api_http_status=api_http_status,
        api_latency_ms=api_latency_ms,
        api_error=api_error,
        service_health=agy_mod.AntigravityServiceHealth(
            status=health_status,
            active_incidents=1 if health_status in ("degraded", "outage") else 0,
            headline=health_headline,
            checked_at=NOW,
        ),
        activity=agy_mod.AntigravityLocalActivity(
            app_installed=True,
            app_version="2.35.2",
            ide_installed=True,
            ide_version="2.5.5",
            cli_installed=(probe_mode in ("cli_live", "live_api+cli")),
            cli_version="1.4.0" if probe_mode in ("cli_live", "live_api+cli") else "",
            total_conversations=442,
            running_conversations=4,
            active_24h=124,
            active_7d=251,
            configured_model="gemini-4-neon",
            model_provider="google",
            use_g1_credits=False,
            plugin_count=10,
        ),
        quota_buckets=buckets,
        models=tuple(models),
        notes=(),
    )


def _full_snapshot(
    *,
    agy: Any = None,
    hub_view: str = "luxury",
    extra_settings: dict[str, Any] | None = None,
    strategy: str = "best",
) -> app_mod.UiSnapshot:
    claude_rows = (
        _claude(
            1,
            "vlad",
            is_active=True,
            priority=1,
            login_expires_at=NOW + 3 * 86400 + 1800,  # 3d remaining -> re-login in 3d
        ),
        _claude(
            2,
            "dina",
            is_active=False,
            priority=2,
            plan_expired=True,
            login_expires_at=NOW + 12 * 3600,  # 12h remaining -> re-login in 12h
        ),
        _claude(
            3,
            "ana",
            is_active=False,
            priority=0,
            plan_expired=False,
            login_expires_at=NOW + 15 * 86400,  # > 7d -> MUST NOT show re-login indicator
        ),
    )
    codex_rows = (
        _codex(-1, "codex_main", is_active=True, seven_day_pct=25.0),
        _codex(-2, "codex_alt", is_active=False, seven_day_pct=10.0),
    )
    settings = normalize_settings(
        {
            **SETTINGS_DEFAULTS,
            "menu_theme": "belkins",
            "belkins_hub_view": hub_view,
            "antigravity_enabled": True,
            **(extra_settings or {}),
        }
    )
    return app_mod.UiSnapshot(
        settings=settings,
        accounts=claude_rows,
        active=claude_rows[0],
        quota_rows=codex_rows,
        autoswitch_enabled=True,
        autoswitch_threshold=85.0,
        autoswitch_models=("all",),
        autoswitch_strategy=strategy,
        antigravity=agy,
    )


# ---------------------------------------------------------------------------
# 1. ThemeActions & Weighted 7-Tab Bar
# ---------------------------------------------------------------------------


def test_theme_actions_defaults_and_spacious_5_tab_bar() -> None:
    acts = ThemeActions()
    assert callable(acts.open_antigravity_app) and acts.open_antigravity_app() is None
    assert callable(acts.refresh_antigravity) and acts.refresh_antigravity() is None
    assert callable(acts.set_autoswitch_strategy) and acts.set_autoswitch_strategy("weekly-first") is None

    # 5 spacious primary tabs; Evo/Vault/Settings stay reachable views (header pills / dock gear)
    assert len(belkins_theme.TABS) == 5
    assert belkins_theme.TABS == belkins_theme.PRIMARY_TABS == (
        ("party", "Hub"),
        ("claude", "Claude"),
        ("codex", "Codex"),
        ("mac", "Mac"),
        ("antigravity", "AGY"),
    )
    assert [t for t, _ in belkins_theme.ALL_TABS] == [
        "party", "claude", "codex", "mac", "antigravity", "dex", "shop", "config",
    ]
    assert belkins_theme._TAB_WIDTHS == (58.0, 74.0, 70.0, 62.0, 72.0)
    assert min(belkins_theme._TAB_WIDTHS) >= 58.0
    assert sum(belkins_theme._TAB_WIDTHS) == 336.0
    assert sum(belkins_theme._TAB_WIDTHS) == card_base.W - 2.0 * belkins_theme.CARD_X
    assert belkins_theme._TAB_ICONS["antigravity"] == "atom"
    assert belkins_theme._TAB_ACCENTS["antigravity"] == "belkins_agy_rule"

    orig_tab = belkins_theme.get_active_tab()
    try:
        tab_bar = belkins_theme._tab_bar_block(3, 2)
        assert callable(tab_bar.on_click_x)
        bounds = belkins_theme._tab_bounds()
        assert len(bounds) == 5

        # Exact AGY span: 12 + 58 + 74 + 70 + 62 = 276.0 .. 348.0
        agy_bound = next(b for b in bounds if b[0] == "antigravity")
        assert agy_bound == ("antigravity", "AGY", 276.0, 348.0), agy_bound

        # Hit-test midpoint & boundaries of every tab
        for tid, _lbl, x0, x1 in bounds:
            tab_bar.on_click_x((x0 + x1) / 2.0)
            assert belkins_theme.get_active_tab() == tid, (tid, x0, x1)

        tab_bar.on_click_x(275.5)
        assert belkins_theme.get_active_tab() == "mac"
        tab_bar.on_click_x(276.5)
        assert belkins_theme.get_active_tab() == "antigravity"
        tab_bar.on_click_x(347.5)
        assert belkins_theme.get_active_tab() == "antigravity"

        # Every one of the 8 view ids still routes through set_active_tab
        for tid, _lbl in belkins_theme.ALL_TABS:
            belkins_theme.set_active_tab(tid)
            assert belkins_theme.get_active_tab() == tid

        # Paint tab bar and verify ZERO label truncation on any of the 5 tabs!
        rec = _paint_blocks([tab_bar])
        expected_labels = [lbl for _, lbl in belkins_theme.TABS]
        for lbl in expected_labels:
            matches = [fitted for orig, fitted in rec.fitted_texts if orig == lbl]
            assert matches, f"tab label {lbl!r} was not painted"
            assert all(f == lbl and "…" not in f for f in matches), (lbl, matches)
        for gone in ("Evo", "Vault", "Settings"):
            assert not any(orig == gone for orig, _f in rec.fitted_texts), gone
    finally:
        belkins_theme.set_active_tab(orig_tab)


# ---------------------------------------------------------------------------
# 2. All 7 Tabs Dark & Light Rendering + AGY Tab Deep Checks
# ---------------------------------------------------------------------------


def _every_view() -> list[tuple[str, Any]]:
    """``(label, show)`` for every view the panel can draw: each id in ``ALL_TABS`` (the 5 bar tabs,
    Evo and Vault behind the header pills, Settings behind the dock gear) and each subtab of the
    views that have them. ``show()`` makes that view the active one."""

    def at(tab: str, setter: Any = None, sub: str | None = None) -> Any:
        def show() -> None:
            if setter is not None:
                setter(sub)
            belkins_theme.set_active_tab(tab)
        return show

    subs: dict[str, tuple[Any, tuple[str, ...]]] = {
        "dex": (belkins_theme.set_dex_subtab, ("pokedex", "trophies")),
        "shop": (belkins_theme.set_shop_subtab, ("gear", "style")),
        "config": (belkins_theme.set_cfg_subtab, ("display", "engine")),
        "antigravity": (belkins_theme.set_agy_subtab, ("gemini", "all")),
    }
    out: list[tuple[str, Any]] = []
    for tid, _lbl in belkins_theme.ALL_TABS:
        if tid in subs:
            setter, names = subs[tid]
            out.extend((f"{tid}/{name}", at(tid, setter, name)) for name in names)
        else:
            out.append((tid, at(tid)))
    return out


def test_all_7_tabs_dark_light_and_antigravity_tab_features() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        orig_path = belkins_game._shop_save_path
        orig_tab = belkins_theme.get_active_tab()
        orig_agy_sub = belkins_theme.get_agy_subtab()
        orig_agy_note = belkins_theme._LAST_AGY_NOTE
        try:
            belkins_game._shop_save_path = lambda: Path(tmp) / "belkins_shop.json"
            belkins_theme._LIVE_SETTINGS.clear()
            belkins_theme._LAST_AGY_NOTE = ""
            belkins_theme.set_agy_subtab("gemini")

            opened_app: list[bool] = []
            refreshed_agy: list[bool] = []
            copied: list[str] = []
            base_acts = ThemeActions(
                open_antigravity_app=lambda: opened_app.append(True),
                refresh_antigravity=lambda: refreshed_agy.append(True),
            )
            acts = SimpleNamespace(
                **{k: getattr(base_acts, k) for k in ThemeActions.__dataclass_fields__},
                copy_text=lambda txt: (copied.append(txt), True)[1],
            )

            agy = _sample_agy_snapshot(
                probe_mode="live_api",
                plan_tier="pro",
                health_status="degraded",
                health_headline="Vertex Gemini latency spike contact ops@leak.example AIzaSy01234567890123456789",
                with_buckets=True,
                with_dirty_row=True,
            )
            snap = _full_snapshot(agy=agy)
            blocks = belkins_theme.build(snap, NOW, acts)

            # Unique block keys across all 7 tabs & subtabs
            keys = [b.key for b in blocks]
            assert len(keys) == len(set(keys)), f"duplicate keys: {keys}"

            # Render EVERY view, not only the 5 bar tabs: Evo and Vault still open from the header
            # pills and Settings from the dock gear (review SHOULD 14), each with its subtabs.
            views = _every_view()
            assert len(belkins_theme.ALL_TABS) == 8, belkins_theme.ALL_TABS
            assert {"dex/pokedex", "dex/trophies", "shop/gear", "shop/style", "config/display",
                    "config/engine", "antigravity/all"} <= {lbl for lbl, _ in views}, views
            for label, show in views:
                show()
                vis = [b for b in blocks if b.is_visible is None or b.is_visible()]
                assert vis, f"no visible blocks on view {label}"
                rec = _paint_blocks(vis)
                assert rec.texts, f"no text painted on view {label}"

            if card_base.available():
                from AppKit import (
                    NSAppearance,
                    NSAppearanceNameAqua,
                    NSAppearanceNameDarkAqua,
                    NSImage,
                )

                prev_app = NSAppearance.currentAppearance()
                try:
                    for app_name in (NSAppearanceNameDarkAqua, NSAppearanceNameAqua):
                        NSAppearance.setCurrentAppearance_(NSAppearance.appearanceNamed_(app_name))
                        for _label, show in views:
                            show()
                            vis = [b for b in blocks if b.is_visible is None or b.is_visible()]
                            for blk in vis:
                                img = NSImage.alloc().initWithSize_((card_base.W, max(1.0, blk.height)))
                                img.lockFocus()
                                try:
                                    blk.paint(card_base.Pen(False), card_base.W, blk.height)
                                finally:
                                    img.unlockFocus()
                finally:
                    NSAppearance.setCurrentAppearance_(prev_app)

            # The sweep leaves each view on its last subtab; put the defaults back.
            belkins_theme.set_cfg_subtab("display")
            belkins_theme.set_dex_subtab("pokedex")
            belkins_theme.set_shop_subtab("gear")

            # Deep check on `antigravity` tab (`gemini` subtab)
            belkins_theme.set_active_tab("antigravity")
            belkins_theme.set_agy_subtab("gemini")
            agy_vis_gem = [b for b in blocks if b.tab == "antigravity" and b.is_visible()]
            rec_gem = _paint_blocks(agy_vis_gem)

            assert "Antigravity · Gemini" in rec_gem.texts, rec_gem.texts
            assert any("Pro" == p[0] for p in rec_gem.pills), rec_gem.pills
            assert any("Degraded" == p[0] for p in rec_gem.pills), rec_gem.pills
            assert any("App v2.35" in t and "IDE v2.5" in t for t in rec_gem.texts), rec_gem.texts
            assert any("124/24h · 4 running" in t for t in rec_gem.texts), rec_gem.texts
            assert any("Gemini Health: Degraded" in t for t in rec_gem.texts), rec_gem.texts
            assert any("Vertex Gemini latency spike" in t for t in rec_gem.texts), rec_gem.texts
            # Live quota buckets
            assert any("Gemini 5h" in t for t in rec_gem.texts), rec_gem.texts
            assert any("38%" in t for t in rec_gem.texts), rec_gem.texts
            assert any("Gemini 7d" in t for t in rec_gem.texts), rec_gem.texts
            # Gemini models visible; Partner model hidden in `gemini` subtab
            assert "Gemini 4 Neon" in rec_gem.texts, rec_gem.texts
            assert "Gemini 4 Argon" in rec_gem.texts, rec_gem.texts
            assert any("1M · xhigh" in t for t in rec_gem.texts), rec_gem.texts
            assert any("Sunset Nov 30" in t for t in rec_gem.texts), rec_gem.texts
            assert "Claude Opus 5.5" not in rec_gem.texts, rec_gem.texts
            # Compact 24pt model rows
            model_blocks_gem = [b for b in agy_vis_gem if b.key.startswith("belkins-agy-model-gemini-")]
            assert model_blocks_gem and all(b.height == 24.0 for b in model_blocks_gem)

            # Privacy & placeholder guard: ZERO placeholders, emails, or API keys anywhere!
            for b in agy_vis_gem:
                assert "MODEL_PLACEHOLDER" not in b.tooltip and "MODEL_PLACEHOLDER" not in b.ax
                assert "ops@leak.example" not in b.tooltip and "AIzaSy" not in b.tooltip
            for t in rec_gem.texts:
                assert "MODEL_PLACEHOLDER" not in t, t
                assert "ops@leak.example" not in t, t
                assert "AIzaSy" not in t, t

            # Toggle sub-tab in-place to `all` (`All + Partner`)
            sub_blk = next(b for b in agy_vis_gem if b.key == "belkins-agy-subtabs-gemini")
            assert sub_blk.keep_open is True and callable(sub_blk.on_click_x)
            sub_blk.on_click_x(belkins_theme.W * 0.75)
            assert belkins_theme.get_agy_subtab() == "all"
            agy_vis_all = [b for b in blocks if b.tab == "antigravity" and b.is_visible()]
            rec_all = _paint_blocks(agy_vis_all)
            assert "Claude Opus 5.5" in rec_all.texts, rec_all.texts
            assert any(p[0] == "Unavail" for p in rec_all.pills), rec_all.pills
            # Toggle back to `gemini`
            sub_all = next(b for b in agy_vis_all if b.key == "belkins-agy-subtabs-all")
            sub_all.on_click_x(belkins_theme.W * 0.25)
            assert belkins_theme.get_agy_subtab() == "gemini"

            # Header `↻` click triggers refresh_antigravity
            head_blk = next(b for b in agy_vis_gem if b.key == "belkins-agy-head-gemini")
            assert head_blk.keep_open is True and callable(head_blk.on_click_x)
            head_blk.on_click_x(belkins_theme.X1 - 4.0)
            assert len(refreshed_agy) == 1

            # Quick Actions: Open App, Refresh, Copy Key Cmd, Copy Hook Cmd
            qa_blk = next(b for b in agy_vis_gem if b.key == "belkins-agy-actions-gemini")
            qa_w = (belkins_theme.W_INNER - 12.0) / 4.0
            qa_blk.on_click_x(belkins_theme.X0 + qa_w * 0.5)
            assert len(opened_app) == 1
            qa_blk.on_click_x(belkins_theme.X0 + (qa_w + 4.0) * 1 + qa_w * 0.5)
            assert len(refreshed_agy) == 2
            qa_blk.on_click_x(belkins_theme.X0 + (qa_w + 4.0) * 2 + qa_w * 0.5)
            assert copied[-1] == "bswap agy key set", copied
            qa_blk.on_click_x(belkins_theme.X0 + (qa_w + 4.0) * 3 + qa_w * 0.5)
            assert copied[-1] == "bswap agy hook", copied

            # Local catalog mode shows honest setup hint
            belkins_theme._LAST_AGY_NOTE = ""
            snap_cat = _full_snapshot(
                agy=_sample_agy_snapshot(
                    probe_mode="local_catalog",
                    health_status="operational",
                    api_http_status=None,
                    api_latency_ms=None,
                    with_buckets=False,
                )
            )
            blocks_cat = belkins_theme.build(snap_cat, NOW, ThemeActions())
            agy_cat = [b for b in blocks_cat if b.tab == "antigravity" and b.is_visible()]
            rec_cat = _paint_blocks(agy_cat)
            assert any("bswap agy key set" in t for t in rec_cat.texts), rec_cat.texts
            assert any(p[0] == "App v2.35" for p in rec_cat.pills), rec_cat.pills
        finally:
            belkins_theme._LAST_AGY_NOTE = orig_agy_note
            belkins_theme.set_agy_subtab(orig_agy_sub)
            belkins_theme.set_active_tab(orig_tab)
            belkins_theme._LIVE_SETTINGS.clear()
            belkins_game._shop_save_path = orig_path


# ---------------------------------------------------------------------------
# 3. Hub Compact Antigravity Strip & Disabled State
# ---------------------------------------------------------------------------


def test_hub_antigravity_strip_views_click_and_disabled() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        orig_path = belkins_game._shop_save_path
        orig_tab = belkins_theme.get_active_tab()
        try:
            belkins_game._shop_save_path = lambda: Path(tmp) / "belkins_shop.json"
            belkins_theme._LIVE_SETTINGS.clear()

            agy = _sample_agy_snapshot(probe_mode="live_api", health_status="operational")
            for view_mode in ("luxury", "detailed", "bento", "cleanmymac"):
                belkins_theme.set_active_tab("party")
                snap = _full_snapshot(agy=agy, hub_view=view_mode)
                blocks = belkins_theme.build(snap, NOW, ThemeActions())
                strips = [
                    b for b in blocks if b.key.endswith("-agy-strip") and (b.is_visible is None or b.is_visible())
                ]
                assert len(strips) == 1, (view_mode, [b.key for b in strips])
                strip = strips[0]
                assert strip.height == 36.0
                assert strip.keep_open is True
                rec = _paint_blocks([strip])
                assert any("Antigravity · Gemini 4" in t and "App v2.35" in t for t in rec.texts), rec.texts
                assert any(p[0] == "Models ▸" for p in rec.pills), rec.pills
                strip.action()
                assert belkins_theme.get_active_tab() == "antigravity"

            # Disabled / None hides Hub strip cleanly
            for snap_hidden in (
                _full_snapshot(agy=None),
                _full_snapshot(agy=agy, extra_settings={"antigravity_enabled": False}),
                _full_snapshot(agy=_sample_agy_snapshot(probe_mode="disabled")),
            ):
                belkins_theme.set_active_tab("party")
                blocks_h = belkins_theme.build(snap_hidden, NOW, ThemeActions())
                assert not any(b.key.endswith("-agy-strip") for b in blocks_h)

            # Disabled AGY tab renders honest disabled card + Enable button
            snap_off = _full_snapshot(agy=None, extra_settings={"antigravity_enabled": False})
            saved: list[tuple[str, Any]] = []
            refreshed: list[bool] = []
            acts = ThemeActions(
                set_setting=lambda k, v: saved.append((k, v)),
                refresh_antigravity=lambda: refreshed.append(True),
            )
            belkins_theme.set_active_tab("antigravity")
            blocks_off = belkins_theme.build(snap_off, NOW, acts)
            vis_off = [b for b in blocks_off if b.tab == "antigravity" and b.is_visible()]
            rec_off = _paint_blocks(vis_off)
            assert any(p[0] == "Disabled" for p in rec_off.pills), rec_off.pills
            en_blk = next(b for b in vis_off if b.key.startswith("belkins-agy-dis-body-"))
            en_blk.action()
            assert ("antigravity_enabled", True) in saved
            assert len(refreshed) == 1
        finally:
            belkins_theme.set_active_tab(orig_tab)
            belkins_theme._LIVE_SETTINGS.clear()
            belkins_game._shop_save_path = orig_path


# ---------------------------------------------------------------------------
# 4. Settings Tab: AGY Toggle, AGY PLAN & 4-Strategy Selector
# ---------------------------------------------------------------------------


def test_settings_tab_agy_toggle_plan_and_strategy() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        orig_path = belkins_game._shop_save_path
        orig_tab = belkins_theme.get_active_tab()
        orig_note = belkins_theme._LAST_CFG_NOTE
        try:
            belkins_game._shop_save_path = lambda: Path(tmp) / "belkins_shop.json"
            belkins_theme._LIVE_SETTINGS.clear()
            belkins_theme._LAST_CFG_NOTE = ""
            belkins_theme.set_active_tab("config")

            saved: list[tuple[str, Any]] = []
            strategies: list[str] = []
            acts = ThemeActions(
                set_setting=lambda k, v: saved.append((k, v)),
                set_autoswitch_strategy=lambda s: strategies.append(s),
            )
            snap = _full_snapshot(agy=_sample_agy_snapshot(), strategy="best")
            blocks = belkins_theme.build(snap, NOW, acts)

            # 1. MODULES: AGY: ON -> AGY: OFF
            mod_bar = next(b for b in blocks if b.key == "belkins-cfg-engine-bar")
            rec_m1 = _paint_blocks([mod_bar])
            assert "AGY: ON" in rec_m1.texts, rec_m1.texts
            seg4_w = (belkins_theme.W_INNER - 12.0) / 4.0
            mod_bar.on_click_x(belkins_theme.X0 + (seg4_w + 4.0) * 3 + seg4_w * 0.5)
            assert saved[-1] == ("antigravity_enabled", False), saved
            rec_m2 = _paint_blocks([mod_bar])
            assert "AGY: OFF" in rec_m2.texts, rec_m2.texts

            # 2. AGY PLAN: Auto | Free | Pro | Ultra | Ent
            plan_bar = next(b for b in blocks if b.key == "belkins-cfg-agy-plan-bar")
            rec_p = _paint_blocks([plan_bar])
            for lbl in ("Auto", "Free", "Pro", "Ultra", "Ent"):
                assert lbl in rec_p.texts, rec_p.texts
            seg5_w = (belkins_theme.W_INNER - 16.0) / 5.0
            for idx, expected_plan in enumerate(("auto", "free", "pro", "ultra", "enterprise")):
                plan_bar.on_click_x(belkins_theme.X0 + (seg5_w + 4.0) * idx + seg5_w * 0.5)
                assert saved[-1] == ("antigravity_plan", expected_plan), (idx, saved)

            # 3. STRATEGY: Best | Weekly | Consume | Prio
            strat_bar = next(b for b in blocks if b.key == "belkins-cfg-strategy-bar")
            rec_s = _paint_blocks([strat_bar])
            for lbl in ("Best", "Weekly", "Consume", "Prio"):
                assert lbl in rec_s.texts, rec_s.texts
            for idx, expected_strat in enumerate(
                ("best", "weekly-first", "consume-first", "priority-consume-first")
            ):
                strat_bar.on_click_x(belkins_theme.X0 + (seg4_w + 4.0) * idx + seg4_w * 0.5)
                assert strategies[-1] == expected_strat, (idx, strategies)
                assert belkins_theme._LIVE_AUTOSWITCH_STRATEGY == expected_strat
        finally:
            belkins_theme._LAST_CFG_NOTE = orig_note
            belkins_theme.set_active_tab(orig_tab)
            belkins_theme._LIVE_SETTINGS.clear()
            belkins_game._shop_save_path = orig_path


# ---------------------------------------------------------------------------
# 5. Claude Party Tab `cswap v1.2` Badges (P<tier>, LAPSED, re-login in Xd/Xh)
# ---------------------------------------------------------------------------


def test_claude_party_cswap_v12_badges() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        orig_path = belkins_game._shop_save_path
        orig_tab = belkins_theme.get_active_tab()
        try:
            belkins_game._shop_save_path = lambda: Path(tmp) / "belkins_shop.json"
            belkins_theme._LIVE_SETTINGS.clear()
            belkins_theme.set_active_tab("claude")

            snap = _full_snapshot(agy=None)
            blocks = belkins_theme.build(snap, NOW, ThemeActions())

            # Active hero (#1 vlad): priority=1, login expires in 3d
            hero_blk = next(b for b in blocks if b.key == "belkins-claude-active")
            rec_h = _paint_blocks([hero_blk])
            assert any(p[0] == "P1" for p in rec_h.pills), rec_h.pills
            assert any("re-login in 3d" in t for t in rec_h.texts), rec_h.texts
            assert not any(p[0] == "LAPSED" for p in rec_h.pills), rec_h.pills

            # Standby row (#2 dina): priority=2, plan_expired=True, login expires in 12h
            dina_blk = next(b for b in blocks if b.key == "belkins-claude-2")
            rec_d = _paint_blocks([dina_blk])
            assert any(p[0] == "LAPSED" and p[1] == "crit_text" for p in rec_d.pills), rec_d.pills
            assert any(p[0] == "P2" for p in rec_d.pills), rec_d.pills
            assert any("re-login in 12h" in t for t in rec_d.texts), rec_d.texts

            # Standby row (#3 ana): priority=0, plan_expired=False, login expires in 15d (> 7d)
            ana_blk = next(b for b in blocks if b.key == "belkins-claude-3")
            rec_a = _paint_blocks([ana_blk])
            assert not any(p[0] == "LAPSED" for p in rec_a.pills), rec_a.pills
            assert not any(p[0].startswith("P") and p[0][1:].isdigit() for p in rec_a.pills), rec_a.pills
            assert not any("re-login in" in t for t in rec_a.texts), rec_a.texts
        finally:
            belkins_theme.set_active_tab(orig_tab)
            belkins_theme._LIVE_SETTINGS.clear()
            belkins_game._shop_save_path = orig_path


# ---------------------------------------------------------------------------
# 6. App Integration: Title Chip, BackgroundWorker Monitor, Dashboard/Radar, spawn_run
# ---------------------------------------------------------------------------


def test_app_title_antigravity_opt_in_and_default_off() -> None:
    app = app_mod.CCUsageWidgetApp()
    try:
        base_settings = normalize_settings(
            {
                **SETTINGS_DEFAULTS,
                "title_show_icon": False,
                "title_show_cost": False,
                "title_show_antigravity": False,
                "antigravity_enabled": True,
            }
        )
        agy_ok = _sample_agy_snapshot(probe_mode="live_api", health_status="operational")
        snap_none = _full_snapshot(agy=None, extra_settings=base_settings)
        snap_off = _full_snapshot(agy=agy_ok, extra_settings=base_settings)

        # Default OFF: byte-for-byte identical!
        assert app.render_title(snap_off) == app.render_title(snap_none)
        assert "✦G4" not in app.render_title(snap_off)

        # Opt-in ON + operational -> `✦G4`
        snap_on = replace(snap_off, settings={**base_settings, "title_show_antigravity": True})
        title_on = app.render_title(snap_on)
        assert title_on.endswith("✦G4") and "✦G4!" not in title_on, title_on

        # Degraded health -> `✦G4!`
        agy_deg = _sample_agy_snapshot(probe_mode="live_api", health_status="degraded")
        snap_deg = replace(snap_on, antigravity=agy_deg)
        assert "✦G4!" in app.render_title(snap_deg), app.render_title(snap_deg)

        # Outage or capped -> `✦G4!`
        agy_cap = _sample_agy_snapshot(probe_mode="live_api", health_status="operational", with_capped_model=True)
        snap_cap = replace(snap_on, antigravity=agy_cap)
        assert "✦G4!" in app.render_title(snap_cap), app.render_title(snap_cap)

        # Disabled -> hidden even when title_show_antigravity=True
        snap_dis = replace(
            snap_on,
            settings={**snap_on.settings, "antigravity_enabled": False},
        )
        assert "✦G4" not in app.render_title(snap_dis), app.render_title(snap_dis)

        # Compact / icon_only -> hidden
        snap_compact = replace(snap_on, settings={**snap_on.settings, "title_compact": True})
        assert "✦G4" not in app.render_title(snap_compact)
        snap_icon = replace(snap_on, settings={**snap_on.settings, "title_view": "icon_only"})
        assert app.title_tokens(snap_icon) == []
    finally:
        app._running = False
        app._worker.stop(timeout=2.0)


def test_worker_antigravity_monitor_and_strategy_wiring() -> None:
    class _FakeMonitor:
        def __init__(self, snap: agy_mod.AntigravitySnapshot) -> None:
            self._snap = snap
            self.calls: list[bool] = []

        def snapshot(self) -> agy_mod.AntigravitySnapshot:
            return self._snap

        def refresh(self, *, force: bool = False) -> agy_mod.AntigravitySnapshot:
            self.calls.append(bool(force))
            return self._snap

    class _FakeAccounts:
        def __init__(self) -> None:
            self.strategy = "best"
            self.set_calls: list[str] = []

        def autoswitch_strategy(self) -> str:
            return self.strategy

        def set_autoswitch_strategy(self, s: str) -> bool:
            self.set_calls.append(s)
            self.strategy = s
            return True

    agy_snap = _sample_agy_snapshot(probe_mode="live_api")
    mon = _FakeMonitor(agy_snap)
    accs = _FakeAccounts()
    published: list[app_mod.UiSnapshot] = []

    # 1. Disabled -> skips ALL I/O and clears snapshot.antigravity to None
    disabled_settings = normalize_settings({**SETTINGS_DEFAULTS, "antigravity_enabled": False})
    worker = app_mod.BackgroundWorker(
        publish=published.append,
        snapshot=app_mod.UiSnapshot(settings=disabled_settings, antigravity=agy_snap),
        accounts=accs,  # type: ignore[arg-type]
        sources=(),
        antigravity=mon,
    )
    worker._run_antigravity_job(force=True)
    assert mon.calls == [], "must skip ALL I/O when antigravity_enabled is False"
    assert published and published[-1].antigravity is None

    # 2. Enable via _CMD_SET_SETTING -> triggers immediate refresh
    worker._handle_command((app_mod._CMD_SET_SETTING, ("antigravity_enabled", True)))
    assert mon.calls == [True], mon.calls
    assert published[-1].antigravity is agy_snap

    # 3. _CMD_REFRESH_ANTIGRAVITY forces refresh
    worker._handle_command((app_mod._CMD_REFRESH_ANTIGRAVITY, None))
    assert mon.calls == [True, True], mon.calls

    # 4. _CMD_SET_AUTOSWITCH_STRATEGY delegates to accounts & updates snapshot
    worker._handle_command((app_mod._CMD_SET_AUTOSWITCH_STRATEGY, "weekly-first"))
    assert accs.set_calls == ["weekly-first"], accs.set_calls
    assert published[-1].autoswitch_strategy == "weekly-first"


def test_copy_text_and_open_antigravity_use_spawn_run() -> None:
    calls: list[tuple[list[str], bytes | None]] = []
    orig_spawn = app_mod.spawn_run
    prev_env = os.environ.pop("CC_USAGE_WIDGET_NO_REVEAL", None)
    try:
        def _fake_spawn(argv: Any, *, timeout: float = 5.0, input_bytes: bytes | None = None, check: bool = False, **kw: Any) -> Any:
            del timeout, check, kw
            calls.append((list(argv), input_bytes))
            return subprocess.CompletedProcess(list(argv), 0, b"", b"")

        app_mod.spawn_run = _fake_spawn  # type: ignore[assignment]
        assert app_mod.copy_text("bswap agy key set") is True
        assert calls[-1] == (["pbcopy"], b"bswap agy key set"), calls

        assert app_mod._open_antigravity_app() is True
        assert calls[-1][0][0] == "open"
        assert calls[-1][0][1] in ("/Applications/Antigravity.app", "-a")

        # Suppressed when CC_USAGE_WIDGET_NO_REVEAL is set
        os.environ["CC_USAGE_WIDGET_NO_REVEAL"] = "1"
        before = len(calls)
        assert app_mod._open_antigravity_app() is False
        assert len(calls) == before
    finally:
        app_mod.spawn_run = orig_spawn  # type: ignore[assignment]
        if prev_env is not None:
            os.environ["CC_USAGE_WIDGET_NO_REVEAL"] = prev_env
        else:
            os.environ["CC_USAGE_WIDGET_NO_REVEAL"] = "1"


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


def main() -> int:
    tests = [
        test_theme_actions_defaults_and_spacious_5_tab_bar,
        test_all_7_tabs_dark_light_and_antigravity_tab_features,
        test_hub_antigravity_strip_views_click_and_disabled,
        test_settings_tab_agy_toggle_plan_and_strategy,
        test_claude_party_cswap_v12_badges,
        test_app_title_antigravity_opt_in_and_default_off,
        test_worker_antigravity_monitor_and_strategy_wiring,
        test_copy_text_and_open_antigravity_use_spawn_run,
    ]
    failed = 0
    for fn in tests:
        try:
            fn()
            print(f"PASS {fn.__name__}")
        except Exception:
            failed += 1
            print(f"FAIL {fn.__name__}")
            traceback.print_exc()
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
