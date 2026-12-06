"""Comprehensive UI, BackgroundWorker, Launcher, and Notification tests for
Belkins Usage Panel update experience (`panel_update_ui`).

Covers:
  1. ``themes/__init__.py``: ``ThemeActions.check_updates`` default + app wiring.
  2. ``themes/belkins.py``:
     - Hub 36pt ``_update_ready_banner_block`` across all 4 Hub views
       (``luxury``, ``detailed``, ``bento``, ``cleanmymac``) in BOTH Obsidian Dark
       and Pearl Alabaster Light with ``update_info=None``,
       ``update_available=False``, ``update_available=True`` (``v1.5.0``), and
       engine-only update; zero faint-grey (``tertiary``/``quaternary``) roles.
     - Click routing on banner: right ``Update ▸`` pill -> ``actions.update_app()``
       and ``_LAST_CFG_NOTE``; left text -> ``actions.open_url(release_url)``
       (or fallback to ``update_app()`` when URL empty).
     - Settings tab Version & Update Row (``Belkins Usage Panel v1.4.0`` +
       ``Check`` vs ``Belkins Usage Panel · v1.5.0 Ready`` + ``Update ▸``) and
       ``TOOLS`` update button (``Update App`` vs highlighted ``Update v1.5.0``
       with ``belkins_tab_active_fill``).
     - Safe ``_rebrand_bswap`` preserving emails and ``.claude-swap-backup``
       paths while rebranding standalone ``cswap`` and ``claude-swap``.
  3. ``app.py``:
     - ``UiSnapshot.update_info`` default ``None``.
     - ``BackgroundWorker`` ``UpdateMonitor`` pacing (6h ok / 30m failure backoff),
       ``update_check_enabled=False`` zero-I/O, ``BELKINS_MOCK_UPDATE_VERSION``
       override, ``_CMD_REFRESH`` TTL respect, and ``_CMD_CHECK_UPDATE`` force.
     - ``ThemeActions.update_app`` ``CC_USAGE_WIDGET_NO_REVEAL`` guard + clean
       fallback chain (``~/.local/bin/bswap`` -> ``shutil.which("bswap")`` ->
       ``[sys.executable, "-m", "cc_usage_widget.bswap_cli", "update"]``).
     - ``ThemeActions.claude_relogin`` prefers non-disruptive ``bswap login`` /
       ``bswap login <slot>`` when ``claude_swap.signin`` is available (1.3+),
       preserving ``claude login && bswap add`` fallback on <1.3.
  4. ``notify.py``:
     - ``SCOPE_UPDATE`` + ``_update_available_conditions`` fire-once, dedupe
       across ticks & restarts, hold across unset/offline ticks, release when
       up-to-date, engine-only runtime key, and silence when ``is_mock=True``.

Run directly::

    CC_USAGE_WIDGET_NO_REVEAL=1 ~/.local/share/uv/tools/claude-swap/bin/python tests/test_panel_update_ui.py
"""

from __future__ import annotations

import datetime as dt
import json
import os
import stat
import sys
import tempfile
import time
import traceback
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")

from cc_usage_widget import app as app_mod  # noqa: E402
from cc_usage_widget import belkins_game  # noqa: E402
from cc_usage_widget import card_base  # noqa: E402
from cc_usage_widget import notify as notify_mod  # noqa: E402
from cc_usage_widget import updater as updater_mod  # noqa: E402
from cc_usage_widget.contracts import (  # noqa: E402
    APP_BRAND,
    SETTINGS_DEFAULTS,
    UPDATE_CHECK_FAILURE_TTL_SECONDS,
    UPDATE_CHECK_TTL_SECONDS,
    VENDOR_CLAUDE,
    VENDOR_CODEX,
    WIDGET_VERSION,
    AccountRow,
    normalize_settings,
)
from cc_usage_widget.themes import ThemeActions  # noqa: E402
from cc_usage_widget.themes import belkins as belkins_theme  # noqa: E402

NOW = dt.datetime(2026, 11, 30, 14, 0, tzinfo=dt.timezone.utc).timestamp()


# ---------------------------------------------------------------------------
# Helpers & Recording Pen
# ---------------------------------------------------------------------------


class _RecPen:
    """Recording Pen capturing all texts, roles, pills, rrects, and symbols."""

    hl = False

    def __init__(self) -> None:
        self._m = belkins_theme._Measure()
        self.texts: list[str] = []
        self.text_calls: list[tuple[str, str]] = []
        self.pills: list[tuple[str, str, str]] = []
        self.symbols: list[tuple[str, str]] = []
        self.rrects: list[tuple[str, str]] = []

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
            self.text_calls.append((s, str(role)))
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
            self.text_calls.append((text_s, str(k.get("role", "secondary"))))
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
            self.text_calls.append((text_s, str(role)))
            self.pills.append((text_s, str(role), str(bg)))
        return self._m.pill(text_s, x, y, size, role=role, bg=bg, weight=weight)

    def symbol(
        self,
        name: str,
        x: float,
        y: float,
        size: float = 11.0,
        role: Any = "secondary",
        weight: Any = "regular",
        **k: Any,
    ) -> float:
        if name:
            self.symbols.append((name, str(role)))
        return self._m.symbol(name, x, y, size, role, weight, **k)

    def rrect(
        self,
        x: float,
        y: float,
        w: float,
        h: float,
        r: float,
        fill: Any = None,
        *,
        stroke: Any = None,
        stroke_width: float = 1.0,
    ) -> None:
        del x, y, w, h, r, stroke_width
        self.rrects.append((str(fill or ""), str(stroke or "")))

    def _noop(self, *a: Any, **k: Any) -> None:
        return None

    panel = bar = circle = line = _noop


def _paint_blocks(blocks: list[Any]) -> _RecPen:
    rec = _RecPen()
    for blk in blocks:
        if blk.paint is not None:
            blk.paint(rec, belkins_theme.W, blk.height)
    return rec


