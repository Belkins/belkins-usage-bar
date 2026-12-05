"""UI/UX Excellence, Live-Wake, WCAG AA Contrast & AppKit Lifecycle Gates.

Verifies every requirement from Wave-B (`ui_excellence`):
  Gate 1: Zero-Clip Geometry, Feedback Pill Clamp, Fixed AGY Height, ISO Resets & Keyboard/VoiceOver
  Gate 2: Height Budget (`Settings <= 620pt` / `<= 580pt` target, `Hub / luxury <= 760pt`)
  Gate 3: WCAG 2.1 AA Contrast (`>= 4.5:1` real AppKit sRGB alpha-composited Dark & Light, zero faint greys)
  Gate 4: Claude & Codex Action Parity, Secondary Themes (`tail_rows`, `cards`/`apple`/`dense`),
          Date-Aware Antigravity Sunsets, Thinking Guard & Strategy/Priority Clarity
  Gate 5: Settings Discoverability, Deferred NSMenu Rebuild During Tracking, Anti-Clobber
          `SettingsStore.reload_if_changed()`, Unfrozen Strategy, Live `<250ms` External Wake,
          Cross-Slot Rate-Limit Filter, Fresh-Over-Stale `_switch_targets()`, Launchd-Safe
          `update_app()` PATH/Log, Secure `0o700` Single-Branch Relogin Launcher & Brand Tooltip

Run standalone:
    CC_USAGE_WIDGET_NO_REVEAL=1 ~/.local/share/uv/tools/claude-swap/bin/python tests/test_ui_excellence.py
"""

from __future__ import annotations

import datetime as dt
import os
import stat
import sys
import tempfile
import traceback
from dataclasses import replace
from pathlib import Path
from typing import Any

os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cc_usage_widget import antigravity as agy_mod  # noqa: E402
from cc_usage_widget import app as app_mod  # noqa: E402
from cc_usage_widget import belkins_game  # noqa: E402
from cc_usage_widget import card_base  # noqa: E402
from cc_usage_widget import fleet  # noqa: E402
from cc_usage_widget import themes  # noqa: E402
from cc_usage_widget.contracts import (  # noqa: E402
    APP_BRAND,
    SETTINGS_DEFAULTS,
    VENDOR_CODEX,
    AccountRow,
    normalize_settings,
)
from cc_usage_widget.state import SettingsStore  # noqa: E402
from cc_usage_widget.themes import apple as apple_theme  # noqa: E402
from cc_usage_widget.themes import belkins as belkins_theme  # noqa: E402
from cc_usage_widget.themes import cards as cards_theme  # noqa: E402
from cc_usage_widget.themes import dense as dense_theme  # noqa: E402
from cc_usage_widget.updater import UpdateInfo  # noqa: E402

NOW = dt.datetime(2026, 11, 20, 14, 0, tzinfo=dt.timezone.utc).timestamp()


# ---------------------------------------------------------------------------
# Helpers: Real AppKit recording Pen & synthetic fixtures
# ---------------------------------------------------------------------------