def _assert_no_faint_greys(rec: _RecPen, context: str) -> None:
    bad = [
        (txt, role)
        for txt, role in rec.text_calls
        if role in ("tertiary", "quaternary") and txt.strip(" ·")
    ]
    assert not bad, f"faint grey role used in {context}: {bad}"


def _sample_snapshot(
    *,
    hub_view: str = "luxury",
    update_info: Any = None,
    extra_settings: dict[str, Any] | None = None,
) -> app_mod.UiSnapshot:
    claude_rows = (
        AccountRow(
            slot=1,
            alias="main",
            email="main@example.test",
            is_active=True,
            five_hour_pct=25.0,
            seven_day_pct=40.0,
            scoped_windows=(("Fable", 32.0),),
            vendor=VENDOR_CLAUDE,
            plan_type="claude_max_20x",
        ),
        AccountRow(
            slot=2,
            alias="backup",
            email="backup@example.test",
            is_active=False,
            five_hour_pct=5.0,
            seven_day_pct=12.0,
            scoped_windows=(("Fable", 8.0),),
            vendor=VENDOR_CLAUDE,
            plan_type="claude_max_20x",
        ),
    )
    codex_rows = (
        AccountRow(
            slot=-1,
            alias="codex_main",
            email="",
            is_active=True,
            five_hour_pct=15.0,
            seven_day_pct=28.0,
            vendor=VENDOR_CODEX,
            switchable=False,
            plan_type="pro",
        ),
    )
    settings = normalize_settings(
        {
            **SETTINGS_DEFAULTS,
            "menu_theme": "belkins",
            "belkins_hub_view": hub_view,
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
        update_info=update_info,
    )


def _render_appkit_dark_and_light(blocks: list[Any]) -> None:
    """Exercise real AppKit NSImage drawing in Obsidian Dark & Pearl Alabaster Light."""
    if not card_base.available():
        return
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
            for blk in blocks:
                if blk.paint is None:
                    continue
                img = NSImage.alloc().initWithSize_((card_base.W, max(1.0, blk.height)))
                img.lockFocus()
                try:
                    blk.paint(card_base.Pen(), card_base.W, blk.height)
                finally:
                    img.unlockFocus()
    finally:
        if prev_app is not None:
            NSAppearance.setCurrentAppearance_(prev_app)


# ---------------------------------------------------------------------------
# 1. ThemeActions.check_updates + App Wiring
# ---------------------------------------------------------------------------


def test_theme_actions_check_updates_default_and_app_wiring() -> None:
    acts = ThemeActions()
    assert callable(acts.check_updates) and acts.check_updates() is None
    assert callable(acts.update_app) and acts.update_app() is None
    assert callable(acts.open_url) and acts.open_url("https://example.com") is False

    app = app_mod.CCUsageWidgetApp()
    try:
        submitted: list[tuple[str, Any]] = []
        app._worker.submit = lambda cmd, payload=None: submitted.append((cmd, payload))  # type: ignore[method-assign]
        ta = app._theme_actions(app.snapshot())
        ta.check_updates()
        assert submitted == [(app_mod._CMD_CHECK_UPDATE, None)], submitted
    finally:
        app._running = False
        app._worker.stop(timeout=1.0)


# ---------------------------------------------------------------------------
# 2. Hub Update Banner across all 4 Views + Dark/Light + Engine-Only
# ---------------------------------------------------------------------------


def test_hub_update_banner_all_4_views_dark_light_and_engine_only() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        orig_path = belkins_game._shop_save_path
        orig_tab = belkins_theme.get_active_tab()
        try:
            belkins_game._shop_save_path = lambda: Path(tmp) / "belkins_shop.json"
            belkins_theme._LIVE_SETTINGS.clear()
            belkins_theme.set_active_tab("party")

            up_to_date = updater_mod.UpdateInfo(
                brand=APP_BRAND,
                current_version=WIDGET_VERSION,
                latest_version=WIDGET_VERSION,
                update_available=False,
                panel_update_available=False,
                source="github",
            )
            panel_ready = updater_mod.UpdateInfo(
                brand=APP_BRAND,
                current_version=WIDGET_VERSION,
                latest_version="1.5.0",
                update_available=True,
                panel_update_available=True,
                release_url="https://github.com/Belkins/belkins-usage-bar/releases/tag/v1.5.0",
                source="github",
            )
            engine_ready = updater_mod.UpdateInfo(
                brand=APP_BRAND,
                current_version=WIDGET_VERSION,
                latest_version=WIDGET_VERSION,
                update_available=True,
                panel_update_available=False,
                engine_current_version="1.3.0",
                engine_latest_version="1.4.0",
                engine_update_available=True,
                release_url="https://github.com/Belkins/belkins-usage-bar/releases/latest",
                source="engine",
            )

            for view in belkins_theme._HUB_VIEWS:
                # None vs update_available=False: banner absent & Hub identical
                snap_none = _sample_snapshot(hub_view=view, update_info=None)
                snap_false = _sample_snapshot(hub_view=view, update_info=up_to_date)
                blocks_none = belkins_theme.build(snap_none, NOW, ThemeActions())
                blocks_false = belkins_theme.build(snap_false, NOW, ThemeActions())

                belkins_theme.set_active_tab("party")
                vis_none = [b for b in blocks_none if b.is_visible is None or b.is_visible()]
                vis_false = [b for b in blocks_false if b.is_visible is None or b.is_visible()]
                assert not any(b.key.endswith("-update-banner") for b in blocks_none), view
                assert not any(b.key.endswith("-update-banner") for b in blocks_false), view
                assert [(b.key, b.height) for b in vis_none] == [(b.key, b.height) for b in vis_false], view
                _assert_no_faint_greys(_paint_blocks(vis_none), f"hub:{view}:none")
                _render_appkit_dark_and_light(vis_none)

                # Panel v1.5.0 update ready: 36pt banner at TOP of Hub tab blocks
                snap_ready = _sample_snapshot(hub_view=view, update_info=panel_ready)
                blocks_ready = belkins_theme.build(snap_ready, NOW, ThemeActions())
                keys = [b.key for b in blocks_ready]
                assert len(keys) == len(set(keys)), f"duplicate keys in {view}: {keys}"
                belkins_theme.set_active_tab("party")
                vis_ready = [b for b in blocks_ready if b.is_visible is None or b.is_visible()]
                party_vis = [b for b in vis_ready if b.tab == "party"]
                assert party_vis, view
                banner = party_vis[0]
                assert banner.key == "belkins-hub-update-banner", (view, banner.key)
                assert banner.height == 36.0, (view, banner.height)

                rec_banner = _paint_blocks([banner])
                assert any("Update Ready · Belkins Usage Panel v1.5.0" in t for t in rec_banner.texts), rec_banner.texts
                assert ("Update ▸", "belkins_flame_text", "belkins_flame_pill") in rec_banner.pills, rec_banner.pills
                assert ("arrow.down.circle.fill", "belkins_flame_rule") in rec_banner.symbols, rec_banner.symbols
                _assert_no_faint_greys(_paint_blocks(vis_ready), f"hub:{view}:ready")
                _render_appkit_dark_and_light(vis_ready)

                # Engine-only update ready: branded without raw claude-swap/cswap
                snap_eng = _sample_snapshot(hub_view=view, update_info=engine_ready)
                blocks_eng = belkins_theme.build(snap_eng, NOW, ThemeActions())
                belkins_theme.set_active_tab("party")
                vis_eng = [b for b in blocks_eng if b.is_visible is None or b.is_visible()]
                party_eng = [b for b in vis_eng if b.tab == "party"]
                eng_banner = party_eng[0]
                assert eng_banner.key == "belkins-hub-update-banner"
                assert eng_banner.height == 36.0
                rec_eng = _paint_blocks([eng_banner])
                assert any("Update Ready · Belkins Usage Panel" in t for t in rec_eng.texts), rec_eng.texts
                assert not any("claude-swap" in t.lower() or "cswap" in t.lower() for t in rec_eng.texts), rec_eng.texts
                assert ("Update ▸", "belkins_flame_text", "belkins_flame_pill") in rec_eng.pills
                _assert_no_faint_greys(_paint_blocks(vis_eng), f"hub:{view}:engine")
                _render_appkit_dark_and_light(vis_eng)
        finally:
            belkins_theme.set_active_tab(orig_tab)
            belkins_theme._LIVE_SETTINGS.clear()
            belkins_game._shop_save_path = orig_path


# ---------------------------------------------------------------------------
# 3. Hub Update Banner Click Routing
# ---------------------------------------------------------------------------


def test_hub_update_banner_click_routing() -> None:
    orig_note = belkins_theme._LAST_CFG_NOTE
    try:
        belkins_theme._LAST_CFG_NOTE = ""
        updated: list[bool] = []
        opened: list[str] = []
        acts = ThemeActions(
            update_app=lambda: updated.append(True),
            open_url=lambda u: (opened.append(u), True)[1],
        )
        info = updater_mod.UpdateInfo(
            brand=APP_BRAND,
            current_version=WIDGET_VERSION,
            latest_version="1.5.0",
            update_available=True,
            panel_update_available=True,
            release_url="https://github.com/Belkins/belkins-usage-bar/releases/tag/v1.5.0",
            source="github",
        )
        snap = _sample_snapshot(update_info=info)
        banner = belkins_theme._update_ready_banner_block(snap, acts, key_prefix="belkins-hub")
        assert banner is not None and callable(banner.on_click_x)

        # Clicking right "Update ▸" pill triggers update_app + note
        banner.on_click_x(belkins_theme.X1 - 10.0)
        assert len(updated) == 1 and not opened, (updated, opened)
        assert belkins_theme._LAST_CFG_NOTE == "Updating Belkins Usage Panel…", belkins_theme._LAST_CFG_NOTE

        # Clicking left text area opens release notes URL
        banner.on_click_x(belkins_theme.X0 + 30.0)
        assert len(updated) == 1 and opened == [info.release_url], (updated, opened)

        # When release_url is empty, clicking left text falls back to update_app
        info_no_url = replace(info, release_url="")
        banner2 = belkins_theme._update_ready_banner_block(
            _sample_snapshot(update_info=info_no_url), acts, key_prefix="belkins-hub"
        )
        assert banner2 is not None and callable(banner2.on_click_x)
        banner2.on_click_x(belkins_theme.X0 + 30.0)
        assert len(updated) == 2 and len(opened) == 1, (updated, opened)
    finally:
        belkins_theme._LAST_CFG_NOTE = orig_note


# ---------------------------------------------------------------------------
# 4. Settings Version Row & TOOLS Button (Dark & Light)
# ---------------------------------------------------------------------------


def test_settings_version_row_and_tools_update_button_dark_light() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        orig_path = belkins_game._shop_save_path
        orig_tab = belkins_theme.get_active_tab()
        orig_note = belkins_theme._LAST_CFG_NOTE
        try:
            belkins_game._shop_save_path = lambda: Path(tmp) / "belkins_shop.json"
            belkins_theme._LIVE_SETTINGS.clear()
            belkins_theme._LAST_CFG_NOTE = ""
            belkins_theme.set_active_tab("config")

            updated: list[bool] = []
            checked: list[bool] = []
            opened: list[str] = []
            acts = ThemeActions(
                update_app=lambda: updated.append(True),
                check_updates=lambda: checked.append(True),
                open_url=lambda u: (opened.append(u), True)[1],
            )

            # A. Up-to-date / update_info=None
            for uinfo in (
                None,
                updater_mod.UpdateInfo(
                    current_version=WIDGET_VERSION,
                    latest_version=WIDGET_VERSION,
                    update_available=False,
                    source="github",
                ),
            ):
                blocks = belkins_theme.build(_sample_snapshot(update_info=uinfo), NOW, acts)
                belkins_theme.set_active_tab("config")
                vis = [b for b in blocks if b.is_visible is None or b.is_visible()]
                ver_blk = next(b for b in vis if b.key == "belkins-cfg-version-row")
                tools_blk = next(b for b in vis if b.key == "belkins-cfg-actions-bar")
                assert tools_blk.keep_open is False

                rec_ver = _paint_blocks([ver_blk])
                assert any(f"{APP_BRAND} v{WIDGET_VERSION}" in t for t in rec_ver.texts), rec_ver.texts
                assert any(p[0] == "Check" for p in rec_ver.pills), rec_ver.pills

                rec_tools = _paint_blocks([tools_blk])
                assert "Update App" in rec_tools.texts, rec_tools.texts
                assert not any(fill == "belkins_tab_active_fill" for fill, _ in rec_tools.rrects), rec_tools.rrects
                assert "Update Belkins Usage Panel & runtime (bswap update)" in tools_blk.tooltip

                _assert_no_faint_greys(_paint_blocks(vis), "settings:up-to-date")
                _render_appkit_dark_and_light(vis)

            # Clicking Check pill in up-to-date Settings triggers check_updates()
            blocks_cur = belkins_theme.build(_sample_snapshot(update_info=None), NOW, acts)
            ver_cur = next(b for b in blocks_cur if b.key == "belkins-cfg-version-row")
            assert callable(ver_cur.on_click_x)
            ver_cur.on_click_x(belkins_theme.X1 - 12.0)
            assert len(checked) == 1 and not updated, (checked, updated)

            # B. Panel update ready (v1.5.0)
            ready_info = updater_mod.UpdateInfo(
                brand=APP_BRAND,
                current_version=WIDGET_VERSION,
                latest_version="1.5.0",
                update_available=True,
                panel_update_available=True,
                release_url="https://github.com/Belkins/belkins-usage-bar/releases/tag/v1.5.0",
                source="github",
            )
            blocks_ready = belkins_theme.build(_sample_snapshot(update_info=ready_info), NOW, acts)
            belkins_theme.set_active_tab("config")
            vis_ready = [b for b in blocks_ready if b.is_visible is None or b.is_visible()]
            ver_r = next(b for b in vis_ready if b.key == "belkins-cfg-version-row")
            tools_r = next(b for b in vis_ready if b.key == "belkins-cfg-actions-bar")

            rec_ver_r = _paint_blocks([ver_r])
            assert any("Belkins Usage Panel · v1.5.0 Ready" in t for t in rec_ver_r.texts), rec_ver_r.texts
            assert ("Update ▸", "belkins_flame_text", "belkins_flame_pill") in rec_ver_r.pills, rec_ver_r.pills

            rec_tools_r = _paint_blocks([tools_r])
            assert "Update v1.5.0" in rec_tools_r.texts, rec_tools_r.texts
            assert any(fill == "belkins_tab_active_fill" for fill, _ in rec_tools_r.rrects), rec_tools_r.rrects
            _assert_no_faint_greys(_paint_blocks(vis_ready), "settings:v1.5.0-ready")
            _render_appkit_dark_and_light(vis_ready)

            # Clicking Update pill on Version row and first TOOLS segment trigger update_app
            assert callable(ver_r.on_click_x)
            ver_r.on_click_x(belkins_theme.X1 - 12.0)
            assert len(updated) == 1
            ver_r.on_click_x(belkins_theme.X0 + 25.0)
            assert opened == [ready_info.release_url]
            assert callable(tools_r.on_click_x)
            tools_r.on_click_x(belkins_theme.X0 + 10.0)
            assert len(updated) == 2

            # C. Engine-only update ready
            eng_info = updater_mod.UpdateInfo(
                brand=APP_BRAND,
                current_version=WIDGET_VERSION,
                latest_version=WIDGET_VERSION,
                update_available=True,
                panel_update_available=False,
                engine_current_version="1.3.0",
                engine_latest_version="1.4.0",
                engine_update_available=True,
                source="engine",
            )
            blocks_eng = belkins_theme.build(_sample_snapshot(update_info=eng_info), NOW, acts)
            belkins_theme.set_active_tab("config")
            vis_eng = [b for b in blocks_eng if b.is_visible is None or b.is_visible()]
            tools_e = next(b for b in vis_eng if b.key == "belkins-cfg-actions-bar")
            rec_tools_e = _paint_blocks([tools_e])
            assert "Update Ready" in rec_tools_e.texts, rec_tools_e.texts
            assert any(fill == "belkins_tab_active_fill" for fill, _ in rec_tools_e.rrects)
            _assert_no_faint_greys(_paint_blocks(vis_eng), "settings:engine-ready")
            _render_appkit_dark_and_light(vis_eng)
        finally:
            belkins_theme.set_active_tab(orig_tab)
            belkins_theme._LAST_CFG_NOTE = orig_note
            belkins_theme._LIVE_SETTINGS.clear()
            belkins_game._shop_save_path = orig_path


# ---------------------------------------------------------------------------
# 5. Safe _rebrand_bswap
# ---------------------------------------------------------------------------


def test_rebrand_bswap_preserves_emails_and_paths() -> None:
    rb = belkins_theme._rebrand_bswap
    assert rb("run: cswap add") == "run: bswap add"
    assert rb("run: cswap login 2") == "run: bswap login 2"
    assert rb("Use `cswap` or : cswap") == "Use `bswap` or : bswap"
    assert rb("claude-swap v1.3.0") == f"{APP_BRAND} v1.3.0"
    assert rb("A newer version of Claude-Swap is ready") == f"A newer version of {APP_BRAND} is ready"
    # Emails untouched
    assert rb("foo-cswap@bar.com") == "foo-cswap@bar.com"
    assert rb("cswap@example.com") == "cswap@example.com"
    assert rb("alice.cswap@corp.io") == "alice.cswap@corp.io"
    assert rb("ops@claude-swap.dev") == "ops@claude-swap.dev"
    # Dotfiles, paths, and URLs untouched
    assert rb("~/.claude-swap-backup/settings.json") == "~/.claude-swap-backup/settings.json"
    assert rb("/Users/dev/.claude-swap-backup") == "/Users/dev/.claude-swap-backup"
    assert rb("/usr/local/bin/cswap") == "/usr/local/bin/cswap"
    assert rb("https://github.com/org/claude-swap") == "https://github.com/org/claude-swap"
    # Mixed string rebrands only standalone tokens
    mixed = "Run `cswap login 3` for foo-cswap@bar.com (backup ~/.claude-swap-backup, via claude-swap)"
    assert rb(mixed) == (
        f"Run `bswap login 3` for foo-cswap@bar.com "
        f"(backup ~/.claude-swap-backup, via {APP_BRAND})"
    )


# ---------------------------------------------------------------------------
# 6. BackgroundWorker UpdateMonitor Wiring, Pacing, Disabled & Mock Env
# ---------------------------------------------------------------------------


CHECKOUT = Path(__file__).resolve().parents[1]
"""The checkout's root: ``WIDGET_HOME`` under a test, so the default home of room.json and the
Antigravity snapshot."""


def _checkout_files() -> set[str]:
    """The checkout root's entries, git-ignored ones included (room.json is ignored)."""
    return {entry.name for entry in CHECKOUT.iterdir()}


def _off_the_machine(worker: Any, home: str) -> Any:
    """A wired worker that reads and writes nothing of this Mac's but its update check: the
    room it exports goes to *home*, and no Capacity or Antigravity monitor is built (a real pass
    wrote room.json and antigravity_snapshot.json into the checkout; Y3 of the wave 7 fix round)."""
    worker._room_path = os.path.join(home, "room.json")
    worker._build_capacity_monitor = lambda: None
    worker._build_antigravity_monitor = lambda: None
    return worker


def test_worker_update_monitor_pacing_disabled_zero_io_and_mock_env() -> None:
    assert app_mod.UiSnapshot().update_info is None
    root_before = _checkout_files()
    data_home = tempfile.mkdtemp(prefix="update-ui-")

    # A. Disabled setting -> ZERO I/O across wire, loop, refresh, and check_update
    class _SpyUpdater:
        def __init__(self, result: updater_mod.UpdateInfo) -> None:
            self.result = result
            self.snapshot_calls = 0
            self.refresh_calls: list[bool] = []

        def snapshot(self) -> updater_mod.UpdateInfo | None:
            self.snapshot_calls += 1
            return self.result

        def refresh(self, *, force: bool = False) -> updater_mod.UpdateInfo:
            self.refresh_calls.append(bool(force))
            return self.result

    info_v15 = updater_mod.UpdateInfo(
        brand=APP_BRAND,
        current_version=WIDGET_VERSION,
        latest_version="1.5.0",
        update_available=True,
        panel_update_available=True,
        source="github",
    )
    info_offline = updater_mod.UpdateInfo(
        brand=APP_BRAND,
        current_version=WIDGET_VERSION,
        latest_version=None,
        update_available=False,
        source="offline",
    )

    orig_mock_env = os.environ.pop("BELKINS_MOCK_UPDATE_VERSION", None)
    try:
        spy_off = _SpyUpdater(info_v15)
        published_off: list[app_mod.UiSnapshot] = []
        snap_off = app_mod.UiSnapshot(
            settings=normalize_settings({**SETTINGS_DEFAULTS, "update_check_enabled": False})
        )
        w_off = _off_the_machine(app_mod.BackgroundWorker(
            publish=published_off.append,
            snapshot=snap_off,
            sources=(),
            updater=spy_off,
        ), data_home)
        assert w_off._update_check_due_at(time.monotonic()) == float("inf")
        w_off._wire_sources()
        w_off._run_update_check_job(force=False)
        w_off._handle_command((app_mod._CMD_REFRESH, None))
        w_off._handle_command((app_mod._CMD_CHECK_UPDATE, None))
        assert spy_off.snapshot_calls == 0, spy_off.snapshot_calls
        assert spy_off.refresh_calls == [], spy_off.refresh_calls
        assert w_off._snapshot.update_info is None

        # B. Enabled setting -> 6h pacing on ok, 30m backoff on offline, _CMD_REFRESH vs _CMD_CHECK_UPDATE
        spy_ok = _SpyUpdater(info_v15)
        published_ok: list[app_mod.UiSnapshot] = []
        w_ok = app_mod.BackgroundWorker(
            publish=published_ok.append,
            snapshot=app_mod.UiSnapshot(
                settings=normalize_settings({**SETTINGS_DEFAULTS, "update_check_enabled": True})
            ),
            sources=(),
            updater=spy_ok,
        )
        before = time.monotonic()
        w_ok._run_update_check_job(force=False)
        after = time.monotonic()
        assert spy_ok.refresh_calls == [False], spy_ok.refresh_calls
        assert w_ok._snapshot.update_info == info_v15
        delta_ok = w_ok._next_update_check - before
        assert UPDATE_CHECK_TTL_SECONDS - 5.0 <= delta_ok <= UPDATE_CHECK_TTL_SECONDS + (after - before) + 5.0, delta_ok

        # Offline result -> 30m backoff
        spy_ok.result = info_offline
        before_fail = time.monotonic()
        w_ok._handle_command((app_mod._CMD_CHECK_UPDATE, None))
        assert spy_ok.refresh_calls == [False, True], spy_ok.refresh_calls
        assert w_ok._snapshot.update_info == info_offline
        delta_fail = w_ok._next_update_check - before_fail
        assert (
            UPDATE_CHECK_FAILURE_TTL_SECONDS - 5.0
            <= delta_fail
            <= UPDATE_CHECK_FAILURE_TTL_SECONDS + 5.0
        ), delta_fail

        # Real UpdateMonitor TTL pacing on _CMD_REFRESH vs _CMD_CHECK_UPDATE
        with tempfile.TemporaryDirectory() as tmp:
            fetch_count = [0]

            class _FakeTransport:
                def get(self, url: str, headers: Any, timeout: float = 2.5) -> updater_mod.HttpResponse:
                    del headers, timeout
                    if "api.github.com" in url:
                        fetch_count[0] += 1
                        body = json.dumps(
                            {
                                "tag_name": "v1.5.0",
                                "name": "Belkins Usage Panel v1.5.0",
                                "html_url": "https://github.com/Belkins/belkins-usage-bar/releases/tag/v1.5.0",
                            }
                        ).encode("utf-8")
                        return updater_mod.HttpResponse(status=200, headers={}, body=body)
                    return updater_mod.HttpResponse(status=404, headers={}, body=b"{}")

            now_box = [1_760_000_000.0]
            real_mon = updater_mod.UpdateMonitor(
                settings=lambda: {"update_check_enabled": True},
                cache_path=Path(tmp) / "update_check.json",
                cswap_cache_path=Path(tmp) / "missing_cswap.json",
                transport=_FakeTransport(),
                clock=lambda: now_box[0],
                env={"BELKINS_UPDATE_CHECK": "1"},
                engine_version_fn=lambda: None,
            )
            w_real = app_mod.BackgroundWorker(
                publish=lambda _s: None,
                snapshot=app_mod.UiSnapshot(
                    settings=normalize_settings({**SETTINGS_DEFAULTS, "update_check_enabled": True})
                ),
                sources=(),
                updater=real_mon,
            )
            w_real._run_update_check_job(force=False)
            assert fetch_count[0] == 1
            assert w_real._snapshot.update_info.latest_version == "1.5.0"
            # _CMD_REFRESH within 6h TTL must NOT re-fetch over network
            now_box[0] += 120.0
            w_real._handle_command((app_mod._CMD_REFRESH, None))
            assert fetch_count[0] == 1, fetch_count
            # _CMD_CHECK_UPDATE forces a fresh fetch immediately
            w_real._handle_command((app_mod._CMD_CHECK_UPDATE, None))
            assert fetch_count[0] == 2, fetch_count
            # Toggling update_check_enabled=False clears snapshot.update_info
            w_real._handle_command((app_mod._CMD_SET_SETTING, ("update_check_enabled", False)))
            assert w_real._snapshot.update_info is None

        # C. BELKINS_MOCK_UPDATE_VERSION overrides even when update_check_enabled=False (zero network)
        os.environ["BELKINS_MOCK_UPDATE_VERSION"] = "1.5.0"
        pub_mock: list[app_mod.UiSnapshot] = []
        w_mock = _off_the_machine(app_mod.BackgroundWorker(
            publish=pub_mock.append,
            snapshot=app_mod.UiSnapshot(
                settings=normalize_settings({**SETTINGS_DEFAULTS, "update_check_enabled": False})
            ),
            sources=(),
        ), data_home)
        w_mock._wire_sources()
        assert w_mock._snapshot.update_info is not None
        assert w_mock._snapshot.update_info.is_mock is True
        assert w_mock._snapshot.update_info.update_available is True
        assert w_mock._snapshot.update_info.latest_version == "1.5.0"
        assert w_mock._snapshot.update_info.source == "mock"
    finally:
        if orig_mock_env is None:
            os.environ.pop("BELKINS_MOCK_UPDATE_VERSION", None)
        else:
            os.environ["BELKINS_MOCK_UPDATE_VERSION"] = orig_mock_env
    # The test leaves the tree as it found it.
    assert _checkout_files() == root_before, f"left in the checkout: {sorted(_checkout_files() ^ root_before)}"


# ---------------------------------------------------------------------------
# 7. ThemeActions.update_app Guard & Fallback Chain
# ---------------------------------------------------------------------------


def test_update_app_no_reveal_guard_and_fallback_chain() -> None:
    app = app_mod.CCUsageWidgetApp()
    orig_no_reveal = os.environ.get(app_mod._NO_REVEAL_ENV)
    orig_popen = app_mod.subprocess.Popen
    orig_home = app_mod.Path.home
    orig_widget_home = app_mod._contracts_mod.WIDGET_HOME
    orig_which = app_mod.shutil.which
    try:
        spawned: list[list[str]] = []

        def fake_popen(cmd: list[str], **kwargs: Any) -> Any:
            del kwargs
            spawned.append(list(cmd))
            return SimpleNamespace(pid=99999)

        app_mod.subprocess.Popen = fake_popen  # type: ignore[assignment]

        # 1. Under CC_USAGE_WIDGET_NO_REVEAL=1: never spawns anything
        os.environ[app_mod._NO_REVEAL_ENV] = "1"
        app._theme_actions(app.snapshot()).update_app()
        assert spawned == [], spawned

        # 2. Unset guard: prefers ~/.local/bin/bswap -> shutil.which -> python -m
        os.environ.pop(app_mod._NO_REVEAL_ENV, None)
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp)
            app_mod.Path.home = classmethod(lambda cls: fake_home)  # type: ignore[assignment]
            app_mod._contracts_mod.WIDGET_HOME = fake_home  # type: ignore[misc]
            local_bswap = fake_home / ".local" / "bin" / "bswap"
            local_bswap.parent.mkdir(parents=True, exist_ok=True)
            local_bswap.write_text("#!/bin/sh\n", encoding="utf-8")

            app_mod.shutil.which = lambda _name: "/opt/homebrew/bin/bswap"  # type: ignore[assignment]
            app._theme_actions(app.snapshot()).update_app()
            assert spawned[-1] == [str(local_bswap), "update"], spawned[-1]

            # Remove ~/.local/bin/bswap -> falls back to shutil.which("bswap")
            local_bswap.unlink()
            app._theme_actions(app.snapshot()).update_app()
            assert spawned[-1] == ["/opt/homebrew/bin/bswap", "update"], spawned[-1]

            # No bswap on PATH -> falls back to python -m cc_usage_widget.bswap_cli update
            app_mod.shutil.which = lambda _name: None  # type: ignore[assignment]
            app._theme_actions(app.snapshot()).update_app()
            assert spawned[-1] == [sys.executable, "-m", "cc_usage_widget.bswap_cli", "update"], spawned[-1]
    finally:
        app_mod.subprocess.Popen = orig_popen
        app_mod.Path.home = orig_home
        app_mod._contracts_mod.WIDGET_HOME = orig_widget_home  # type: ignore[misc]
        app_mod.shutil.which = orig_which
        if orig_no_reveal is None:
            os.environ.pop(app_mod._NO_REVEAL_ENV, None)
        else:
            os.environ[app_mod._NO_REVEAL_ENV] = orig_no_reveal
        app._running = False
        app._worker.stop(timeout=1.0)


# ---------------------------------------------------------------------------
# 8. claude_relogin: bswap login on 1.3+ & claude login + bswap add on <1.3
# ---------------------------------------------------------------------------


def test_claude_relogin_prefers_bswap_login_on_v13_and_falls_back_on_v12() -> None:
    # Pure script builder checks
    s13_slot = app_mod._build_claude_relogin_script(slot=3, has_signin=True)
    assert "bswap login 3" in s13_slot and "claude login" not in s13_slot, s13_slot

    s13_bare = app_mod._build_claude_relogin_script(slot=None, has_signin=True)
    assert "bswap login" in s13_bare and "claude login" not in s13_bare, s13_bare

    s12_fallback = app_mod._build_claude_relogin_script(slot=3, has_signin=False)
    assert "claude login" in s12_fallback and "bswap add" in s12_fallback, s12_fallback

    # Module detection respects sys.modules["claude_swap.signin"]
    sentinel = object()
    had_signin = "claude_swap.signin" in sys.modules
    orig_signin = sys.modules.get("claude_swap.signin", sentinel)
    try:
        sys.modules["claude_swap.signin"] = SimpleNamespace(SignIn=object)  # type: ignore[assignment]
        assert app_mod._has_claude_swap_signin() is True
        sys.modules["claude_swap.signin"] = None  # type: ignore[assignment]
        assert app_mod._has_claude_swap_signin() is False
    finally:
        if had_signin:
            sys.modules["claude_swap.signin"] = orig_signin  # type: ignore[assignment]
        else:
            sys.modules.pop("claude_swap.signin", None)

    # End-to-end ThemeActions.claude_relogin launcher
    app = app_mod.CCUsageWidgetApp()
    orig_no_reveal = os.environ.get(app_mod._NO_REVEAL_ENV)
    orig_home = app_mod.Path.home
    orig_widget_home = app_mod._contracts_mod.WIDGET_HOME
    orig_open = app_mod._open_in_browser
    try:
        opened_files: list[Path] = []
        app_mod._open_in_browser = lambda p: (opened_files.append(Path(p)), True)[1]  # type: ignore[assignment]
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp)
            app_mod.Path.home = classmethod(lambda cls: fake_home)  # type: ignore[assignment]
            app_mod._contracts_mod.WIDGET_HOME = fake_home  # type: ignore[misc]

            # Guarded under CC_USAGE_WIDGET_NO_REVEAL=1
            os.environ[app_mod._NO_REVEAL_ENV] = "1"
            app._theme_actions(app.snapshot()).claude_relogin(2)
            assert opened_files == []

            # Unset guard with claude_swap.signin present -> writes bswap login 2 .command (0o700 under WIDGET_HOME)
            os.environ.pop(app_mod._NO_REVEAL_ENV, None)
            sys.modules["claude_swap.signin"] = SimpleNamespace(SignIn=object)  # type: ignore[assignment]
            app._theme_actions(app.snapshot()).claude_relogin(2)
            assert len(opened_files) == 1
            cmd_path = opened_files[0]
            assert cmd_path.is_file()
            assert cmd_path.parent == fake_home
            assert stat.S_IMODE(cmd_path.stat().st_mode) == 0o700
            body = cmd_path.read_text(encoding="utf-8")
            assert "bswap login 2" in body and "claude login" not in body, body

            # With claude_swap.signin absent -> falls back to claude login && bswap add
            sys.modules["claude_swap.signin"] = None  # type: ignore[assignment]
            app._theme_actions(app.snapshot()).claude_relogin(2)
            body_old = opened_files[-1].read_text(encoding="utf-8")
            assert "claude login" in body_old and "bswap add" in body_old, body_old
    finally:
        if had_signin:
            sys.modules["claude_swap.signin"] = orig_signin  # type: ignore[assignment]
        else:
            sys.modules.pop("claude_swap.signin", None)
        app_mod.Path.home = orig_home
        app_mod._contracts_mod.WIDGET_HOME = orig_widget_home  # type: ignore[misc]
        app_mod._open_in_browser = orig_open
        if orig_no_reveal is None:
            os.environ.pop(app_mod._NO_REVEAL_ENV, None)
        else:
            os.environ[app_mod._NO_REVEAL_ENV] = orig_no_reveal
        app._running = False
        app._worker.stop(timeout=1.0)