class _RecordingPen(card_base.Pen):
    """Subclass of real AppKit Pen that measures with real CoreText/AppKit fonts
    without requiring an active CGContext, recording all text, pill, and role calls."""

    def __init__(self) -> None:
        super().__init__()
        self.texts: list[dict[str, Any]] = []
        self.pills: list[dict[str, Any]] = []
        self.rrects: list[dict[str, Any]] = []
        self.roles_used: set[str] = set()

    def text(
        self,
        s: str,
        x: float,
        baseline_y: float,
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
        if isinstance(role, str):
            self.roles_used.add(role)
        orig = str(s)
        fitted = (
            self.fit(orig, size, weight, maxw, mono=mono, code=code, kern=kern, rounded=rounded)
            if maxw is not None
            else orig
        )
        w = self.width(fitted, size, weight, mono=mono, code=code, kern=kern, rounded=rounded)
        if right:
            x0, x1 = x - w, x
        elif center:
            x0, x1 = x - w / 2.0, x + w / 2.0
        else:
            x0, x1 = x, x + w
        clipped = (fitted != orig) and ("…" in fitted)
        self.texts.append(
            {
                "orig": orig,
                "drawn": fitted,
                "x0": x0,
                "x1": x1,
                "y": baseline_y,
                "size": size,
                "role": role,
                "maxw": maxw,
                "clipped": clipped,
            }
        )
        return w

    def pill(
        self,
        text: str,
        x: float,
        baseline_y: float,
        size: float = 10.0,
        *,
        role: Any = "accent_tag",
        bg: Any = "accent_pill",
        weight: Any = "semibold",
    ) -> float:
        if isinstance(role, str):
            self.roles_used.add(role)
        if isinstance(bg, str):
            self.roles_used.add(bg)
        w = self.width(str(text), size, weight) + 11.0
        self.pills.append(
            {
                "text": str(text),
                "x0": x,
                "x1": x + w,
                "y": baseline_y,
                "w": w,
                "role": role,
                "bg": bg,
            }
        )
        return w

    def chip(
        self,
        text: str,
        x: float,
        baseline_y: float,
        size: float = 10.0,
        *,
        role: Any = "secondary",
        bg: Any = "chip",
        maxw: float | None = None,
        weight: Any = "regular",
    ) -> float:
        if isinstance(role, str):
            self.roles_used.add(role)
        if isinstance(bg, str):
            self.roles_used.add(bg)
        orig = str(text)
        fitted = self.fit(orig, size, weight, maxw) if maxw is not None else orig
        w = self.width(fitted, size, weight) + 10.0
        if (fitted != orig) and ("…" in fitted):
            self.texts.append(
                {
                    "orig": orig,
                    "drawn": fitted,
                    "x0": x,
                    "x1": x + w,
                    "y": baseline_y,
                    "size": size,
                    "role": role,
                    "maxw": maxw,
                    "clipped": True,
                }
            )
        return w

    def rrect(
        self,
        x: float,
        y: float,
        w: float,
        h: float,
        r: float,
        role: Any,
        *,
        stroke: Any = None,
        stroke_width: float = 0.5,
    ) -> None:
        if isinstance(role, str):
            self.roles_used.add(role)
        if isinstance(stroke, str):
            self.roles_used.add(stroke)
        self.rrects.append({"x": x, "y": y, "w": w, "h": h, "role": role})

    def panel(
        self,
        x: float,
        y: float,
        w: float,
        h: float,
        r: float,
        role: Any,
        *,
        stroke: Any = None,
        stroke_width: float = 0.5,
        top: bool = True,
        bottom: bool = True,
    ) -> None:
        if isinstance(role, str):
            self.roles_used.add(role)
        if isinstance(stroke, str):
            self.roles_used.add(stroke)

    def bar(self, *a: Any, **kw: Any) -> None:
        pass

    def line(self, *a: Any, **kw: Any) -> None:
        pass

    def circle(self, *a: Any, **kw: Any) -> None:
        pass

    def symbol(
        self,
        name: str,
        x: float,
        y: float,
        size: float,
        role: Any = "secondary",
        weight: Any = "regular",
        box: float | None = None,
        *,
        anchor: str = "topleft",
    ) -> float:
        if isinstance(role, str):
            self.roles_used.add(role)
        return float(box if box is not None else size)


def _rich_snapshot(
    *,
    theme: str = "belkins",
    hub_view: str = "luxury",
    with_update: bool = True,
    with_agy: bool = True,
    iso_reset: bool = False,
    now: float = NOW,
    extra_settings: dict[str, Any] | None = None,
    strategy: str | None = "weekly",
    sessions: tuple[Any, ...] = (),
) -> app_mod.UiSnapshot:
    s = normalize_settings(
        {
            **SETTINGS_DEFAULTS,
            "menu_theme": theme,
            "belkins_hub_view": hub_view,
            "belkins_slim_hero": False,
            "antigravity_enabled": with_agy,
            "reset_radar_enabled": True,
            **(extra_settings or {}),
        }
    )
    rst_5h = "2026-11-20T16:30:00Z" if iso_reset else "16:30"
    rst_7d = "2026-11-25T10:00:00Z" if iso_reset else "Nov 25 10:00"
    claude_rows = (
        AccountRow(
            slot=1,
            alias="vlad",
            email="vlad@example.com",
            is_active=True,
            plan_type="max",
            five_hour_pct=62.0,
            seven_day_pct=41.0,
            five_hour_resets_at=rst_5h,
            seven_day_resets_at=rst_7d,
            scoped_windows=(("Fable", 55.0), ("Sonnet", 22.0)),
            priority=2,
            usage_age_seconds=45.0,
        ),
        AccountRow(
            slot=2,
            alias="alex",
            email="alex@example.com",
            is_active=False,
            plan_type="max",
            five_hour_pct=18.0,
            seven_day_pct=24.0,
            five_hour_resets_at="15:05",
            seven_day_resets_at="Nov 22 09:00",
            scoped_windows=(("Fable", 14.0),),
            priority=1,
            usage_age_seconds=60.0,
        ),
        AccountRow(
            slot=3,
            alias="expired1",
            email="exp1@example.com",
            is_active=False,
            plan_type="max",
            five_hour_pct=0.0,
            seven_day_pct=0.0,
            usage_age_seconds=86400.0,
        ),
        AccountRow(
            slot=4,
            alias="expired2",
            email="exp2@example.com",
            is_active=False,
            plan_type="pro",
            five_hour_pct=0.0,
            seven_day_pct=0.0,
            plan_expired=True,
            usage_age_seconds=86400.0,
        ),
    )
    codex_rows = (
        AccountRow(
            slot=-1,
            alias="work",
            email="work@example.com",
            is_active=True,
            vendor=VENDOR_CODEX,
            plan_type="pro",
            five_hour_pct=34.0,
            seven_day_pct=28.0,
            five_hour_resets_at="15:40",
            seven_day_resets_at="Nov 23 08:00",
            usage_age_seconds=60.0,
            stale_after_seconds=21600.0,
            reset_credits_available=2,
            reset_credits_usable=1,
            priority=2,
        ),
        AccountRow(
            slot=-2,
            alias="backup",
            email="backup@example.com",
            is_active=False,
            vendor=VENDOR_CODEX,
            plan_type="pro",
            five_hour_pct=10.0,
            seven_day_pct=15.0,
            five_hour_resets_at="14:40",
            seven_day_resets_at="Nov 24 08:00",
            usage_age_seconds=60.0,
            stale_after_seconds=21600.0,
            plan_expired=True,
        ),
        AccountRow(
            slot=-3,
            alias="dead-cdx-1",
            email="d1@example.com",
            is_active=False,
            vendor=VENDOR_CODEX,
            plan_type="pro",
            attention_note="re-login needed",
            attention_kind="warn",
            usage_age_seconds=7200.0,
        ),
        AccountRow(
            slot=-4,
            alias="dead-cdx-2",
            email="d2@example.com",
            is_active=False,
            vendor=VENDOR_CODEX,
            plan_type="pro",
            attention_note="re-login needed",
            attention_kind="crit",
            usage_age_seconds=7200.0,
        ),
    )
    agy_snap = (
        agy_mod.collect_antigravity_snapshot(
            now=now,
            configured_plan="auto",
            discover_cli=False,
            probe_gcp=False,
        )
        if with_agy
        else None
    )
    upd = (
        UpdateInfo(
            current_version="1.4.0",
            latest_version="1.5.0",
            update_available=True,
            panel_update_available=True,
            checked_at=now,
            source="github",
        )
        if with_update
        else None
    )
    return app_mod.UiSnapshot(
        settings=s,
        accounts=claude_rows,
        active=claude_rows[0],
        quota_rows=codex_rows,
        account_notes={
            3: "re-login needed — refresh token dead; log in with Claude Code, then run: cswap add",
            4: "re-login needed — OAuth expired; log in with Claude Code, then run: cswap login 4",
        },
        account_note_kinds={3: "re-login needed", 4: "re-login needed"},
        autoswitch_enabled=True,
        autoswitch_threshold=85.0,
        autoswitch_strategy=strategy,
        accounts_at=now,
        antigravity=agy_snap,
        update_info=upd,
        sessions=sessions,
    )


def _srgb_to_lin(c: int) -> float:
    x = c / 255.0
    return x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4


def _contrast_ratio(fg: tuple[int, int, int], bg: tuple[int, int, int]) -> float:
    l1 = 0.2126 * _srgb_to_lin(fg[0]) + 0.7152 * _srgb_to_lin(fg[1]) + 0.0722 * _srgb_to_lin(fg[2])
    l2 = 0.2126 * _srgb_to_lin(bg[0]) + 0.7152 * _srgb_to_lin(bg[1]) + 0.0722 * _srgb_to_lin(bg[2])
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def _resolve_srgb(
    role_name: str,
    *,
    dark: bool,
    base_bg: tuple[int, int, int],
) -> tuple[int, int, int]:
    import AppKit

    belkins_theme._ensure_roles()
    app_name = AppKit.NSAppearanceNameDarkAqua if dark else AppKit.NSAppearanceNameAqua
    appearance = AppKit.NSAppearance.appearanceNamed_(app_name)
    out: list[tuple[int, int, int]] = []

    def _work() -> None:
        c = card_base._role(role_name)
        srgb = c.colorUsingColorSpace_(AppKit.NSColorSpace.sRGBColorSpace())
        r, g, b, a = (
            srgb.redComponent(),
            srgb.greenComponent(),
            srgb.blueComponent(),
            srgb.alphaComponent(),
        )
        rr = round((r * a + (base_bg[0] / 255.0) * (1.0 - a)) * 255.0)
        gg = round((g * a + (base_bg[1] / 255.0) * (1.0 - a)) * 255.0)
        bb = round((b * a + (base_bg[2] / 255.0) * (1.0 - a)) * 255.0)
        out.append((max(0, min(255, rr)), max(0, min(255, gg)), max(0, min(255, bb))))

    appearance.performAsCurrentDrawingAppearance_(_work)
    return out[0]


# ---------------------------------------------------------------------------
# Gate 1: Zero-Clip Geometry, Feedback Pill Clamp, Fixed AGY Height, ISO Resets & A11y
# ---------------------------------------------------------------------------


def test_gate1_zero_clip_geometry_pill_clamp_agy_height_iso_and_keyboard() -> None:
    assert card_base.available(), "AppKit required for geometry gate"
    with tempfile.TemporaryDirectory() as td:
        orig_path = belkins_game._shop_save_path
        orig_tab = belkins_theme.get_active_tab()
        orig_sub = belkins_theme.get_cfg_subtab()
        orig_note = belkins_theme._LAST_CFG_NOTE
        orig_agy_note = belkins_theme._LAST_AGY_NOTE
        orig_agy_sub = belkins_theme.get_agy_subtab()
        orig_dex_sub = belkins_theme._DEX_SUBTAB
        try:
            belkins_game._shop_save_path = lambda: Path(td) / "belkins_shop.json"
            belkins_theme._LIVE_SETTINGS.clear()
            belkins_theme._LAST_CFG_NOTE = ""
            belkins_theme._LAST_AGY_NOTE = ""

            snap = _rich_snapshot(hub_view="luxury", with_update=True, with_agy=True, iso_reset=True)
            # Check ISO-8601 parsing directly in app._reset_clock_epoch
            parsed_iso = app_mod._reset_clock_epoch("2026-11-20T16:30:00Z", NOW)
            assert parsed_iso is not None and abs(parsed_iso - (NOW + 2.5 * 3600)) < 5.0, parsed_iso

            saved_settings: list[tuple[str, Any]] = []
            acts = themes.ThemeActions(
                set_setting=lambda k, v: saved_settings.append((k, v)),
            )
            blocks = belkins_theme.build(snap, NOW, acts)

            # 1a. All 7 tabs + both Settings sub-tabs have ZERO clipped controls
            for tab in ("party", "claude", "codex", "antigravity", "dex", "shop", "config"):
                belkins_theme.set_active_tab(tab)
                subtabs = ("display", "engine") if tab == "config" else (None,)
                for sub in subtabs:
                    if sub is not None:
                        belkins_theme.set_cfg_subtab(sub)
                    vis = [b for b in blocks if b.is_visible is None or b.is_visible()]
                    for blk in vis:
                        if blk.paint is None:
                            continue
                        rp = _RecordingPen()
                        blk.paint(rp, belkins_theme.W, blk.height)
                        clipped = [
                            (t["orig"], t["drawn"], t["maxw"])
                            for t in rp.texts
                            if t["clipped"]
                        ]
                        assert not clipped, (tab, sub, blk.key, clipped)
                        if tab in ("party", "claude"):
                            raw_iso = [t["drawn"] for t in rp.texts if "2026-" in t["drawn"]]
                            assert not raw_iso, (tab, blk.key, raw_iso)

            # 1b. AGY Quota Buckets ("Gemini 4 Flash") & Evo Trophies (all 14 badges) -> 0 clips
            q_buckets = (
                agy_mod.AntigravityQuotaBucket(
                    bucket_id="gemini-4-flash",
                    label="Gemini 4 Flash",
                    remaining_fraction=0.94,
                    used_pct=6.0,
                    remaining_amount=None,
                    resets_at_epoch=NOW + 3600,
                    reset_label="18:00",
                ),
                agy_mod.AntigravityQuotaBucket(
                    bucket_id="gemini-4-pro",
                    label="Gemini 4 Pro",
                    remaining_fraction=0.78,
                    used_pct=22.0,
                    remaining_amount=None,
                    resets_at_epoch=NOW + 3600,
                    reset_label="18:00",
                ),
            )
            snap_q = replace(
                snap,
                antigravity=replace(
                    snap.antigravity,  # type: ignore[arg-type]
                    quota_buckets=q_buckets,
                    probe_mode="statusline_hook",
                ),
            )
            belkins_theme.set_agy_subtab("quotas")
            belkins_theme.set_active_tab("antigravity")
            bq = belkins_theme.build(snap_q, NOW, acts)
            saw_flash = False
            for blk in bq:
                if (blk.is_visible is None or blk.is_visible()) and blk.paint:
                    rp = _RecordingPen()
                    blk.paint(rp, belkins_theme.W, blk.height)
                    for t in rp.texts:
                        assert not t["clipped"], ("agy-quotas", blk.key, t)
                        if t["drawn"] == "Gemini 4 Flash":
                            saw_flash = True
            assert saw_flash, "Gemini 4 Flash bucket label must render in full without ellipsis"
            belkins_theme.set_agy_subtab("models")

            belkins_theme.set_dex_subtab("badges")
            belkins_theme.set_active_tab("dex")
            for blk in blocks:
                if (blk.is_visible is None or blk.is_visible()) and blk.paint:
                    rp = _RecordingPen()
                    blk.paint(rp, belkins_theme.W, blk.height)
                    for t in rp.texts:
                        assert not t["clipped"], ("dex-badges", blk.key, t)
            belkins_theme.set_dex_subtab("evolution")

            # 1c. Settings Header Pill Clamp & Auto-Clear on Tab Switch (P0.1)
            belkins_theme.set_active_tab("config")
            long_note = (
                "Copied `claude --resume 1234567890` — paste in terminal to clear credits latch ✓"
            )
            for sub in ("display", "engine"):
                belkins_theme.set_cfg_subtab(sub)
                belkins_theme._LAST_CFG_NOTE = long_note
                vis = [b for b in blocks if b.is_visible is None or b.is_visible()]
                hdr = next(b for b in vis if b.key == f"belkins-cfg-head-{sub}")
                rp = _RecordingPen()
                assert hdr.paint is not None
                hdr.paint(rp, belkins_theme.W, hdr.height)
                assert len(rp.pills) == 1, (sub, rp.pills)
                pill = rp.pills[0]
                title = rp.texts[0]
                assert pill["w"] <= 136.5, (sub, pill)
                assert pill["x0"] >= belkins_theme.X0, (sub, pill)
                assert pill["x1"] <= belkins_theme.W - 12.0, (sub, pill)
                assert pill["x0"] >= title["x1"] + 6.0, (sub, title, pill)

            # Switching tabs auto-clears stale _LAST_CFG_NOTE
            belkins_theme.set_active_tab("party")
            assert belkins_theme._LAST_CFG_NOTE == "", belkins_theme._LAST_CFG_NOTE

            # 1d. AGY Fixed Height Across ALL Probe Modes (P0.2)
            for pmode in ("local_catalog", "live_api", "statusline_hook"):
                s_pm = replace(
                    snap,
                    antigravity=replace(snap.antigravity, probe_mode=pmode),  # type: ignore[arg-type]
                )
                belkins_theme.set_active_tab("antigravity")
                belkins_theme._LAST_AGY_NOTE = ""
                b_empty = belkins_theme.build(s_pm, NOW, acts)
                h_empty = sum(b.height for b in b_empty if b.is_visible is None or b.is_visible())
                belkins_theme._LAST_AGY_NOTE = "Copied hook setup command ✓"
                b_note = belkins_theme.build(s_pm, NOW, acts)
                h_note = sum(b.height for b in b_note if b.is_visible is None or b.is_visible())
                assert h_empty == h_note, (pmode, h_empty, h_note)
            belkins_theme._LAST_AGY_NOTE = ""

            # 1e. Keyboard / VoiceOver segmented bar cycling + dead-space header keep_open + footer tooltip (P2.13)
            belkins_theme.set_active_tab("config")
            belkins_theme.set_cfg_subtab("display")
            vis_disp = [b for b in blocks if b.is_visible is None or b.is_visible()]
            hub_bar = next(b for b in vis_disp if b.key == "belkins-cfg-hub-view-bar")
            assert callable(hub_bar.action)
            saved_settings.clear()
            hub_bar.action()  # Return / VoiceOver without click_x cycles active segment -> next view
            assert any(k == "belkins_hub_view" and v != "luxury" for k, v in saved_settings), saved_settings

            # Provider card header dead-space click preserves keep_open=True
            belkins_theme.set_active_tab("claude")
            vis_cl = [b for b in blocks if b.is_visible is None or b.is_visible()]
            cl_hdr = next(b for b in vis_cl if b.key == "belkins-claude-head")
            assert cl_hdr.keep_open is True
            if callable(cl_hdr.on_click_x):
                cl_hdr.on_click_x(belkins_theme.X0 + 4.0)  # dead space on title
                assert cl_hdr.keep_open is True

            # Footer dock tooltip says "Command Center" (no legacy "Usage Dashboard")
            belkins_theme.set_active_tab("party")
            vis_hub = [b for b in blocks if b.is_visible is None or b.is_visible()]
            footer = next(b for b in vis_hub if b.key == "belkins-footer-dock")
            assert "Command Center" in (footer.tooltip or ""), footer.tooltip
            assert "Usage Dashboard" not in (footer.tooltip or ""), footer.tooltip
        finally:
            belkins_theme.set_active_tab(orig_tab)
            belkins_theme.set_cfg_subtab(orig_sub)
            belkins_theme.set_agy_subtab(orig_agy_sub)
            belkins_theme.set_dex_subtab(orig_dex_sub)
            belkins_theme._LAST_CFG_NOTE = orig_note
            belkins_theme._LAST_AGY_NOTE = orig_agy_note
            belkins_theme._LIVE_SETTINGS.clear()
            belkins_game._shop_save_path = orig_path


# ---------------------------------------------------------------------------
# Gate 2: Height Budget Gate (Settings <= 620pt, Hub/luxury <= 760pt)
# ---------------------------------------------------------------------------


def test_gate2_height_budgets_settings_and_hub_luxury() -> None:
    assert card_base.available(), "AppKit required for height gate"
    with tempfile.TemporaryDirectory() as td:
        orig_path = belkins_game._shop_save_path
        orig_tab = belkins_theme.get_active_tab()
        orig_sub = belkins_theme.get_cfg_subtab()
        try:
            belkins_game._shop_save_path = lambda: Path(td) / "belkins_shop.json"
            belkins_theme._LIVE_SETTINGS.clear()
            snap = _rich_snapshot(hub_view="luxury", with_update=True, with_agy=True)
            acts = themes.ThemeActions()
            blocks = belkins_theme.build(snap, NOW, acts)

            # Settings display & engine sub-tabs <= 620pt (target <= 580pt) & no duplicate Update CTA
            belkins_theme.set_active_tab("config")
            for sub in ("display", "engine"):
                belkins_theme.set_cfg_subtab(sub)
                vis = [b for b in blocks if b.is_visible is None or b.is_visible()]
                total_h = sum(b.height for b in vis)
                assert total_h <= 580.0, f"Settings/{sub} height {total_h:.1f}pt > 580pt"
                assert total_h <= 620.0, f"Settings/{sub} height {total_h:.1f}pt > 620pt"
                # Ensure no duplicate update-banner block inside Settings
                assert not any("update-banner" in b.key for b in vis), [b.key for b in vis]

            # Hub / luxury with Update Ready + Reset Radar + AGY strip + Telemetry simultaneously <= 760pt
            belkins_theme.set_active_tab("party")
            vis_hub = [b for b in blocks if b.is_visible is None or b.is_visible()]
            hub_h = sum(b.height for b in vis_hub)
            keys = {b.key for b in vis_hub}
            assert any("update-banner" in k for k in keys), keys
            assert any("radar" in k for k in keys), keys
            assert any("agy-strip" in k for k in keys), keys
            assert hub_h <= 760.0, f"Hub/luxury height {hub_h:.1f}pt > 760pt"

            # Mac (SPEC-CAPACITY 13.5) <= 760pt; its seven states are gated in tests/test_control_tab.py
            belkins_theme.set_active_tab("mac")
            mac_h = sum(b.height for b in blocks if b.is_visible is None or b.is_visible())
            assert mac_h <= 760.0, f"Mac height {mac_h:.1f}pt > 760pt"
        finally:
            belkins_theme.set_active_tab(orig_tab)
            belkins_theme.set_cfg_subtab(orig_sub)
            belkins_theme._LIVE_SETTINGS.clear()
            belkins_game._shop_save_path = orig_path


# ---------------------------------------------------------------------------
# Gate 3: WCAG 2.1 AA Contrast Gate (>= 4.5:1) & Zero Faint Greys
# ---------------------------------------------------------------------------


def test_gate3_wcag_aa_contrast_dark_light_and_org_shifted() -> None:
    assert card_base.available(), "AppKit required for WCAG AA gate"
    pairs = [
        ("tab active text on fill", "belkins_tab_active_text", "belkins_tab_active_fill"),
        ("tab active text on glass", "belkins_tab_active_text", "belkins_tab_active_glass"),
        ("cmm_aqua on card", "belkins_cmm_aqua", "belkins_card"),
        ("gold_text on card", "belkins_gold_text", "belkins_card"),
        ("gold_text on gold_pill", "belkins_gold_text", "belkins_gold_pill"),
        ("cmm_coral on card", "belkins_cmm_coral", "belkins_card"),
        ("cmm_sub on card", "belkins_cmm_sub", "belkins_card"),
        ("flame_text on flame_pill", "belkins_flame_text", "belkins_flame_pill"),
        ("flame_text on card", "belkins_flame_text", "belkins_card"),
        ("good_text on good_pill", "good_text", "belkins_good_pill"),
        ("warn_text on warn_pill", "warn_text", "belkins_warn_pill"),
        ("crit_text on crit_pill", "crit_text", "belkins_crit_pill"),
        ("agy_text on agy_pill", "belkins_agy_text", "belkins_agy_pill"),
        ("purple_text on purple_pill", "belkins_purple_text", "belkins_purple_pill"),
        ("cmm_sub on plan_pill", "belkins_cmm_sub", "belkins_plan_pill"),
        ("cmm_aqua on plan_pill", "belkins_cmm_aqua", "belkins_plan_pill"),
        ("plan_text on plan_pill", "belkins_plan_text", "belkins_plan_pill"),
    ]
    for label, fg_role, bg_role in pairs:
        for dark in (False, True):
            canvas = (15, 18, 27) if dark else (245, 246, 250)
            card_rgb = _resolve_srgb("belkins_card", dark=dark, base_bg=canvas)
            bg = card_rgb if bg_role == "belkins_card" else _resolve_srgb(bg_role, dark=dark, base_bg=card_rgb)
            fg = _resolve_srgb(fg_role, dark=dark, base_bg=bg)
            cr = _contrast_ratio(fg, bg)
            assert cr >= 4.5, f"WCAG AA fail ({'Dark' if dark else 'Light'}): {label} = {cr:.2f}:1 (fg={fg} bg={bg})"

    # Verify ORG SHIFTED uses crit_text on belkins_crit_pill + ZERO tertiary/quaternary anywhere
    with tempfile.TemporaryDirectory() as td:
        orig_path = belkins_game._shop_save_path
        orig_tab = belkins_theme.get_active_tab()
        try:
            belkins_game._shop_save_path = lambda: Path(td) / "belkins_shop.json"
            shifted_sess = fleet.SessionRow(
                pid=909,
                cwd="/Users/dev/org-shift-proj",
                name="org-shift-proj",
                status="idle",
                started_at=NOW - 60.0,
                session_id="sess-shift",
                owner_slot=2,
                org_shifted=True,
            )
            snap = _rich_snapshot(sessions=(shifted_sess,))
            blocks = belkins_theme.build(snap, NOW, themes.ThemeActions())
            belkins_theme.set_active_tab("claude")
            vis_cl = [b for b in blocks if b.is_visible is None or b.is_visible()]
            sess_blks = [b for b in vis_cl if b.key.startswith("belkins-claude-session-dir-")]
            assert len(sess_blks) == 1, [b.key for b in vis_cl]
            rp = _RecordingPen()
            assert sess_blks[0].paint is not None
            sess_blks[0].paint(rp, belkins_theme.W, sess_blks[0].height)
            org_pills = [p for p in rp.pills if "ORG SHIFTED" in p["text"]]
            assert org_pills, rp.pills
            assert org_pills[0]["role"] == "crit_text", org_pills[0]
            assert org_pills[0]["bg"] == "belkins_crit_pill", org_pills[0]

            # Zero tertiary/quaternary across every tab
            for tab in ("party", "claude", "codex", "antigravity", "dex", "shop", "config"):
                belkins_theme.set_active_tab(tab)
                for blk in blocks:
                    if (blk.is_visible is None or blk.is_visible()) and blk.paint:
                        p = _RecordingPen()
                        blk.paint(p, belkins_theme.W, blk.height)
                        faint = p.roles_used & {"tertiary", "quaternary"}
                        assert not faint, (tab, blk.key, faint)
        finally:
            belkins_theme.set_active_tab(orig_tab)
            belkins_game._shop_save_path = orig_path


# ---------------------------------------------------------------------------
# Gate 4: Action Parity, Secondary Themes, Date-Aware Sunsets & Guard/Strategy Clarity
# ---------------------------------------------------------------------------


def test_gate4_action_parity_secondary_themes_sunsets_and_strategy() -> None:
    assert card_base.available(), "AppKit required for Gate 4"
    with tempfile.TemporaryDirectory() as td:
        orig_path = belkins_game._shop_save_path
        orig_tab = belkins_theme.get_active_tab()
        orig_copy = belkins_theme._copy_cmd_to_pasteboard
        try:
            belkins_game._shop_save_path = lambda: Path(td) / "belkins_shop.json"
            relogged_claude: list[Any] = []
            relogged_codex: list[int] = []
            codex_new_calls: list[bool] = []
            pasted_cmds: list[str] = []
            belkins_theme._copy_cmd_to_pasteboard = lambda cmd: pasted_cmds.append(cmd)

            def _codex_login_for(row: AccountRow) -> Any:
                return lambda s=row.slot: relogged_codex.append(s)

            acts = themes.ThemeActions(
                claude_relogin=lambda slot=None: relogged_claude.append(slot),
                codex_login_for=_codex_login_for,
                codex_new_login=lambda: codex_new_calls.append(True),
            )
            live_sess = fleet.SessionRow(
                pid=412,
                cwd="/Users/dev/usagebar",
                name="usagebar",
                status="busy",
                started_at=NOW - 45.0,
                session_id="sess-live",
                owner_slot=1,
            )
            snap = _rich_snapshot(strategy="weekly-first", sessions=(live_sess,))
            blocks = belkins_theme.build(snap, NOW, acts)

            # 4a. Dedicated Claude tab: 2 expired slots -> 2 individual clickable rows invoking claude_relogin(slot)
            belkins_theme.set_active_tab("claude")
            vis_cl = [b for b in blocks if b.is_visible is None or b.is_visible()]
            cl_attn = [
                b
                for b in vis_cl
                if b.key.startswith("belkins-claude-attn-") and not b.key.endswith("-rule")
            ]
            assert len(cl_attn) == 2, [b.key for b in cl_attn]
            for blk in cl_attn:
                assert "cswap add" not in (blk.tooltip or ""), blk.tooltip
                assert "bswap" in (blk.tooltip or ""), blk.tooltip
                assert callable(blk.action)
                blk.action()
            assert relogged_claude == [3, 4], relogged_claude

            # Hub keeps compact grouping (1 grouped attention row for Claude)
            belkins_theme.set_active_tab("party")
            vis_hub = [b for b in blocks if b.is_visible is None or b.is_visible()]
            hub_cl_attn = [b for b in vis_hub if "claude-attn" in b.key and not b.key.endswith("-rule")]
            assert len(hub_cl_attn) == 1, [b.key for b in hub_cl_attn]

            # 4b. Dedicated Codex tab: 2 expired slots -> 2 individual clickable rows invoking codex_login_for(row)
            belkins_theme.set_active_tab("codex")
            vis_cdx = [b for b in blocks if b.is_visible is None or b.is_visible()]
            cdx_attn = [
                b
                for b in vis_cdx
                if b.key.startswith("belkins-codex-attn-") and not b.key.endswith("-rule")
            ]
            assert len(cdx_attn) == 2, [b.key for b in cdx_attn]
            for blk in cdx_attn:
                assert callable(blk.action)
                blk.action()
            assert relogged_codex == [-3, -4], relogged_codex

            # Codex attention fallback NEVER copies Claude's "bswap add"
            acts_no_per_row = themes.ThemeActions(
                codex_login_for=lambda _row: None,
                codex_new_login=lambda: codex_new_calls.append(True),
            )
            blocks_fb = belkins_theme.build(snap, NOW, acts_no_per_row)
            belkins_theme.set_active_tab("codex")
            vis_cdx_fb = [b for b in blocks_fb if b.is_visible is None or b.is_visible()]
            cdx_attn_fb = [
                b
                for b in vis_cdx_fb
                if b.key.startswith("belkins-codex-attn-") and not b.key.endswith("-rule")
            ]
            assert cdx_attn_fb and callable(cdx_attn_fb[0].action)
            cdx_attn_fb[0].action()
            assert codex_new_calls == [True], codex_new_calls
            assert not any("bswap add" in c for c in pasted_cmds), pasted_cmds

            # 4c. Claude Thinking Guard tooltip, Strategy tag on Claude header, and P<tier> badge on Hub (P1.10)
            belkins_theme.set_active_tab("claude")
            cl_head = next(b for b in vis_cl if b.key == "belkins-claude-head")
            rp_head = _RecordingPen()
            assert cl_head.paint is not None
            cl_head.paint(rp_head, belkins_theme.W, cl_head.height)
            head_rendered = [t["drawn"] for t in rp_head.texts] + [p["text"] for p in rp_head.pills]
            assert any("Weekly" in s for s in head_rendered), head_rendered
            sess_head = next(b for b in vis_cl if b.key == "belkins-claude-sessions-head")
            for phrase in ("90s", "91.5%", "88%"):
                assert phrase in (sess_head.tooltip or ""), (phrase, sess_head.tooltip)
            belkins_theme.set_active_tab("config")
            belkins_theme.set_cfg_subtab("engine")
            vis_eng = [b for b in blocks if b.is_visible is None or b.is_visible()]
            eng_bar = next(b for b in vis_eng if b.key == "belkins-cfg-engine-bar")
            for phrase in ("90s", "91.5%", "88%"):
                assert phrase in (eng_bar.tooltip or ""), (phrase, eng_bar.tooltip)

            belkins_theme.set_active_tab("party")
            hub_hero = next(b for b in vis_hub if b.key == "belkins-hub-claude-active")
            rp_hero = _RecordingPen()
            assert hub_hero.paint is not None
            hub_hero.paint(rp_hero, belkins_theme.W, hub_hero.height)
            assert any(p["text"] == "P2" for p in rp_hero.pills), rp_hero.pills

            # 4d. Date-aware Antigravity sunset pills: 2026-11-30 -> Sunsetting today; 2026-12-01 -> Retired Nov 30 (P1.9)
            ts_nov30 = dt.datetime(2026, 11, 30, 12, 0, tzinfo=dt.timezone.utc).timestamp()
            ts_dec01 = dt.datetime(2026, 12, 1, 12, 0, tzinfo=dt.timezone.utc).timestamp()
            snap_nov30 = _rich_snapshot(now=ts_nov30)
            snap_dec01 = _rich_snapshot(now=ts_dec01)

            belkins_theme.set_active_tab("antigravity")
            b_n30 = belkins_theme.build(snap_nov30, ts_nov30, acts)
            pills_n30: list[tuple[str, str]] = []
            for blk in b_n30:
                if (blk.is_visible is None or blk.is_visible()) and blk.paint:
                    rp = _RecordingPen()
                    blk.paint(rp, belkins_theme.W, blk.height)
                    pills_n30.extend((p["text"], p["role"]) for p in rp.pills)
            assert any("Sunsetting today" in txt and role == "warn_text" for txt, role in pills_n30), pills_n30

            b_d01 = belkins_theme.build(snap_dec01, ts_dec01, acts)
            pills_d01: list[tuple[str, str]] = []
            for blk in b_d01:
                if (blk.is_visible is None or blk.is_visible()) and blk.paint:
                    rp = _RecordingPen()
                    blk.paint(rp, belkins_theme.W, blk.height)
                    pills_d01.extend((p["text"], p["role"]) for p in rp.pills)
            assert any("Retired Nov 30" in txt and role == "crit_text" for txt, role in pills_d01), pills_d01

            # 4e. Secondary themes: tail_rows update_ready + cards/apple/dense P<tier> & LAPSED + cards bswap regex
            assert hasattr(themes.ThemeActions(), "claude_relogin")
            for th_name in ("cards", "apple", "dense"):
                s_th = _rich_snapshot(theme=th_name, with_update=True)
                # Ensure an un-noted Claude standby row carries plan_expired=True so every theme renders LAPSED
                s_th = replace(
                    s_th,
                    accounts=(
                        s_th.accounts[0],
                        replace(s_th.accounts[1], plan_expired=True),
                        *s_th.accounts[2:],
                    ),
                )
                trows = themes.tail_rows(s_th)
                upd_rows = [r for r in trows if isinstance(r, dict) and r.get("id") == "update_ready"]
                assert len(upd_rows) == 1, (th_name, trows)
                assert "v1.5.0" in upd_rows[0]["title"] and APP_BRAND in upd_rows[0]["title"], upd_rows[0]["title"]

                blks_th = themes.build_blocks(th_name, s_th, NOW, acts)
                all_rendered: list[str] = []
                for blk in blks_th:
                    if blk.paint is not None:
                        rp = _RecordingPen()
                        blk.paint(rp, blk.width if hasattr(blk, "width") else 340.0, blk.height)
                        all_rendered.extend(t["drawn"] for t in rp.texts)
                        all_rendered.extend(p["text"] for p in rp.pills)
                    all_rendered.append(blk.tooltip or "")
                joined = " ".join(all_rendered)
                assert "P2" in joined, (th_name, "missing P2 priority indicator")
                assert "LAPSED" in joined, (th_name, "missing LAPSED indicator")

            # belkins omits tail_rows update_ready (handled natively inside Hub banner & Settings Tools)
            trows_bk = themes.tail_rows(_rich_snapshot(theme="belkins", with_update=True))
            assert not any(isinstance(r, dict) and r.get("id") == "update_ready" for r in trows_bk), trows_bk

            # cards._short_action parses both `bswap add` and `cswap add`
            segs_bswap = cards_theme._short_action("re-login needed; run: bswap add", "re-login needed")
            segs_cswap = cards_theme._short_action("re-login needed; run: cswap add", "re-login needed")
            assert any("bswap add" in str(seg[0]) for seg in segs_bswap), segs_bswap
            assert any("cswap add" in str(seg[0]) for seg in segs_cswap), segs_cswap
        finally:
            belkins_theme.set_active_tab(orig_tab)
            belkins_theme._copy_cmd_to_pasteboard = orig_copy
            belkins_theme._LIVE_SETTINGS.clear()
            belkins_game._shop_save_path = orig_path


# ---------------------------------------------------------------------------
# Gate 5: Settings Discoverability, Deferred Rebuild, Anti-Clobber, Wake & Ops Safety
# ---------------------------------------------------------------------------


def test_gate5_settings_discoverability_live_wake_anticlobber_and_ops_safety() -> None:
    # 5a. Settings discoverability: all 6 newly exposed toggles + manual Check Updates feedback
    with tempfile.TemporaryDirectory() as td:
        orig_path = belkins_game._shop_save_path
        orig_tab = belkins_theme.get_active_tab()
        orig_sub = belkins_theme.get_cfg_subtab()
        orig_note = belkins_theme._LAST_CFG_NOTE
        try:
            belkins_game._shop_save_path = lambda: Path(td) / "belkins_shop.json"
            belkins_theme._LIVE_SETTINGS.clear()
            saved: list[tuple[str, Any]] = []
            checked_upd: list[bool] = []
            acts = themes.ThemeActions(
                set_setting=lambda k, v: saved.append((k, v)),
                check_updates=lambda: checked_upd.append(True),
            )
            snap = _rich_snapshot(with_update=False)
            blocks = belkins_theme.build(snap, NOW, acts)

            # Display sub-tab: Header Stats exposes ✦G4 (title_show_antigravity) & 🔓 (title_show_next_unlock)
            belkins_theme.set_active_tab("config")
            belkins_theme.set_cfg_subtab("display")
            vis_d = [b for b in blocks if b.is_visible is None or b.is_visible()]
            chip_rows = [b for b in vis_d if b.key.startswith("belkins-cfg-chip-row-")]
            assert len(chip_rows) >= 2, [b.key for b in chip_rows]
            drawn_chips: list[str] = []
            seg_w = (belkins_theme.W - 2 * belkins_theme.X0) / 4.0
            for cr in chip_rows:
                rp_chips = _RecordingPen()
                assert cr.paint is not None
                cr.paint(rp_chips, belkins_theme.W, cr.height)
                drawn_chips.extend(t["drawn"] for t in rp_chips.texts)
                if callable(cr.on_click_x):
                    for idx in range(4):
                        cr.on_click_x(belkins_theme.X0 + (idx + 0.5) * seg_w)
            assert any("G4" in c for c in drawn_chips), drawn_chips
            assert any("🔓" in c for c in drawn_chips), drawn_chips
            saved_keys_d = {k for k, _ in saved}
            assert "title_show_antigravity" in saved_keys_d, saved_keys_d
            assert "title_show_next_unlock" in saved_keys_d, saved_keys_d

            # Engine sub-tab: AutoChk, CdxAuto, Expiry, Keys in belkins-cfg-engine-bar-3
            saved.clear()
            belkins_theme.set_cfg_subtab("engine")
            vis_e = [b for b in blocks if b.is_visible is None or b.is_visible()]
            bar3 = next(b for b in vis_e if b.key == "belkins-cfg-engine-bar-3")
            assert callable(bar3.on_click_x)
            for idx in range(4):
                bar3.on_click_x(belkins_theme.X0 + (idx + 0.5) * seg_w)
            saved_keys_e = {k for k, _ in saved}
            for req_key in (
                "update_check_enabled",
                "codex_autoswitch_enabled",
                "expiring_quota_alert_enabled",
                "global_hotkeys_enabled",
            ):
                assert req_key in saved_keys_e, (req_key, saved_keys_e)

            # Manual Check Updates shows "Up to date ✓" feedback when already current
            ver_row = next(b for b in vis_e if b.key == "belkins-cfg-version-row")
            assert callable(ver_row.action)
            ver_row.action()
            assert checked_upd == [True], checked_upd
            assert "Up to date" in belkins_theme._LAST_CFG_NOTE or "Checking" in belkins_theme._LAST_CFG_NOTE, belkins_theme._LAST_CFG_NOTE
        finally:
            belkins_theme.set_active_tab(orig_tab)
            belkins_theme.set_cfg_subtab(orig_sub)
            belkins_theme._LAST_CFG_NOTE = orig_note
            belkins_theme._LIVE_SETTINGS.clear()
            belkins_game._shop_save_path = orig_path

    # 5b. No synchronous rebuild_menu() / menu.clear() during live NSMenu tracking (P0 #5)
    app = app_mod.CCUsageWidgetApp()
    try:
        rebuilds: list[Any] = []
        app.rebuild_menu = lambda snap: rebuilds.append(snap)  # type: ignore[method-assign]
        app._is_menu_tracking = lambda: True  # type: ignore[method-assign]
        submitted: list[tuple[str, Any]] = []
        app._worker.submit = lambda name, payload=None: submitted.append((name, payload))  # type: ignore[method-assign]

        for k, v in (
            ("menu_theme", "cards"),
            ("belkins_slim_hero", True),
            ("belkins_native_tail", True),
        ):
            app._set_setting_from_theme(k, v)
        assert rebuilds == [], f"Must not synchronously rebuild menu while NSMenu is tracking: {rebuilds}"
        assert app._dirty is True
        assert any(cmd == app_mod._CMD_SET_SETTING and payload[0] == "belkins_slim_hero" for cmd, payload in submitted)

        # Triggering external wake enqueues _CMD_EXTERNAL_WAKE cleanly
        app.trigger_external_wake(["settings", "accounts"])
        assert any(
            cmd == app_mod._CMD_EXTERNAL_WAKE and set(payload) == {"settings", "accounts"}
            for cmd, payload in submitted
        ), submitted
    finally:
        app._running = False
        app._worker.stop(timeout=2.0)

    # 5c. Anti-clobber _merge_settings() + Unfrozen _read_autoswitch_strategy() + _handle_external_wake()
    with tempfile.TemporaryDirectory() as td:
        sfile = Path(td) / "settings.json"
        store = SettingsStore(sfile)
        store.load()
        store.update({**SETTINGS_DEFAULTS, "belkins_fable_guard": True, "menu_theme": "belkins"}, persist=True)

        class _StrategyAccounts:
            def __init__(self) -> None:
                self.strategy = "best"
                self.refresh_calls: list[bool] = []
                self.autoswitch_on = False
                self.notify_calls: list[str] = []
                self.eval_calls = 0
                self._rows = [
                    AccountRow(slot=2, alias="vlad", email="v@e.com", is_active=False, five_hour_pct=96.0),
                    AccountRow(slot=7, alias="ana", email="a@e.com", is_active=True, five_hour_pct=20.0),
                ]

            def refresh(self, *, force: bool = False) -> bool:
                self.refresh_calls.append(force)
                return True

            def rows(self) -> list[AccountRow]:
                return list(self._rows)

            def active(self) -> AccountRow:
                return self._rows[1]  # Slot 7 active

            def autoswitch_enabled(self) -> bool:
                return self.autoswitch_on

            def cached_autoswitch_strategy(self) -> str:
                return self.strategy

            def evaluate_autoswitch(self) -> str | None:
                self.eval_calls += 1
                return None

            def notify_local_limit_hit(self, *, kind: str = "rate_limit") -> None:
                self.notify_calls.append(kind)

        fake_acc = _StrategyAccounts()
        published: list[app_mod.UiSnapshot] = []
        worker = app_mod.BackgroundWorker(
            publish=published.append,
            snapshot=app_mod.UiSnapshot(settings=dict(store.load())),
            accounts=fake_acc,  # type: ignore[arg-type]
            sources=(),
            settings_store=store,
            persist_settings=lambda values: store.update(values, persist=True),
        )

        # Simulate external CLI (`bswap fable-guard off`) editing settings.json on disk
        external_store = SettingsStore(sfile)
        external_store.load()
        external_store.update({**SETTINGS_DEFAULTS, "belkins_fable_guard": False, "menu_theme": "belkins"}, persist=True)
        # Bump mtime_ns slightly in case filesystem granularity is coarse
        st = sfile.stat()
        os.utime(sfile, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000))

        # UI clicks an unrelated setting -> must reload disk first & NOT clobber belkins_fable_guard=False!
        worker._set_setting("belkins_slim_hero", True)
        assert published[-1].settings["belkins_slim_hero"] is True
        assert published[-1].settings["belkins_fable_guard"] is False, "UI click clobbered external CLI setting!"

        # Unfrozen strategy reflects live disk change even when autoswitch is OFF!
        assert worker._read_autoswitch_strategy() == "best"
        fake_acc.strategy = "priority-consume-first"
        assert worker._read_autoswitch_strategy() == "priority-consume-first"

        # External wake dispatches settings + accounts + game cleanly
        fake_acc.refresh_calls.clear()
        worker._handle_external_wake(["settings", "accounts", "game"])
        assert fake_acc.refresh_calls == [False], fake_acc.refresh_calls
        worker._handle_external_wake(["refresh"])
        assert fake_acc.refresh_calls == [False, True], fake_acc.refresh_calls

        # 5d. Cross-slot rate-limit filter: Slot 2 (inactive) hit_rate_limit must NOT trigger failover when Slot 7 active!
        fake_acc.autoswitch_on = True
        slot_a_sess = fleet.SessionRow(
            pid=701,
            cwd="/Users/dev/proj-a",
            name="proj-a",
            status="busy",
            started_at=NOW - 30.0,
            session_id="sess-slot-a",
            owner_slot=2,
            hit_rate_limit=True,
        )
        worker._collect_fleet = lambda _r, _a: fleet.FleetSnapshot(sessions=(slot_a_sess,))  # type: ignore[method-assign]
        worker._run_accounts_job(force=False)
        assert fake_acc.notify_calls == [], f"Cross-slot rate limit must be ignored: {fake_acc.notify_calls}"

    # 5e. Fresh-over-stale ranking in _switch_targets() (#105)
    active_row = AccountRow(slot=1, alias="act", email="a@e.com", is_active=True, five_hour_pct=80.0)
    fresh_row = AccountRow(
        slot=2,
        alias="fresh",
        email="f@e.com",
        is_active=False,
        five_hour_pct=35.0,
        seven_day_pct=20.0,
        usage_age_seconds=120.0,
    )
    stale_row = AccountRow(
        slot=3,
        alias="very-stale",
        email="s@e.com",
        is_active=False,
        five_hour_pct=5.0,
        seven_day_pct=5.0,
        usage_age_seconds=24 * 3600.0,
    )
    ranked = app_mod._switch_targets((active_row, stale_row, fresh_row))
    assert [r.slot for r in ranked] == [2, 3], [r.slot for r in ranked]

    # 5f. Launchd-safe PATH, widget.log capture, secure 0o700 single-branch relogin launcher, brand tooltip
    ext_path = app_mod._extended_launchd_path("/usr/bin:/bin")
    for seg in ("/.local/bin", "/opt/homebrew/bin", "/usr/local/bin", "/.cargo/bin"):
        assert seg in ext_path, (seg, ext_path)

    with tempfile.TemporaryDirectory() as td:
        fake_home = Path(td) / "widget_home"
        orig_wh = app_mod._contracts_mod.WIDGET_HOME
        orig_no_reveal = os.environ.get("CC_USAGE_WIDGET_NO_REVEAL")
        orig_popen = app_mod.subprocess.Popen
        orig_which = app_mod.shutil.which
        popen_calls: list[dict[str, Any]] = []
        try:
            app_mod._contracts_mod.WIDGET_HOME = fake_home

            # Secure 0o700 single-branch relogin launcher under WIDGET_HOME
            script_txt = app_mod._build_claude_relogin_script(slot=3, has_signin=True)
            script_path = app_mod._write_claude_relogin_command(script_txt)
            assert script_path.parent == fake_home
            mode = stat.S_IMODE(script_path.stat().st_mode)
            assert mode == 0o700, oct(mode)
            body = script_path.read_text(encoding="utf-8")
            assert "if [ -x " in body, body
            assert "|| bswap" not in body and "|| cswap" not in body and '|| "$HOME' not in body, (
                "Must not chain 3x consecutive cancel-retry fallbacks"
            )
            assert body.count(" login") == 2, f"Expected single login invocation (+ label), got: {body}"
            assert "notify_widget_wake" in body and "accounts" in body, body
            assert 'rm -f -- "$0"' in body, body

            # Launchd-safe update_app: logs stdout/stderr to WIDGET_HOME/logs/widget.log + extended PATH
            os.environ["CC_USAGE_WIDGET_NO_REVEAL"] = ""
            app_mod.shutil.which = lambda name: "/opt/homebrew/bin/bswap" if name == "bswap" else None  # type: ignore[assignment]

            def _fake_popen(argv: Any, **kwargs: Any) -> Any:
                popen_calls.append({"argv": list(argv), "kwargs": kwargs})
                return object()

            app_mod.subprocess.Popen = _fake_popen  # type: ignore[assignment]
            ok = app_mod._launch_update_app()
            assert ok is True
            assert len(popen_calls) == 1
            kw = popen_calls[0]["kwargs"]
            assert kw["stdout"] is not app_mod.subprocess.DEVNULL
            assert kw["stderr"] is kw["stdout"] or kw["stderr"] == app_mod.subprocess.STDOUT
            assert "/opt/homebrew/bin" in kw["env"]["PATH"]
            assert (fake_home / "logs" / "widget.log").exists()
        finally:
            app_mod._contracts_mod.WIDGET_HOME = orig_wh
            app_mod.subprocess.Popen = orig_popen  # type: ignore[assignment]
            app_mod.shutil.which = orig_which  # type: ignore[assignment]
            if orig_no_reveal is None:
                os.environ.pop("CC_USAGE_WIDGET_NO_REVEAL", None)
            else:
                os.environ["CC_USAGE_WIDGET_NO_REVEAL"] = orig_no_reveal

    # _add_login_item tooltip uses `bswap add` (not `cswap add`)
    app2 = app_mod.CCUsageWidgetApp()
    try:
        item = app2._add_login_item(app_mod.UiSnapshot(unmanaged_login="alice@example.com"))
        ns_item = getattr(item, "_menuitem", None)
        tip = str(ns_item.toolTip() or "") if ns_item is not None else ""
        assert "bswap add" in tip and "cswap add" not in tip, tip
    finally:
        app2._running = False
        app2._worker.stop(timeout=2.0)


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------

TESTS = [
    test_gate1_zero_clip_geometry_pill_clamp_agy_height_iso_and_keyboard,
    test_gate2_height_budgets_settings_and_hub_luxury,
    test_gate3_wcag_aa_contrast_dark_light_and_org_shifted,
    test_gate4_action_parity_secondary_themes_sunsets_and_strategy,
    test_gate5_settings_discoverability_live_wake_anticlobber_and_ops_safety,
]


def main() -> int:
    passed = 0
    failed = 0
    for fn in TESTS:
        try:
            fn()
            print(f"PASS {fn.__name__}")
            passed += 1
        except Exception:
            print(f"FAIL {fn.__name__}")
            traceback.print_exc()
            failed += 1
    print(f"\n{passed}/{len(TESTS)} passed ({failed} failed)")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