# ---------------------------------------------------------------------------
# 9. notify.py Update Condition: Fire-Once, Dedupe, Restart, Release, Mock Silence
# ---------------------------------------------------------------------------


def test_notify_update_available_lifecycle_and_mock_silence() -> None:
    assert notify_mod.SCOPE_UPDATE == "update"

    # Defensive on snapshots lacking update_info attribute entirely
    bare_snap = SimpleNamespace(accounts=(), quota_rows=())
    assert notify_mod.detect(None, bare_snap) == []
    assert notify_mod.SCOPE_UPDATE not in notify_mod.observed_scopes(bare_snap)

    info_v15 = updater_mod.UpdateInfo(
        brand=APP_BRAND,
        current_version=WIDGET_VERSION,
        latest_version="1.5.0",
        update_available=True,
        panel_update_available=True,
        source="github",
        is_mock=False,
    )
    info_up_to_date = updater_mod.UpdateInfo(
        brand=APP_BRAND,
        current_version="1.5.0",
        latest_version="1.5.0",
        update_available=False,
        panel_update_available=False,
        source="github",
        is_mock=False,
    )
    info_mock = updater_mod.UpdateInfo(
        brand=APP_BRAND,
        current_version=WIDGET_VERSION,
        latest_version="1.5.0",
        update_available=True,
        panel_update_available=True,
        source="mock",
        is_mock=True,
    )
    info_engine = updater_mod.UpdateInfo(
        brand=APP_BRAND,
        current_version=WIDGET_VERSION,
        latest_version=WIDGET_VERSION,
        update_available=True,
        panel_update_available=False,
        engine_current_version="1.3.0",
        engine_latest_version="1.4.0",
        engine_update_available=True,
        source="engine",
        is_mock=False,
    )

    with tempfile.TemporaryDirectory() as tmp:
        ledger = Path(tmp) / "notify_state.json"
        sent_mac: list[notify_mod.Event] = []
        sent_tg: list[notify_mod.Event] = []

        class _CapSender:
            def __init__(self, sink: list[notify_mod.Event]) -> None:
                self.sink = sink

            def send(self, event: notify_mod.Event) -> bool:
                self.sink.append(event)
                return True

        clock_now = [1_760_000_000.0]

        def _make_notifier() -> notify_mod.Notifier:
            return notify_mod.Notifier(
                settings=lambda: {
                    **SETTINGS_DEFAULTS,
                    "notifications_enabled": True,
                    "telegram_notifications_enabled": True,
                },
                ledger_path=ledger,
                mac_sender=_CapSender(sent_mac),
                telegram_sender=_CapSender(sent_tg),
                clock=lambda: clock_now[0],
                dispatch=lambda fn: fn(),
            )

        notifier = _make_notifier()

        # 1. Mock preview must be completely silent (zero macOS / Telegram sends)
        snap_mock = _sample_snapshot(update_info=info_mock)
        assert notifier.notify(None, snap_mock) == []
        assert sent_mac == [] and sent_tg == []
        assert notify_mod.SCOPE_UPDATE not in notify_mod.observed_scopes(snap_mock)

        # 2. Real v1.5.0 fires ONCE with exact schema & brand
        snap_none = _sample_snapshot(update_info=None)
        snap_v15 = _sample_snapshot(update_info=info_v15)
        fired = notifier.notify(snap_none, snap_v15)
        assert len(fired) == 1
        ev = fired[0]
        assert ev.key == "update:1.5.0"
        assert ev.kind == "update"
        assert ev.severity == notify_mod.SEVERITY_INFO
        assert ev.scope == notify_mod.SCOPE_UPDATE
        assert ev.title == f"{APP_BRAND} v1.5.0 ready"
        assert ev.subtitle == "New version available"
        assert ev.message == f"Run bswap update or click Update in {APP_BRAND}"
        assert len(sent_mac) == 1 and len(sent_tg) == 1

        # 3. Dedupes across ticks
        clock_now[0] += 300.0
        assert notifier.notify(snap_v15, snap_v15) == []
        assert len(sent_mac) == 1

        # 4. Restart with unset/offline tick (update_info=None): holds ledger key & never re-fires!
        restarted = _make_notifier()
        clock_now[0] += 300.0
        assert notify_mod.SCOPE_UPDATE not in notify_mod.observed_scopes(snap_none)
        assert restarted.notify(None, snap_none) == []
        clock_now[0] += 300.0
        assert restarted.notify(snap_none, snap_v15) == []
        assert len(sent_mac) == 1

        # 5. Mock preview while real key held does NOT release the real key
        clock_now[0] += 300.0
        assert restarted.notify(snap_v15, snap_mock) == []
        clock_now[0] += 300.0
        assert restarted.notify(snap_mock, snap_v15) == []
        assert len(sent_mac) == 1

        # 6. Up-to-date tick observes SCOPE_UPDATE and releases key after THROTTLE_SECONDS
        snap_ok = _sample_snapshot(update_info=info_up_to_date)
        assert notify_mod.SCOPE_UPDATE in notify_mod.observed_scopes(snap_ok)
        clock_now[0] += notify_mod.THROTTLE_SECONDS + 10.0
        assert restarted.notify(snap_v15, snap_ok) == []
        assert not restarted._ledger.suppressed("update:1.5.0")

        # 7. After release, a newly seen version fires once
        snap_v16 = _sample_snapshot(update_info=replace(info_v15, latest_version="1.6.0"))
        fired_v16 = restarted.notify(snap_ok, snap_v16)
        assert [e.key for e in fired_v16] == ["update:1.6.0"]
        assert fired_v16[0].title == f"{APP_BRAND} v1.6.0 ready"

        # 8. Engine-only update emits update:runtime:<ver> without leaking cswap/claude-swap
        snap_eng = _sample_snapshot(update_info=info_engine)
        fired_eng = restarted.notify(snap_ok, snap_eng)
        assert [e.key for e in fired_eng] == ["update:runtime:1.4.0"]
        assert APP_BRAND in fired_eng[0].title
        assert "claude-swap" not in fired_eng[0].text.lower()
        assert "cswap" not in fired_eng[0].text.lower()


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------

TESTS = [
    test_theme_actions_check_updates_default_and_app_wiring,
    test_hub_update_banner_all_4_views_dark_light_and_engine_only,
    test_hub_update_banner_click_routing,
    test_settings_version_row_and_tools_update_button_dark_light,
    test_rebrand_bswap_preserves_emails_and_paths,
    test_worker_update_monitor_pacing_disabled_zero_io_and_mock_env,
    test_update_app_no_reveal_guard_and_fallback_chain,
    test_claude_relogin_prefers_bswap_login_on_v13_and_falls_back_on_v12,
    test_notify_update_available_lifecycle_and_mock_silence,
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
