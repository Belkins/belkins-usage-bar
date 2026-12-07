"""The ``belkins`` menu theme — Belkins AI Companion, Boss Raid Arena & 12-Item Spark Vault.

Custom flagship theme for Belkins Usage Panel (`bswap` / `belkins`), inspired by
PokeTokenBar. Replaces all ``cswap`` references with ``bswap`` and organizes the
dropdown into 8 in-place views behind a spacious 5-tab primary bar (`Hub`, `Claude`,
`Codex`, `Mac`, `AGY`; the Mac tab is the control room of SPEC-CAPACITY 13.5). `Evo`
and `Vault` open from the compact command header (`Lv.N` / `✦ coins` pills) and share
one `Evo | Trophies | Vault` switcher; `Settings` opens from the footer dock's `⚙`:

1. **Belkins Companion Hero Card**: Live 14x14 pixel-art evolving AI companion
   (8 stages: Sparkbit -> Outreachik -> Pipelinex -> Contexton -> Belkinosaur
   -> Chronoflare -> Belkins Prime -> Omega Belkion), dynamic pad/XP themes,
   Shiny palette, Plasma Blade, Mini-Drone sidekick, ATK power, and SparkCoins.
2. **Hub Tab (Default)**: Clean command center showing active Claude and Codex
   champions first, Antigravity & Gemini 4 strip, Reset Radar, and Telemetry.
3. **Claude & Codex Tabs**: Dedicated fleet cards with spacious Party Stamina
   rows for one-click account switching and per-account re-login via ``bswap``.
4. **AGY Tab**: Live Antigravity & Gemini 4 availability matrix and quota buckets.
5. **Evo Tab**: Interactive **Boss Raid Arena** (click to strike Raid Bosses for
   SparkCoins & XP!) + sub-tabs for the **8-Stage Pokedex** and **14 Trophies**.
6. **Vault Tab**: 12-item Belkins Spark Vault (`Relics & Lab` & `Skins & Bots`).
7. **Settings Tab**: Compact 2-sub-tab Control Center (`Display` & `Engine & Updates`).
"""

from __future__ import annotations

import datetime as dt
import inspect
import math
import re
import time
from dataclasses import dataclass, field, replace
from typing import Any, Callable

from ..belkins_game import (
    EVOLUTION_LINE,
    SHOP_CATALOG,
    CompanionState,
    EvolutionStage,
    RaidBossSpec,
    claim_daily_supply_drop,
    companion_from_snapshot,
    load_game_save,
    select_companion_stage,
    strike_raid_boss,
    toggle_or_buy_shop_item,
)
from ..card_base import W, Block, Pen, register_role
from ..contracts import APP_BRAND, WIDGET_VERSION, format_pct, format_tokens, format_usd
from . import ThemeActions

ALL_TABS: tuple[tuple[str, str], ...] = (
    ("party", "Hub"),
    ("claude", "Claude"),
    ("codex", "Codex"),
    ("mac", "Mac"),
    ("antigravity", "AGY"),
    ("dex", "Evo"),
    ("shop", "Vault"),
    ("config", "Settings"),
)
"""Every view id :func:`set_active_tab` accepts (8). Only :data:`PRIMARY_TABS` are drawn in the
bar: ``dex``/``shop`` open from the command header pills, ``config`` from the dock's gear."""
PRIMARY_TABS: tuple[tuple[str, str], ...] = ALL_TABS[:5]
TABS: tuple[tuple[str, str], ...] = PRIMARY_TABS
# Five spacious pills (10 pt semibold label + 8.5 pt symbol, 24-36 pt of padding each) that add
# up to the 336 pt bar: no label ever gives way to its icon.
_TAB_WIDTHS: tuple[float, ...] = (58.0, 74.0, 70.0, 62.0, 72.0)
_RPG_TABS: tuple[str, ...] = ("dex", "shop")
_TAB_ICONS: dict[str, str] = {
    "party": "square.grid.2x2.fill",
    "mac": "memorychip",
    "claude": "sparkles",
    "codex": "terminal.fill",
    "antigravity": "atom",
    "dex": "trophy.fill",
    "shop": "shield.lefthalf.filled",
    "config": "gearshape.fill",
}
_TAB_ACCENTS: dict[str, str] = {
    "party": "belkins_flame_rule",
    "mac": "belkins_cmm_aqua",
    "claude": "belkins_claude_rule",
    "codex": "belkins_codex_rule",
    "antigravity": "belkins_agy_rule",
    "dex": "belkins_gold_rule",
    "shop": "belkins_purple_rule",
    "config": "belkins_codex_rule",
}
_ACTIVE_TAB: str = "party"
_DEX_SUBTAB: str = "pokedex"     # "pokedex" (Evo) | "trophies"
_SHOP_SUBTAB: str = "gear"       # "gear" | "style"
_AGY_SUBTAB: str = "gemini"      # "gemini" | "all"
_CFG_SUBTAB: str = "display"     # "display" | "engine"
_MAC_PAGE: str = "overview"      # the Mac tab's page (SPEC-CAPACITY 15.8): see MAC_PAGES
_RESET_RADAR_EXPANDED: bool = False
_LAST_SHOP_NOTE: str = ""
_LAST_BOSS_NOTE: str = ""
_LAST_CFG_NOTE: str = ""
_LAST_AGY_NOTE: str = ""
_LIVE_SETTINGS: dict[str, Any] = {}
_LIVE_AUTOSWITCH: bool = True
_LIVE_CODEX_AUTOSWITCH: bool = False
_LIVE_AUTOSWITCH_THRESHOLD: float = 85.0
_LIVE_AUTOSWITCH_STRATEGY: str = "best"
_HUB_VIEWS: tuple[str, ...] = ("luxury", "detailed", "bento", "cleanmymac")


def get_reset_radar_expanded() -> bool:
    return bool(_RESET_RADAR_EXPANDED)


def set_reset_radar_expanded(expanded: bool) -> None:
    global _RESET_RADAR_EXPANDED
    _RESET_RADAR_EXPANDED = bool(expanded)


def toggle_reset_radar_expanded() -> None:
    global _RESET_RADAR_EXPANDED
    _RESET_RADAR_EXPANDED = not _RESET_RADAR_EXPANDED


def _cur_hub_view(snapshot: Any = None) -> str:
    v = _LIVE_SETTINGS.get("belkins_hub_view")
    if not v and snapshot is not None:
        v = snapshot.settings.get("belkins_hub_view", "luxury")
    v_str = str(v or "luxury")
    return v_str if v_str in _HUB_VIEWS else "luxury"


def _toggle_autoswitch_ui(actions: ThemeActions) -> None:
    global _LIVE_AUTOSWITCH, _LAST_CFG_NOTE
    _LIVE_AUTOSWITCH = not _LIVE_AUTOSWITCH
    _LAST_CFG_NOTE = f"Auto-Switch: {'ON ✓' if _LIVE_AUTOSWITCH else 'OFF'}"
    if callable(actions.toggle_autoswitch):
        actions.toggle_autoswitch()


def _toggle_codex_autoswitch_ui(actions: ThemeActions) -> None:
    global _LIVE_CODEX_AUTOSWITCH, _LAST_CFG_NOTE
    _LIVE_CODEX_AUTOSWITCH = not _LIVE_CODEX_AUTOSWITCH
    _LIVE_SETTINGS["codex_autoswitch_enabled"] = _LIVE_CODEX_AUTOSWITCH
    _LAST_CFG_NOTE = f"Codex Auto: {'ON ✓' if _LIVE_CODEX_AUTOSWITCH else 'OFF'}"
    toggle_fn = getattr(actions, "toggle_codex_autoswitch", None)
    if callable(toggle_fn):
        toggle_fn()
    elif callable(actions.set_setting):
        actions.set_setting("codex_autoswitch_enabled", _LIVE_CODEX_AUTOSWITCH)


def get_active_tab() -> str:
    return _ACTIVE_TAB


def set_active_tab(tab_id: str) -> None:
    """Show *tab_id*. The Mac tab shown from another tab with its Memory page chosen is an
    opening of that page (SPEC-CAPACITY 19.3, :func:`_containers_opened`)."""
    global _ACTIVE_TAB, _LAST_CFG_NOTE
    if any(t[0] == tab_id for t in ALL_TABS):
        was = _ACTIVE_TAB
        if tab_id != was:
            _LAST_CFG_NOTE = ""
        _ACTIVE_TAB = tab_id
        if tab_id == "mac" and was != "mac" and _MAC_PAGE == "memory":
            _containers_opened()


def get_cfg_subtab() -> str:
    return _CFG_SUBTAB


def set_cfg_subtab(sub: str) -> None:
    global _CFG_SUBTAB
    if sub in ("display", "engine"):
        _CFG_SUBTAB = sub


def set_dex_subtab(sub: str) -> None:
    global _DEX_SUBTAB
    if sub in ("pokedex", "trophies"):
        _DEX_SUBTAB = sub


def get_rpg_view() -> str:
    """The ``Evo | Trophies | Vault`` switcher's segment: ``evo``, ``trophies`` or ``vault``."""
    if _ACTIVE_TAB == "shop":
        return "vault"
    return "trophies" if _DEX_SUBTAB == "trophies" else "evo"


def set_rpg_view(view: str) -> None:
    """One click from any RPG view to another (``evo`` / ``trophies`` -> ``dex``, ``vault`` -> ``shop``)."""
    if view == "vault":
        set_active_tab("shop")
    elif view in ("evo", "trophies"):
        set_dex_subtab("trophies" if view == "trophies" else "pokedex")
        set_active_tab("dex")


def _slim_hero_on(snapshot: Any = None) -> bool:
    """Compact 34 pt command header unless the user opted into the full RPG hero (unset = slim)."""
    if "belkins_slim_hero" in _LIVE_SETTINGS:
        return bool(_LIVE_SETTINGS["belkins_slim_hero"])
    settings = getattr(snapshot, "settings", None)
    if isinstance(settings, dict) and "belkins_slim_hero" in settings:
        return bool(settings["belkins_slim_hero"])
    return True


def set_shop_subtab(sub: str) -> None:
    global _SHOP_SUBTAB
    if sub in ("gear", "style"):
        _SHOP_SUBTAB = sub


def get_agy_subtab() -> str:
    return _AGY_SUBTAB


def set_agy_subtab(sub: str) -> None:
    global _AGY_SUBTAB
    if sub in ("gemini", "all"):
        _AGY_SUBTAB = sub


def _tab_bounds() -> list[tuple[str, str, float, float]]:
    """Cumulative ``(tab_id, label, x0, x1)`` spans across the 336pt weighted tab bar."""
    bounds: list[tuple[str, str, float, float]] = []
    cur_x = CARD_X
    for (tab_id, label), seg_w in zip(TABS, _TAB_WIDTHS):
        bounds.append((tab_id, label, cur_x, cur_x + seg_w))
        cur_x += seg_w
    return bounds


def _fmt_compact_coins(n: int) -> str:
    val = int(n)
    if val >= 1_000_000:
        m = val / 1_000_000.0
        return f"{m:.1f}M" if m >= 10.0 else f"{m:.2f}M"
    if val >= 10_000:
        k = val / 1_000.0
        return f"{k:.0f}K" if k >= 100.0 else f"{k:.1f}K"
    return f"{val:,}"


# ---------------------------------------------------------------- layout ---
CARD_X = 12.0
PAD = 12.0
CARD_R = 12.0
GAP = 10.0
TOP_GAP = 4.0
TAIL_GAP = 4.0
X0 = CARD_X + PAD                          # 24
X1 = W - CARD_X - PAD                      # 336
W_INNER = X1 - X0                          # 312
HX = X0 + 10
COL_RESET_W = 62.0
COL_PCT_R = X1 - COL_RESET_W - 4           # 268
COL_PCT_W = 40.0
COL_BAR_W = 62.0
COL_BAR_X = COL_PCT_R - COL_PCT_W - 6 - COL_BAR_W
COL_LABEL_R = COL_BAR_X - 6
CAP_STEP = 15.0
HEAD_BASE = 24.0
HEAD_AFTER = 12.0
WIN_LABEL_W = 46.0
WIN_STEP = 21.0
ROW_BASE = 19.0
ROW_CAP = 15.0
ROW_END = 11.0
INK = 4.0
PART_END = 10.0
ACCENT_W = 3.5
ROW_HL = {"hl_inset": CARD_X + 4, "hl_vinset": 1.0, "hl_radius": 7.0}

# ------------------------------------------------------------------ fonts ---
F: dict[str, tuple[float, str, bool, bool, bool]] = {
    "title": (13.0, "bold", False, False, True),
    "hero_name": (13.5, "semibold", False, False, True),
    "hero_big": (20.0, "bold", True, False, True),
    "primary": (12.0, "regular", False, False, False),
    "primary_med": (12.5, "medium", False, False, False),
    "secondary": (11.0, "regular", False, False, False),
    "secondary_med": (11.0, "medium", False, False, False),
    "caption": (10.5, "regular", False, False, False),
    "caption_med": (10.5, "medium", False, False, False),
    "num": (11.5, "semibold", True, False, True),
    "num_bar": (11.0, "semibold", True, False, True),
    "num_small": (10.5, "regular", True, False, False),
    "slot": (10.5, "medium", True, False, False),
    "code": (10.0, "medium", False, True, False),
    "tag": (9.5, "semibold", False, False, False),
    "tab": (10.0, "semibold", False, False, False),
}

_WHITE = (255, 255, 255)
_ROLES: tuple[tuple[str, tuple, tuple, Any], ...] = (
    ("belkins_cmm_canvas", (245, 246, 250, 0.97), (15, 18, 27, 0.96), None),
    ("belkins_cmm_aqua", (8, 114, 90), (74, 242, 198), _WHITE),
    ("belkins_cmm_icon", (100, 110, 132), (168, 178, 206), _WHITE),
    ("belkins_cmm_sub", (84, 93, 114), (176, 186, 210), _WHITE),
    ("belkins_cmm_coral", (188, 42, 32), (255, 116, 96), _WHITE),
    ("belkins_card", (255, 255, 255, 0.94), (255, 255, 255, 0.06), None),
    ("belkins_card_edge", (0, 0, 0, 0.06), (255, 255, 255, 0.11), None),
    ("belkins_tile_claude", (255, 255, 255, 0.94), (255, 255, 255, 0.06), None),
    ("belkins_tile_claude_edge", (0, 0, 0, 0.06), (255, 255, 255, 0.11), None),
    ("belkins_tile_codex", (255, 255, 255, 0.94), (255, 255, 255, 0.06), None),
    ("belkins_tile_codex_edge", (0, 0, 0, 0.06), (255, 255, 255, 0.11), None),
    ("belkins_glass_btn", (255, 255, 255, 0.85), (255, 255, 255, 0.08), None),
    ("belkins_glass_btn_edge", (0, 0, 0, 0.08), (255, 255, 255, 0.14), None),
    ("belkins_inner_panel", (247, 249, 253, 0.92), (10, 13, 22, 0.44), None),
    ("belkins_inner_edge", (0, 0, 0, 0.05), (255, 255, 255, 0.08), None),
    ("belkins_plan_pill", (0, 0, 0, 0.06), (255, 255, 255, 0.10), (255, 255, 255, 0.18)),
    ("belkins_plan_text", (72, 78, 92), (212, 218, 232), _WHITE),
    ("belkins_arcade_card", (255, 251, 238, 0.80), (32, 26, 18, 0.68), None),
    ("belkins_arcade_edge", (217, 155, 12, 0.42), (250, 204, 21, 0.45), None),
    ("belkins_hero_card", (255, 255, 255, 0.78), (255, 255, 255, 0.065), None),
    ("belkins_hero_edge", (0, 0, 0, 0.07), (255, 255, 255, 0.12), None),
    ("belkins_flame_rule", (242, 82, 34), (255, 102, 51), _WHITE),
    ("belkins_claude_rule", (217, 119, 87), (235, 138, 104), _WHITE),
    ("belkins_codex_rule", (16, 163, 127), (52, 211, 153), _WHITE),
    ("belkins_agy_rule", (59, 130, 246), (96, 165, 250), _WHITE),
    ("belkins_agy_pill", (59, 130, 246, 0.14), (96, 165, 250, 0.22), (255, 255, 255, 0.22)),
    ("belkins_agy_text", (29, 78, 216), (147, 197, 253), _WHITE),
    ("belkins_tile_agy", (245, 249, 255, 0.94), (30, 58, 138, 0.18), None),
    ("belkins_attn_rule", (255, 149, 0), (255, 159, 10), _WHITE),
    ("belkins_sprite_pad", (22, 24, 34, 0.82), (14, 16, 24, 0.62), None),
    ("belkins_sprite_edge", (242, 82, 34, 0.50), (255, 114, 62, 0.50), None),
    ("belkins_solar_pad", (44, 20, 16, 0.82), (32, 14, 12, 0.62), None),
    ("belkins_solar_edge", (250, 190, 25, 0.78), (250, 204, 21, 0.80), None),
    ("belkins_emerald_pad", (12, 36, 28, 0.82), (10, 26, 20, 0.62), None),
    ("belkins_emerald_edge", (40, 199, 138, 0.75), (52, 211, 153, 0.80), None),
    ("belkins_nebula_pad", (24, 16, 46, 0.82), (16, 11, 34, 0.62), None),
    ("belkins_nebula_edge", (168, 85, 247, 0.78), (192, 132, 252, 0.80), None),
    ("belkins_boss_pad", (40, 14, 20, 0.82), (28, 10, 15, 0.62), None),
    ("belkins_boss_edge", (239, 68, 68, 0.70), (248, 113, 113, 0.75), None),
    ("belkins_gold_rule", (217, 155, 12), (250, 204, 21), _WHITE),
    ("belkins_gold_text", (134, 82, 0), (250, 204, 21), _WHITE),
    ("belkins_gold_pill", (250, 190, 25, 0.16), (250, 204, 21, 0.20), (255, 255, 255, 0.22)),
    ("belkins_purple_rule", (147, 51, 234), (192, 132, 252), _WHITE),
    ("belkins_purple_text", (126, 34, 206), (216, 180, 254), _WHITE),
    ("belkins_purple_pill", (168, 85, 247, 0.16), (192, 132, 252, 0.22), (255, 255, 255, 0.22)),
    ("belkins_tab_bar", (0, 0, 0, 0.05), (10, 12, 20, 0.42), None),
    ("belkins_tab_active", (242, 82, 34, 0.16), (255, 102, 51, 0.28), None),
    ("belkins_tab_active_glass", (255, 255, 255, 0.88), (255, 255, 255, 0.15), None),
    ("belkins_tab_active_edge", (0, 0, 0, 0.12), (255, 255, 255, 0.30), None),
    ("belkins_tab_active_fill", (242, 82, 34), (196, 56, 12), _WHITE),
    ("belkins_tab_active_text", (20, 22, 28), (255, 255, 255), _WHITE),
    ("belkins_tab_inactive_text", (65, 70, 82, 0.90), (215, 222, 235, 0.82), _WHITE),
    ("belkins_subtab_bg", (0, 0, 0, 0.045), (255, 255, 255, 0.06), None),
    ("belkins_subtab_active", (242, 82, 34, 0.15), (255, 108, 58, 0.24), None),
    ("belkins_tab_edge", (242, 82, 34, 0.45), (255, 112, 56, 0.55), None),
    ("belkins_xp_fill", (242, 82, 34), (255, 112, 56), _WHITE),
    ("belkins_xp_solar", (234, 158, 12), (250, 204, 21), _WHITE),
    ("belkins_xp_emerald", (16, 185, 129), (52, 211, 153), _WHITE),
    ("belkins_xp_nebula", (168, 85, 247), (192, 132, 252), _WHITE),
    ("belkins_xp_track", (0, 0, 0, 0.10), (255, 255, 255, 0.14), (255, 255, 255, 0.28)),
    ("belkins_flame_text", (182, 48, 8), (255, 138, 88), _WHITE),
    ("belkins_flame_pill", (255, 243, 238), (255, 108, 58, 0.20), (255, 255, 255, 0.22)),
    ("belkins_good_pill", (238, 252, 242), (48, 209, 88, 0.18), (255, 255, 255, 0.22)),
    ("belkins_warn_pill", (255, 254, 245), (255, 159, 10, 0.20), (255, 255, 255, 0.22)),
    ("belkins_crit_pill", (255, 244, 244), (255, 69, 58, 0.20), (255, 255, 255, 0.22)),
    ("belkins_badge_on", (250, 190, 25, 0.16), (250, 204, 21, 0.18), (255, 255, 255, 0.22)),
    ("belkins_badge_on_edge", (217, 155, 12, 0.35), (250, 204, 21, 0.38), None),
    ("belkins_badge_off", (0, 0, 0, 0.04), (255, 255, 255, 0.05), (255, 255, 255, 0.12)),
    ("belkins_badge_off_edge", (0, 0, 0, 0.07), (255, 255, 255, 0.08), None),
    ("belkins_hair", (0, 0, 0, 0.07), (255, 255, 255, 0.08), None),
    ("belkins_track", (0, 0, 0, 0.09), (255, 255, 255, 0.12), (255, 255, 255, 0.28)),
    ("belkins_track_edge", (0, 0, 0, 0.06), (255, 255, 255, 0.08), None),
    ("belkins_warn_fill", (255, 149, 0), (255, 159, 10), _WHITE),
    ("belkins_crit_fill", (255, 59, 48), (255, 69, 58), _WHITE),
    ("belkins_good_fill", (34, 197, 94), (52, 211, 153), _WHITE),
)

SEV_FILL = {
    "ok": "belkins_good_fill",
    "warn": "belkins_warn_fill",
    "crit": "belkins_crit_fill",
    "good": "belkins_good_fill",
    "dim": "dead_fill",
}
SEV_TEXT = {
    "ok": "label",
    "warn": "warn_text",
    "crit": "crit_text",
    "good": "good_text",
    "dim": "secondary",
}
CAP_ROLE = {"dim": "secondary", "accent": "belkins_flame_text", "ok": "secondary", "tag": "belkins_flame_text"}

_roles_done = False


def _ensure_roles() -> None:
    global _roles_done
    if _roles_done:
        return
    for name, light, dark, hover in _ROLES:
        register_role(name, light, dark, hover=hover)
    _roles_done = True


_REBRAND_CLAUDE_SWAP_RE = re.compile(r"(?<![\w.@/-])claude-swap(?![\w.@/-])", re.IGNORECASE)
_REBRAND_CSWAP_RE = re.compile(r"(?<![\w.@/-])cswap(?![\w.@/-])")


def _rebrand_bswap(s: str) -> str:
    """Safely replace standalone ``cswap`` -> ``bswap`` and ``claude-swap`` -> ``Belkins Usage Panel``.

    Email/path-safe boundaries avoid mangling emails (``foo-cswap@bar.com``) or
    dotfile/filesystem paths (``~/.claude-swap-backup``).
    """
    if not s:
        return s
    out = _REBRAND_CLAUDE_SWAP_RE.sub(APP_BRAND, s)
    return _REBRAND_CSWAP_RE.sub("bswap", out)


# ---------------------------------------------------------- draw helpers ---


class _Measure:
    """A Pen stand-in for the layout pass: measures text, draws nothing."""

    hl = False

    def __init__(self) -> None:
        self._pen = Pen()

    def width(self, *a: Any, **k: Any) -> float:
        return self._pen.width(*a, **k)

    def fit(self, *a: Any, **k: Any) -> str:
        return self._pen.fit(*a, **k)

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
        if not s:
            return 0.0
        s = self._pen.fit(s, size, weight, maxw, mono=mono, code=code, kern=kern, rounded=rounded)
        return self._pen.width(s, size, weight, mono=mono, code=code, kern=kern, rounded=rounded) if s else 0.0

    def chip(
        self,
        text_s: str,
        x: float,
        y: float,
        size: float = 10.0,
        *,
        role: Any = "secondary",
        bg: Any = "chip",
        maxw: float | None = None,
        weight: Any = "regular",
    ) -> float:
        if not text_s:
            return 0.0
        inner = None if maxw is None else max(0.0, maxw - 6.0)
        return (
            self._pen.width(self._pen.fit(text_s, size, weight, inner, code=True), size, weight, code=True)
            + 6.0
        )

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
        return self._pen.width(text_s, size, weight) + 10.0 if text_s else 0.0

    def symbol(self, name: str, x: float, y: float, size: float, *a: Any, **k: Any) -> float:
        return size

    def _nothing(self, *a: Any, **k: Any) -> None:
        return None

    rrect = panel = bar = circle = line = _nothing


def text(
    pen: Any,
    s: str,
    fk: str,
    role: str,
    x: float,
    baseline: float,
    *,
    maxw: float | None = None,
    right: bool = False,
    center: bool = False,
) -> float:
    if not s or (maxw is not None and maxw <= 0):
        return 0.0
    size, weight, mono, code, rounded = F[fk]
    return pen.text(
        s,
        x,
        baseline,
        size,
        weight,
        role,
        mono=mono,
        code=code,
        right=right,
        center=center,
        maxw=maxw,
        rounded=rounded,
    )


def text_w(pen: Any, s: str, fk: str) -> float:
    size, weight, mono, code, rounded = F[fk]
    return pen.width(s, size, weight, mono=mono, code=code, rounded=rounded)


def luxury_bar(
    pen: Any,
    x: float,
    mid_y: float,
    w: float,
    pct: float | None,
    sev: str,
    *,
    h: float = 5.5,
    expired: bool = False,
    fill_override: str | None = None,
) -> None:
    """Luxury continuous precision gauge with quartile micro-ticks, top glass sheen, and specular leading edge."""
    if isinstance(pen, _Measure) or w <= 4.0:
        return
    y = mid_y - h / 2.0
    r = h / 2.0
    fill_role = "dead_fill" if expired else (fill_override or SEV_FILL.get(sev, "ok"))
    frac = 0.0 if (pct is None or expired) else max(0.0, min(1.0, float(pct) / 100.0))

    # 1. Recessed precision capsule track
    pen.rrect(x, y, w, h, r, "belkins_track", stroke="belkins_track_edge", stroke_width=0.5)

    try:
        from AppKit import NSBezierPath, NSColor
        from Foundation import NSMakeRect
    except Exception:
        NSBezierPath = None  # type: ignore[assignment]

    # 2. Subtle quartile micro-ticks (25%, 50%, 75%) inside track
    if NSBezierPath is not None and w >= 42.0:
        NSColor.colorWithSRGBRed_green_blue_alpha_(1.0, 1.0, 1.0, 0.09).setFill()
        for q in (0.25, 0.50, 0.75):
            tx = x + w * q
            NSBezierPath.fillRect_(NSMakeRect(tx, y + 1.0, 0.75, max(1.0, h - 2.0)))

    # 3. Continuous status fill + top specular glass sheen + leading edge indicator
    if frac > 0.005:
        fill_w = max(h, w * frac)
        pen.rrect(x, y, fill_w, h, r, fill_role)
        if NSBezierPath is not None and not expired:
            # Top glass sheen along filled bar
            if fill_w > r * 2.0:
                NSColor.colorWithSRGBRed_green_blue_alpha_(1.0, 1.0, 1.0, 0.24).setFill()
                NSBezierPath.fillRect_(NSMakeRect(x + r * 0.6, y + 0.6, max(1.0, fill_w - r * 1.2), max(1.0, h * 0.36)))
            # Specular leading-edge jewel cap
            if 0.03 < frac < 0.995 and fill_w >= h + 1.5:
                NSColor.colorWithSRGBRed_green_blue_alpha_(1.0, 1.0, 1.0, 0.72).setFill()
                NSBezierPath.fillRect_(NSMakeRect(x + fill_w - 2.4, y + 0.8, 1.6, max(1.0, h - 1.6)))


def draw_pixel_companion(
    pen: Any,
    stage: EvolutionStage | RaidBossSpec,
    x: float,
    y: float,
    size: float,
    *,
    mood_key: str = "locked_in",
    equipped: set[str] | tuple[str, ...] = (),
    is_boss: bool = False,
    animate: bool = False,
) -> None:
    """Draw a luxury 14x14 pixel-art Belkins companion or Raid Boss inside a double-bezel studio medallion."""
    if isinstance(pen, _Measure):
        return
    eq = set(equipped or ())
    if is_boss:
        pad_role, edge_role = "belkins_boss_pad", "belkins_boss_edge"
        ped_rgb = (248, 113, 113)
    elif "solar_pad" in eq:
        pad_role, edge_role = "belkins_solar_pad", "belkins_solar_edge"
        ped_rgb = (250, 204, 21)
    elif "emerald_pad" in eq:
        pad_role, edge_role = "belkins_emerald_pad", "belkins_emerald_edge"
        ped_rgb = (52, 211, 153)
    elif "nebula_pad" in eq:
        pad_role, edge_role = "belkins_nebula_pad", "belkins_nebula_edge"
        ped_rgb = (192, 132, 252)
    elif "shiny_core" in eq:
        pad_role, edge_role = "belkins_sprite_pad", "belkins_solar_edge"
        ped_rgb = (250, 204, 21)
    else:
        pad_role, edge_role = "belkins_sprite_pad", "belkins_sprite_edge"
        ped_rgb = (255, 114, 62)

    med_r = 10.0 if size >= 40.0 else 6.5
    pen.rrect(x, y, size, size, med_r, pad_role, stroke=edge_role, stroke_width=1.15)
    grid = stage.sprite
    rows = len(grid)
    cols = len(grid[0]) if rows else 14
    pad = max(2.2, size * 0.088)
    cell = (size - 2.0 * pad) / float(max(rows, cols))
    ox = x + pad
    oy = y + pad

    # 4-frame lightweight retro idle phase (~2.2 FPS, zero state retention)
    frame = (int(time.monotonic() * 2.2) + (2 if is_boss else 0)) % 4 if animate else 0
    body_bob_y = (cell * 0.42) if (animate and frame in (1, 2)) else 0.0
    spark_bob_y = (-cell * 0.35) if (animate and frame % 2 == 1) else 0.0
    blink_frame = animate and (frame == 3)

    if not is_boss and "shiny_core" in eq:
        # Royal Aurum, Cyber-Platinum & Imperial Amethyst Mythic Palette
        b_r, b_g, b_b = (245, 196, 48)
        a_r, a_g, a_b = (224, 242, 254)
        c_r, c_g, c_b = (192, 132, 252)
        s_r, s_g, s_b = (56, 189, 248)
        o_rgb = (54, 46, 82)
    else:
        b_r, b_g, b_b = stage.body_rgb
        a_r, a_g, a_b = stage.accent_rgb
        c_r, c_g, c_b = stage.crest_rgb
        s_r, s_g, s_b = stage.spark_rgb
        o_rgb = (46, 52, 74) if not is_boss else (58, 28, 38)
        if not is_boss:
            if mood_key == "overdrive":
                s_r, s_g, s_b = (255, 110, 48)
            elif mood_key == "wall_guard":
                s_r, s_g, s_b = (251, 191, 36)

    palette = {
        "O": (o_rgb[0], o_rgb[1], o_rgb[2], 1.0),
        "B": (b_r, b_g, b_b, 1.0),
        "A": (a_r, a_g, a_b, 1.0),
        "C": (c_r, c_g, c_b, 1.0),
        "E": (255, 255, 255, 1.0),
        "S": (s_r, s_g, s_b, 0.96),
    }
    try:
        from AppKit import NSBezierPath, NSColor
        from Foundation import NSMakeRect
    except Exception:
        return

    # Subtle inner glass bezel & illuminated holo-pedestal platform under the companion's feet
    if size >= 30.0:
        NSColor.colorWithSRGBRed_green_blue_alpha_(1.0, 1.0, 1.0, 0.06).setStroke()
        inner_bp = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
            NSMakeRect(x + 1.8, y + 1.8, size - 3.6, size - 3.6), max(2.0, med_r - 1.5), max(2.0, med_r - 1.5)
        )
        inner_bp.setLineWidth_(0.6)
        inner_bp.stroke()

        # Glowing holo-stage ellipse at the base so feet/silhouette stand on a lit pedestal
        ped_w = size * 0.68
        ped_h = max(2.8, cell * 1.15)
        ped_x = x + (size - ped_w) / 2.0
        ped_y = oy + (rows - 1.15) * cell
        NSColor.colorWithSRGBRed_green_blue_alpha_(
            ped_rgb[0] / 255.0, ped_rgb[1] / 255.0, ped_rgb[2] / 255.0, 0.24
        ).setFill()
        NSBezierPath.bezierPathWithOvalInRect_(NSMakeRect(ped_x, ped_y, ped_w, ped_h)).fill()
        NSColor.colorWithSRGBRed_green_blue_alpha_(
            ped_rgb[0] / 255.0, ped_rgb[1] / 255.0, ped_rgb[2] / 255.0, 0.52
        ).setFill()
        NSBezierPath.bezierPathWithOvalInRect_(
            NSMakeRect(ped_x + ped_w * 0.18, ped_y + ped_h * 0.22, ped_w * 0.64, ped_h * 0.52)
        ).fill()

    # Nebula Pad twinkling starfield pixels
    if not is_boss and "nebula_pad" in eq:
        for s_idx, (sc, sr) in enumerate(((1, 3), (12, 2), (2, 11), (11, 12))):
            twinkle_a = 0.92 if (not animate or (s_idx + frame) % 2 == 0) else 0.35
            sz_mul = 0.82 if (animate and (s_idx + frame) % 2 == 0) else 0.62
            NSColor.colorWithSRGBRed_green_blue_alpha_(216 / 255.0, 180 / 255.0, 254 / 255.0, twinkle_a).setFill()
            NSBezierPath.fillRect_(NSMakeRect(ox + sc * cell, oy + sr * cell, cell * sz_mul, cell * sz_mul))

    # Context Berry glowing crimson aura sparks
    if not is_boss and "context_berry" in eq:
        NSColor.colorWithSRGBRed_green_blue_alpha_(244 / 255.0, 63 / 255.0, 94 / 255.0, 0.90).setFill()
        for b_idx, (bc, br) in enumerate(((0, 4), (13, 4), (0, 9), (13, 9))):
            by_off = (-cell * 0.35) if (animate and (b_idx + frame) % 2 == 1) else 0.0
            NSBezierPath.fillRect_(NSMakeRect(ox + bc * cell, oy + br * cell + by_off, cell + 0.1, cell + 0.1))

    # Cyber Halo orbital lightning nodes
    if not is_boss and "cyber_halo" in eq:
        halo_nodes = ((1, 1), (12, 1), (13, 6), (12, 12), (1, 12), (0, 6))
        for h_idx, (hc, hr) in enumerate(halo_nodes):
            is_pulse = animate and (h_idx % 3 == frame % 3)
            if is_pulse:
                NSColor.colorWithSRGBRed_green_blue_alpha_(224 / 255.0, 242 / 255.0, 254 / 255.0, 1.0).setFill()
            else:
                NSColor.colorWithSRGBRed_green_blue_alpha_(56 / 255.0, 189 / 255.0, 248 / 255.0, 0.90).setFill()
            NSBezierPath.fillRect_(NSMakeRect(ox + hc * cell, oy + hr * cell, cell + 0.2, cell + 0.2))

    # Mini-Drone Sidekick hovering in top-left corner
    if not is_boss and "mini_drone" in eq:
        drone_bob = (-cell * 0.45) if (animate and frame in (1, 3)) else 0.0
        beacon_rgb = (250, 204, 21) if frame % 2 == 0 else (52, 211, 153)
        drone_px = (
            (0, 1, (56, 189, 248)),
            (1, 1, beacon_rgb),
            (0, 2, (248, 250, 252)),
            (1, 2, (56, 189, 248)),
        )
        for dc, dr, (rr, gg, bb) in drone_px:
            NSColor.colorWithSRGBRed_green_blue_alpha_(rr / 255.0, gg / 255.0, bb / 255.0, 1.0).setFill()
            NSBezierPath.fillRect_(NSMakeRect(ox + dc * cell, oy + dr * cell + drone_bob, cell + 0.2, cell + 0.2))

    do_bevel = size >= 30.0
    for r_idx, row_str in enumerate(grid):
        # Feet stay planted in bottom 2 rows while upper torso/head gently breathes
        row_bob = body_bob_y if r_idx < (rows - 2) else 0.0
        prev_row = grid[r_idx - 1] if r_idx > 0 else ""
        for c_idx, ch in enumerate(row_str):
            rgba = palette.get(ch)
            if rgba is None:
                continue
            cr, cg, cb_val, alpha = rgba
            py_off = spark_bob_y if ch == "S" else row_bob
            if ch == "E" and blink_frame and (is_boss or "deal_shades" not in eq):
                cr, cg, cb_val = b_r, b_g, b_b
            NSColor.colorWithSRGBRed_green_blue_alpha_(
                cr / 255.0, cg / 255.0, cb_val / 255.0, alpha
            ).setFill()
            px = ox + c_idx * cell
            py = oy + r_idx * cell + py_off
            NSBezierPath.fillRect_(NSMakeRect(px, py, cell + 0.25, cell + 0.25))
            # Subtle 1px top-specular micro-bevel on top-exposed armor/crest cells
            if do_bevel and ch in ("B", "C", "A") and (not prev_row or prev_row[c_idx] != ch):
                NSColor.colorWithSRGBRed_green_blue_alpha_(1.0, 1.0, 1.0, 0.24).setFill()
                NSBezierPath.fillRect_(NSMakeRect(px, py, cell + 0.2, max(0.7, cell * 0.28)))
            if not is_boss and ch == "E" and "deal_shades" in eq:
                if blink_frame and c_idx >= (cols // 2):
                    NSColor.colorWithSRGBRed_green_blue_alpha_(224 / 255.0, 242 / 255.0, 254 / 255.0, 1.0).setFill()
                else:
                    NSColor.colorWithSRGBRed_green_blue_alpha_(6 / 255.0, 182 / 255.0, 212 / 255.0, 1.0).setFill()
                NSBezierPath.fillRect_(NSMakeRect(px - cell * 0.2, py, cell * 1.4, cell + 0.25))

    # Sovereign Crown headgear (with dark rim base, gold prongs, and glowing center jewel)
    if not is_boss and "sovereign_crown" in eq:
        crown_px = (
            (5, 0, (254, 240, 138)),
            (7, 0, (254, 249, 195) if (animate and frame == 1) else (250, 204, 21)),
            (9, 0, (254, 240, 138)),
            (5, 1, (245, 158, 11)),
            (6, 1, (250, 204, 21)),
            (7, 1, (244, 63, 94) if "shiny_core" in eq else (56, 189, 248)),  # Center crown jewel!
            (8, 1, (250, 204, 21)),
            (9, 1, (245, 158, 11)),
        )
        for cc, cr_y, (rr, gg, bb) in crown_px:
            NSColor.colorWithSRGBRed_green_blue_alpha_(rr / 255.0, gg / 255.0, bb / 255.0, 1.0).setFill()
            NSBezierPath.fillRect_(NSMakeRect(ox + cc * cell, oy + cr_y * cell + body_bob_y, cell + 0.25, cell + 0.25))

    # Plasma Token Blade weapon on right side
    if not is_boss and "plasma_blade" in eq:
        blade_px = (
            (13, 3, (34, 211, 238)),
            (13, 4, (34, 211, 238)),
            (13, 5, (56, 189, 248)),
            (13, 6, (232, 121, 249)),
            (12, 7, (250, 204, 21)),
            (13, 7, (250, 204, 21)),
            (13, 8, (148, 163, 184)),
        )
        gleam_row = 3 + (frame % 3) if animate else -1
        for bc, br, (rr, gg, bb) in blade_px:
            if br == gleam_row:
                rr, gg, bb = (224, 242, 254)
            NSColor.colorWithSRGBRed_green_blue_alpha_(rr / 255.0, gg / 255.0, bb / 255.0, 1.0).setFill()
            NSBezierPath.fillRect_(NSMakeRect(ox + bc * cell, oy + br * cell + body_bob_y * 0.6, cell + 0.25, cell + 0.25))


def symbol(
    pen: Any, name: str, x: float, mid: float, size: float, role: str, weight: str = "semibold"
) -> float:
    return pen.symbol(name, x, mid, size, role, weight, anchor="leftmid")


def hairline(pen: Any, x0: float, x1: float, y: float) -> None:
    pen.line(x0, y, x1, "belkins_hair", thickness=0.5)


def _pill_w(pen: Any, s: str) -> float:
    return text_w(pen, s, "tag") + 10.0


def _clip_to(w: float, h: float, draw: Callable[[], None]) -> None:
    from AppKit import NSBezierPath, NSGraphicsContext
    from Foundation import NSMakeRect

    NSGraphicsContext.saveGraphicsState()
    try:
        NSBezierPath.clipRect_(NSMakeRect(0, 0, w, h))
        draw()
    finally:
        NSGraphicsContext.restoreGraphicsState()


def _card_surface_roles(default_fill: str, default_edge: str, default_rule: str | None) -> tuple[str, str, str | None]:
    """If the user equipped `arcade_skin` in the Mart, reskin all cards into the Gold Arcade Console theme!"""
    eq = load_game_save()["equipped"]
    if "arcade_skin" in eq:
        return "belkins_arcade_card", "belkins_arcade_edge", (default_rule or "belkins_gold_rule")
    return default_fill, default_edge, default_rule


def _draw_cmm_backdrop(pen: Any, w: float, h: float, *, top_glow: bool = False) -> None:
    """Paint the Belkins luxury dark obsidian-slate game HUD canvas across a block."""
    if isinstance(pen, _Measure) or w <= 0 or h <= 0:
        return
    pen.rrect(0.0, 0.0, w, h, 0.0, "belkins_cmm_canvas")
    if not top_glow:
        return
    try:
        from AppKit import NSBezierPath, NSColor, NSGradient, NSGraphicsContext
        from Foundation import NSMakePoint, NSMakeRect

        NSGraphicsContext.saveGraphicsState()
        try:
            NSBezierPath.clipRect_(NSMakeRect(0.0, 0.0, w, h))
            center = NSMakePoint(w - 39.0, 29.0)
            # Outer Cyber-Emerald ambient field behind the Game Companion Mascot
            e0 = NSColor.colorWithSRGBRed_green_blue_alpha_(0.22, 0.90, 0.72, 0.16)
            e1 = NSColor.colorWithSRGBRed_green_blue_alpha_(0.22, 0.90, 0.72, 0.0)
            grad_outer = NSGradient.alloc().initWithStartingColor_endingColor_(e0, e1)
            grad_outer.drawFromCenter_radius_toCenter_radius_options_(center, 4.0, center, 54.0, 0)
            # Inner warm Belkins Ember/Gold core halo
            g0 = NSColor.colorWithSRGBRed_green_blue_alpha_(1.00, 0.68, 0.24, 0.22)
            g1 = NSColor.colorWithSRGBRed_green_blue_alpha_(1.00, 0.42, 0.18, 0.0)
            grad_inner = NSGradient.alloc().initWithStartingColor_endingColor_(g0, g1)
            grad_inner.drawFromCenter_radius_toCenter_radius_options_(center, 1.5, center, 30.0, 0)
        finally:
            NSGraphicsContext.restoreGraphicsState()
    except Exception:
        pass


def _octagon_path(NSBezierPath: Any, NSMakePoint: Any, x: float, y: float, size: float, cut: float) -> Any:
    """Construct a sleek 8-sided chamfered Cyber-Medallion octagon path."""
    p = NSBezierPath.bezierPath()
    p.moveToPoint_(NSMakePoint(x + cut, y))
    p.lineToPoint_(NSMakePoint(x + size - cut, y))
    p.lineToPoint_(NSMakePoint(x + size, y + cut))
    p.lineToPoint_(NSMakePoint(x + size, y + size - cut))
    p.lineToPoint_(NSMakePoint(x + size - cut, y + size))
    p.lineToPoint_(NSMakePoint(x + cut, y + size))
    p.lineToPoint_(NSMakePoint(x, y + size - cut))
    p.lineToPoint_(NSMakePoint(x, y + cut))
    p.closePath()
    return p


def _draw_sparkle_star(NSBezierPath: Any, NSMakePoint: Any, cx: float, cy: float, r: float) -> None:
    """Draw a crisp 4-point RPG vector star sparkle centered at (cx, cy)."""
    inner = r * 0.30
    sp = NSBezierPath.bezierPath()
    sp.moveToPoint_(NSMakePoint(cx, cy - r))
    sp.lineToPoint_(NSMakePoint(cx + inner, cy - inner))
    sp.lineToPoint_(NSMakePoint(cx + r, cy))
    sp.lineToPoint_(NSMakePoint(cx + inner, cy + inner))
    sp.lineToPoint_(NSMakePoint(cx, cy + r))
    sp.lineToPoint_(NSMakePoint(cx - inner, cy + inner))
    sp.lineToPoint_(NSMakePoint(cx - r, cy))
    sp.lineToPoint_(NSMakePoint(cx - inner, cy - inner))
    sp.closePath()
    sp.fill()


def _draw_game_hero_emblem(
    pen: Any,
    stage: EvolutionStage,
    x: float,
    y: float,
    size: float = 46.0,
    equipped: set[str] | tuple[str, ...] = (),
    animate: bool = False,
    *,
    mood_key: str = "locked_in",
) -> None:
    """Draw a high-craft vector + pixel-HD Belkins Cyber-RPG Mascot Emblem on the top-right (`size = 46`)."""
    if isinstance(pen, _Measure):
        return
    try:
        from AppKit import NSBezierPath, NSColor, NSGradient, NSGraphicsContext
        from Foundation import NSMakePoint, NSMakeRect
    except Exception:
        return

    eq = set(equipped or ())
    frame = (int(time.monotonic() * 2.2)) % 4 if animate else 0

    # Accent palette driven by equipped pad/core, defaulting to glowing RPG Gold & Cyber Ember
    if "emerald_pad" in eq:
        rim_rgb = (52, 211, 153)
        glow_rgb = (16, 185, 129)
    elif "nebula_pad" in eq:
        rim_rgb = (192, 132, 252)
        glow_rgb = (168, 85, 247)
    elif "solar_pad" in eq or "shiny_core" in eq:
        rim_rgb = (255, 204, 51)
        glow_rgb = (255, 149, 0)
    else:
        rim_rgb = (255, 184, 77)   # #FFB84D RPG Gold
        glow_rgb = (255, 107, 53)  # #FF6B35 Cyber Ember

    NSGraphicsContext.saveGraphicsState()
    try:
        cx = x + size * 0.5
        cy = y + size * 0.5

        # 1. Soft radial Gold/Ember energy halo (NSGradient) behind the medallion
        halo_c0 = NSColor.colorWithSRGBRed_green_blue_alpha_(
            rim_rgb[0] / 255.0, rim_rgb[1] / 255.0, rim_rgb[2] / 255.0, 0.38
        )
        halo_c1 = NSColor.colorWithSRGBRed_green_blue_alpha_(
            glow_rgb[0] / 255.0, glow_rgb[1] / 255.0, glow_rgb[2] / 255.0, 0.0
        )
        halo_grad = NSGradient.alloc().initWithStartingColor_endingColor_(halo_c0, halo_c1)
        center_pt = NSMakePoint(cx, cy)
        halo_grad.drawFromCenter_radius_toCenter_radius_options_(
            center_pt, size * 0.15, center_pt, size * 0.86, 0
        )

        # 2. Sleek Chamfered Cyber-Medallion / Octagon Shield
        cut = round(size * 0.22, 1)
        outer_oct = _octagon_path(NSBezierPath, NSMakePoint, x, y, size, cut)

        # Recessed deep cyber-obsidian gradient fill
        bg_top = NSColor.colorWithSRGBRed_green_blue_alpha_(0.13, 0.16, 0.26, 0.96)
        bg_bot = NSColor.colorWithSRGBRed_green_blue_alpha_(0.05, 0.06, 0.11, 0.98)
        bg_grad = NSGradient.alloc().initWithStartingColor_endingColor_(bg_top, bg_bot)
        bg_grad.drawInBezierPath_angle_(outer_oct, 90.0)

        # Glowing Gold/Ember outer shield rim
        NSColor.colorWithSRGBRed_green_blue_alpha_(
            rim_rgb[0] / 255.0, rim_rgb[1] / 255.0, rim_rgb[2] / 255.0, 0.88
        ).setStroke()
        outer_oct.setLineWidth_(1.35)
        outer_oct.stroke()

        # Inner specular octagon bezel ring
        in_pad = 2.4
        inner_oct = _octagon_path(
            NSBezierPath,
            NSMakePoint,
            x + in_pad,
            y + in_pad,
            size - 2.0 * in_pad,
            max(2.0, cut - in_pad * 0.7),
        )
        NSColor.colorWithSRGBRed_green_blue_alpha_(1.0, 0.92, 0.76, 0.18).setStroke()
        inner_oct.setLineWidth_(0.65)
        inner_oct.stroke()

        # 4 cardinal cyber-medallion energy nodes on the rim
        NSColor.colorWithSRGBRed_green_blue_alpha_(1.0, 0.88, 0.55, 0.85).setFill()
        for nx, ny, nw, nh in (
            (cx - 3.5, y - 0.7, 7.0, 1.6),
            (cx - 3.5, y + size - 0.9, 7.0, 1.6),
            (x - 0.7, cy - 3.5, 1.6, 7.0),
            (x + size - 0.9, cy - 3.5, 1.6, 7.0),
        ):
            NSBezierPath.fillRect_(NSMakeRect(nx, ny, nw, nh))

        # 3. Illuminated Holo-Pedestal inside the medallion base
        ped_w = size * 0.64
        ped_h = 4.2
        ped_x = cx - ped_w * 0.5
        ped_y = y + size - 9.2
        NSColor.colorWithSRGBRed_green_blue_alpha_(
            glow_rgb[0] / 255.0, glow_rgb[1] / 255.0, glow_rgb[2] / 255.0, 0.30
        ).setFill()
        NSBezierPath.bezierPathWithOvalInRect_(NSMakeRect(ped_x, ped_y, ped_w, ped_h)).fill()
        NSColor.colorWithSRGBRed_green_blue_alpha_(
            rim_rgb[0] / 255.0, rim_rgb[1] / 255.0, rim_rgb[2] / 255.0, 0.62
        ).setFill()
        NSBezierPath.bezierPathWithOvalInRect_(
            NSMakeRect(ped_x + ped_w * 0.18, ped_y + 0.9, ped_w * 0.64, ped_h * 0.52)
        ).fill()

        # 4. Pixel-HD Evolved Companion + Crowned Cyber-Core inside the shield
        grid = stage.sprite
        rows = len(grid)
        cols = len(grid[0]) if rows else 14
        sp_pad = 5.2
        cell = (size - 2.0 * sp_pad) / float(max(rows, cols))
        ox = x + sp_pad
        oy = y + sp_pad + 0.8

        body_bob_y = (cell * 0.38) if (animate and frame in (1, 2)) else 0.0
        spark_bob_y = (-cell * 0.32) if (animate and frame % 2 == 1) else 0.0
        blink_frame = animate and (frame == 3)

        if "shiny_core" in eq:
            b_r, b_g, b_b = (245, 196, 48)
            a_r, a_g, a_b = (224, 242, 254)
            c_r, c_g, c_b = (192, 132, 252)
            s_r, s_g, s_b = (56, 189, 248)
            o_rgb = (54, 46, 82)
        else:
            b_r, b_g, b_b = stage.body_rgb
            a_r, a_g, a_b = stage.accent_rgb
            c_r, c_g, c_b = stage.crest_rgb
            s_r, s_g, s_b = stage.spark_rgb
            o_rgb = (40, 44, 66)
            if mood_key == "overdrive":
                s_r, s_g, s_b = (255, 110, 48)
            elif mood_key == "wall_guard":
                s_r, s_g, s_b = (251, 191, 36)

        palette = {
            "O": (o_rgb[0], o_rgb[1], o_rgb[2], 1.0),
            "B": (b_r, b_g, b_b, 1.0),
            "A": (a_r, a_g, a_b, 1.0),
            "C": (c_r, c_g, c_b, 1.0),
            "E": (255, 255, 255, 1.0),
            "S": (s_r, s_g, s_b, 0.96),
        }

        for r_idx, row_str in enumerate(grid):
            row_bob = body_bob_y if r_idx < (rows - 2) else 0.0
            prev_row = grid[r_idx - 1] if r_idx > 0 else ""
            for c_idx, ch in enumerate(row_str):
                rgba = palette.get(ch)
                if rgba is None:
                    continue
                cr, cg, cb_val, alpha = rgba
                py_off = spark_bob_y if ch == "S" else row_bob
                if ch == "E" and blink_frame and "deal_shades" not in eq:
                    cr, cg, cb_val = b_r, b_g, b_b
                NSColor.colorWithSRGBRed_green_blue_alpha_(
                    cr / 255.0, cg / 255.0, cb_val / 255.0, alpha
                ).setFill()
                px = ox + c_idx * cell
                py = oy + r_idx * cell + py_off
                NSBezierPath.fillRect_(NSMakeRect(px, py, cell + 0.25, cell + 0.25))
                if ch in ("B", "C", "A") and (not prev_row or prev_row[c_idx] != ch):
                    NSColor.colorWithSRGBRed_green_blue_alpha_(1.0, 1.0, 1.0, 0.25).setFill()
                    NSBezierPath.fillRect_(NSMakeRect(px, py, cell + 0.2, max(0.65, cell * 0.28)))
                if ch == "E" and "deal_shades" in eq:
                    NSColor.colorWithSRGBRed_green_blue_alpha_(6 / 255.0, 182 / 255.0, 212 / 255.0, 1.0).setFill()
                    NSBezierPath.fillRect_(NSMakeRect(px - cell * 0.2, py, cell * 1.4, cell + 0.25))

        # Sovereign Crown headgear (equipped or subtle golden royal crest on high-tier stages)
        if "sovereign_crown" in eq or stage.stage >= 6:
            crown_px = (
                (5, 0, (254, 240, 138)),
                (7, 0, (255, 214, 70)),
                (9, 0, (254, 240, 138)),
                (5, 1, (245, 158, 11)),
                (6, 1, (250, 204, 21)),
                (7, 1, (56, 189, 248) if "shiny_core" not in eq else (244, 63, 94)),
                (8, 1, (250, 204, 21)),
                (9, 1, (245, 158, 11)),
            )
            for cc, cr_y, (rr, gg, bb) in crown_px:
                NSColor.colorWithSRGBRed_green_blue_alpha_(rr / 255.0, gg / 255.0, bb / 255.0, 1.0).setFill()
                NSBezierPath.fillRect_(
                    NSMakeRect(ox + cc * cell, oy + cr_y * cell + body_bob_y, cell + 0.22, cell + 0.22)
                )

        # Plasma Blade if equipped
        if "plasma_blade" in eq:
            for bc, br, (rr, gg, bb) in (
                (13, 3, (34, 211, 238)),
                (13, 4, (56, 189, 248)),
                (13, 5, (232, 121, 249)),
                (12, 6, (250, 204, 21)),
                (13, 6, (250, 204, 21)),
            ):
                NSColor.colorWithSRGBRed_green_blue_alpha_(rr / 255.0, gg / 255.0, bb / 255.0, 1.0).setFill()
                NSBezierPath.fillRect_(
                    NSMakeRect(ox + bc * cell, oy + br * cell + body_bob_y * 0.6, cell + 0.22, cell + 0.22)
                )

        # 5. Floating Sparkles (`✦`) on top-left and top-right of the medallion
        NSColor.colorWithSRGBRed_green_blue_alpha_(1.0, 0.84, 0.40, 0.92).setFill()
        _draw_sparkle_star(NSBezierPath, NSMakePoint, x + 3.0, y + 4.5, 3.4)
        NSColor.colorWithSRGBRed_green_blue_alpha_(1.0, 0.56, 0.28, 0.85).setFill()
        _draw_sparkle_star(NSBezierPath, NSMakePoint, x + size - 3.5, y + 6.5, 2.6)

        # 6. Floating Mini Cyber-Controller Badge on bottom-right corner
        bx, by, bw, bh = x + size - 16.5, y + size - 11.5, 17.5, 11.5
        badge_bp = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
            NSMakeRect(bx, by, bw, bh), 4.2, 4.2
        )
        NSColor.colorWithSRGBRed_green_blue_alpha_(0.08, 0.10, 0.18, 0.96).setFill()
        badge_bp.fill()
        NSColor.colorWithSRGBRed_green_blue_alpha_(
            rim_rgb[0] / 255.0, rim_rgb[1] / 255.0, rim_rgb[2] / 255.0, 0.92
        ).setStroke()
        badge_bp.setLineWidth_(1.0)
        badge_bp.stroke()

        # Mini D-Pad cross on left side of controller badge
        NSColor.colorWithSRGBRed_green_blue_alpha_(1.0, 0.78, 0.35, 0.95).setFill()
        NSBezierPath.fillRect_(NSMakeRect(bx + 3.2, by + 5.0, 4.6, 1.5))
        NSBezierPath.fillRect_(NSMakeRect(bx + 4.75, by + 3.45, 1.5, 4.6))

        # Mini A/B arcade action buttons on right side of controller badge
        NSColor.colorWithSRGBRed_green_blue_alpha_(1.0, 0.42, 0.24, 0.98).setFill()
        NSBezierPath.bezierPathWithOvalInRect_(NSMakeRect(bx + 10.2, by + 5.6, 2.3, 2.3)).fill()
        NSColor.colorWithSRGBRed_green_blue_alpha_(0.29, 0.95, 0.78, 0.98).setFill()
        NSBezierPath.bezierPathWithOvalInRect_(NSMakeRect(bx + 12.8, by + 3.5, 2.3, 2.3)).fill()
    finally:
        NSGraphicsContext.restoreGraphicsState()


def draw_glass_tile(
    pen: Any,
    x: float,
    y: float,
    w: float,
    h: float,
    r: float,
    fill: str,
    edge: str,
    *,
    rule: str | None = None,
    stroke_width: float = 0.75,
) -> None:
    """Draw a CleanMyMac-style soft frosted glass tile over the deep indigo-violet canvas."""
    del rule
    if isinstance(pen, _Measure) or w <= 0 or h <= 0:
        return
    pen.rrect(x, y, w, h, r, fill, stroke=edge, stroke_width=stroke_width)


class _Card:
    """One rounded Liquid Glass card spread over consecutive blocks ("parts")."""

    def __init__(self, fill: str, edge: str, rule: str | None = None) -> None:
        self.fill, self.edge, self.rule = fill, edge, rule
        self.parts: list[tuple[float, Callable[[Any, float], None], dict[str, Any]]] = []

    def add(self, draw: Callable[[Any, float], float], **block_kw: Any) -> None:
        block_kw.setdefault("no_hover_bg", True)
        height = float(round(draw(_Measure(), 0.0)))
        self.parts.append((height, draw, block_kw))

    def blocks(self, gap_before: float, gap_after: float) -> list[Block]:
        card_h = sum(h for h, _, _ in self.parts)
        out: list[Block] = []
        off = 0.0
        last = len(self.parts) - 1
        for i, (h, draw, kw) in enumerate(self.parts):
            lead = gap_before if i == 0 else 0.0
            trail = gap_after if i == last else 0.0
            kw_clean = dict(kw)
            bref = kw_clean.pop("block_ref", None)
            blk = Block(lead + h + trail, self._painter(draw, lead - off, lead, h, card_h, kw_clean), **kw_clean)
            if isinstance(bref, list):
                bref.append(blk)
            out.append(blk)
            off += h
        return out


    def _painter(
        self,
        draw: Callable[[Any, float], float],
        card_y: float,
        lead: float,
        h: float,
        card_h: float,
        kw: dict[str, Any],
    ) -> Callable[[Pen, float, float], None]:
        base_fill, base_edge, base_rule = self.fill, self.edge, self.rule
        inset = kw.get("hl_inset", ROW_HL["hl_inset"])
        vinset = kw.get("hl_vinset", ROW_HL["hl_vinset"])
        radius = kw.get("hl_radius", ROW_HL["hl_radius"])

        def paint(pen: Pen, w: float, bh: float) -> None:
            _draw_cmm_backdrop(pen, w, bh)
            fill, edge, rule = _card_surface_roles(base_fill, base_edge, base_rule)

            def surface() -> None:
                draw_glass_tile(pen, CARD_X, card_y, w - 2 * CARD_X, card_h, CARD_R, fill, edge, rule=rule)

            _clip_to(w, bh, surface)
            if pen.hl:
                pen.rrect(inset, lead + vinset, w - 2 * inset, h - 2 * vinset, radius, "hl")
            draw(pen, lead)

        return paint


# ------------------------------------------------ CleanMyMac Header ---


def _companion_card(
    snapshot: Any,
    companion: CompanionState,
    actions: ThemeActions,
    *,
    auto_slim: bool = False,
) -> _Card:
    """Minimalist Luxury RPG Hero Header with Slim Hero toggle, Cache Mastery badge, and Belkins Game Emblem."""
    register_role("belkins_rpg_gold", (142, 76, 0), (255, 184, 77), hover=_WHITE)
    open_dash = getattr(actions, "open_dashboard", None)
    dash_enabled = bool(snapshot.settings.get("dashboard_enabled", True))
    act = open_dash if (callable(open_dash) and dash_enabled) else None
    slim_mode = bool(auto_slim or _slim_hero_on(snapshot))
    animate_enabled = bool(
        _LIVE_SETTINGS.get("belkins_animations_enabled", snapshot.settings.get("belkins_animations_enabled", True))
    )
    hero_blk: Block | None = None
    live_n = sum(1 for _s in (getattr(snapshot, "sessions", ()) or ()))

    def _toggle_slim() -> None:
        global _LAST_CFG_NOTE
        cur = _slim_hero_on(snapshot)
        nxt = not cur
        _LIVE_SETTINGS["belkins_slim_hero"] = nxt
        _LAST_CFG_NOTE = "Hero: Slim ✓" if nxt else "Hero: Full ✓"
        if callable(getattr(actions, "set_setting", None)):
            actions.set_setting("belkins_slim_hero", nxt)

    def paint_slim_header(pen: Pen, w: float, bh: float) -> None:
        _draw_cmm_backdrop(pen, w, bh, top_glow=False)
        live = companion_from_snapshot(snapshot)
        lay = _slim_header_layout(pen, live, live_n)
        b = lay["b"]
        pen.text(lay["name"], lay["name_x"], b, 13.0, "bold", "label", rounded=True, maxw=lay["name_w"])
        lv_x0, _lv_x1 = lay["lv"]
        pen.pill(lay["lv_s"], lv_x0, b - 0.5, F["tag"][0], role="belkins_gold_text", bg="belkins_gold_pill", weight="semibold")
        co_x0, _co_x1 = lay["coins"]
        pen.pill(lay["coins_s"], co_x0, b - 0.5, F["tag"][0], role="belkins_purple_text", bg="belkins_purple_pill", weight="semibold")
        tg_x0, _tg_x1 = lay["toggle"]
        pen.pill(lay["toggle_s"], tg_x0, b - 0.5, F["tag"][0], role="belkins_cmm_sub", bg="belkins_plan_pill", weight="semibold")
        if lay["live_s"]:
            text(pen, lay["live_s"], "caption_med", "belkins_cmm_sub", tg_x0 - 7.0, b - 0.5, right=True)

    def paint_header(pen: Pen, w: float, bh: float) -> None:
        _draw_cmm_backdrop(pen, w, bh, top_glow=True)
        live = companion_from_snapshot(snapshot)
        coins_live = live.coins_available
        eq = set(live.equipped_items or ())
        animate = bool(
            _LIVE_SETTINGS.get("belkins_animations_enabled", snapshot.settings.get("belkins_animations_enabled", True))
        )

        lx = 18.0
        max_left_w = w - 88.0

        # Line 1 (17.5pt Bold): `Belkins Prime` + `Lv.89` in RPG Gold
        b1 = 25.0
        lv_role = "belkins_flame_rule" if live.mood_key == "overdrive" else "belkins_rpg_gold"
        w_name = pen.text(f"{live.stage.name}  ", lx, b1, 17.5, "bold", "label", rounded=True)
        w_lv = pen.text(f"Lv.{live.level}", lx + w_name, b1, 17.5, "bold", lv_role, rounded=True)
        if live.cache_mastery_active and (lx + w_name + w_lv + 48.0 <= w - 72.0):
            pen.pill(
                "⚡+15%",
                lx + w_name + w_lv + 7.0,
                b1 - 1.5,
                F["tag"][0],
                role="good_text",
                bg="belkins_good_pill",
                weight="semibold",
            )

        # Line 2 (11.5pt Minimalist Subtitle): `Apex Sovereign  ·  ✦ 12.7K`
        b2 = 42.5
        sub_line = f"{live.stage.title}   ·   ✦ {_fmt_compact_coins(coins_live)}"
        pen.text(sub_line, lx, b2, 11.5, "regular", "belkins_cmm_sub", maxw=max_left_w)

        # Line 3 (y = 55pt): Uninterrupted, sculptural 4.0pt XP bar in clean open space + subtle `▴` slim button
        bar_y = 55.5
        bar_w = 178.0
        xp_pct = max(4.0, min(100.0, float(live.xp_fraction) * 100.0))
        if "solar_pad" in eq or "shiny_core" in eq:
            xp_role = "belkins_xp_solar"
        elif "emerald_pad" in eq:
            xp_role = "belkins_xp_emerald"
        elif "nebula_pad" in eq:
            xp_role = "belkins_xp_nebula"
        else:
            xp_role = "belkins_xp_fill"

        luxury_bar(pen, lx, bar_y, bar_w, xp_pct, "ok", h=4.0, fill_override=xp_role)
        # A real control, not a faint glyph: the pill collapses the hero back to the 34 pt header.
        pen.pill("▴", lx + bar_w + 8.0, bar_y + 4.0, F["tag"][0], role="belkins_cmm_sub", bg="belkins_plan_pill", weight="semibold")

        # Top-right glowing Belkins Cyber-RPG Mascot Emblem (x = w - 64, y = 11, size = 46)
        _draw_game_hero_emblem(
            pen,
            live.stage,
            w - 64.0,
            11.0,
            46.0,
            live.equipped_items,
            animate,
            mood_key=live.mood_key,
        )

    def on_hero_click_x(click_x: float) -> None:
        is_slim = bool(auto_slim or _slim_hero_on(snapshot))
        if is_slim:
            lay = _slim_header_layout(_Measure(), companion_from_snapshot(snapshot), live_n)
            target = _slim_header_hit(lay, float(click_x))
            if target in ("dex", "shop"):
                if hero_blk is not None:
                    hero_blk.keep_open = True
                set_rpg_view("evo" if target == "dex" else "vault")
                return
            if target == "toggle":
                if hero_blk is not None:
                    # Structural height change (34pt <-> 68pt): close tracking cleanly before rebuild.
                    hero_blk.keep_open = False
                _toggle_slim()
                return
        elif 196.0 <= click_x <= 224.0:
            if hero_blk is not None:
                hero_blk.keep_open = False
            _toggle_slim()
            return
        elif click_x >= W - 70.0:
            # The mascot emblem opens Evo, the companion's own view.
            if hero_blk is not None:
                hero_blk.keep_open = True
            set_rpg_view("evo")
            return
        if hero_blk is not None:
            hero_blk.keep_open = False
        if callable(act):
            act()

    tip_lines = [
        f"Belkins Companion: {companion.stage.name} (Lv.{companion.level} · {companion.stage.title})",
        f"Passive: {companion.stage.passive} · ATK: {companion.boss.player_atk} · Crit: {companion.boss.player_crit_pct}%",
        f"Mood: {companion.mood_label} · XP: {companion.xp_total:,} (+{companion.xp_today:,} today)",
        f"Trophies: {companion.unlocked_badges_count}/{len(companion.badges)} · Streak: {max(1, companion.streak_days)}d · Bosses Slain: {companion.boss.bosses_slain}",
    ]
    if companion.cache_mastery_active:
        tip_lines.append(f"Prompt-Cache Mastery Active ({companion.cache_hit_pct:.1f}% hit ≥ 85%): +15% XP & Coin Bonus!")
    tip_lines.append("Click Lv for Evo, ✦ coins for the Vault, ▾/▴ to toggle the full hero; elsewhere opens the Command Center")
    tip = "\n".join(tip_lines)

    class _HeaderWrap:
        def blocks(self, _before: float, _after: float) -> list[Block]:
            nonlocal hero_blk
            hero_blk = Block(
                34.0 if slim_mode else 68.0,
                paint_slim_header if slim_mode else paint_header,
                key="belkins-companion-hero",
                tooltip=tip,
                ax=tip.replace("\n", ". "),
                action=act or _toggle_slim,
                on_click_x=on_hero_click_x,
                keep_open=False,
                no_hover_bg=True,
                animated=(animate_enabled and not slim_mode),
            )
            return [hero_blk]

    return _HeaderWrap()  # type: ignore[return-value]


def _slim_header_layout(pen: Any, live: Any, live_n: int) -> dict[str, Any]:
    """Geometry of the 34 pt command header, shared by its painter and its click map.

    ``Chronoflare [Lv.75] [✦ 10.5K]          6 live [▾]``: the name gives way first, the
    pills never move off their measured spans, so a click lands where the eye saw it.
    """
    b = 22.0
    lx = 18.0
    lv_s = f"Lv.{live.level}"
    coins_s = f"✦ {_fmt_compact_coins(live.coins_available)}"
    toggle_s = "▾"
    tg_w = _pill_w(pen, toggle_s)
    tg_x0 = X1 - tg_w
    live_s = f"{live_n} live" if live_n > 0 else ""
    live_w = (text_w(pen, live_s, "caption_med") + 7.0) if live_s else 0.0
    lv_w = _pill_w(pen, lv_s)
    co_w = _pill_w(pen, coins_s)
    name = str(live.stage.name)
    right_limit = tg_x0 - live_w - 8.0
    name_w = max(40.0, right_limit - lx - lv_w - co_w - 12.0)
    drawn_w = min(pen.width(name, 13.0, "bold", rounded=True), name_w)
    lv_x0 = lx + drawn_w + 6.0
    co_x0 = lv_x0 + lv_w + 5.0
    return {
        "b": b,
        "name": name,
        "name_x": lx,
        "name_w": name_w,
        "lv_s": lv_s,
        "lv": (lv_x0, lv_x0 + lv_w),
        "coins_s": coins_s,
        "coins": (co_x0, co_x0 + co_w),
        "toggle_s": toggle_s,
        "toggle": (tg_x0, tg_x0 + tg_w),
        "live_s": live_s,
    }


def _slim_header_hit(lay: dict[str, Any], click_x: float) -> str:
    """``dex`` / ``shop`` / ``toggle`` for a click on a header pill (4 pt of finger slack), else ``""``."""
    for target, key in (("dex", "lv"), ("shop", "coins"), ("toggle", "toggle")):
        x0, x1 = lay[key]
        if x0 - 4.0 <= click_x <= x1 + (12.0 if target == "toggle" else 2.0):
            return target
    return ""


# --------------------------------------------------------- Specs & Cards ---


def _short_state(note: str, kind: str) -> tuple[str, str]:
    clean = _rebrand_bswap(note)
    head, _, tail = clean.partition(" — ")
    if kind == "fetch-failing":
        code = re.search(r"HTTP (\d{3})", clean)
        days = re.search(r"for (\d+ days?)", clean)
        state = f"HTTP {code.group(1)}" if code else "usage refused"
        if days:
            state += f" for {days.group(1)}"
        polls = re.search(r"(\d[\d,]*) failed polls", clean)
        return state, (f"{polls.group(1)} failed polls" if polls else "")
    cause = tail.split(";")[0].strip() if tail else ""
    return head.strip(), cause


def _short_action(note: str, kind: str) -> list[tuple]:
    clean = _rebrand_bswap(note)
    cmds = re.findall(r"`([^`]+)`", clean) or re.findall(r"run: (bswap [a-z]+(?: \d+)?)", clean)
    if kind == "fetch-failing":
        segs: list[tuple] = [("Log in again, then ", "secondary", "secondary")]
        if cmds:
            segs.append((cmds[0], "code", "secondary", "code"))
        rm = next((c for c in cmds if c.startswith("bswap remove")), None)
        if rm:
            segs += [("  or stop: ", "secondary", "secondary"), (rm, "code", "secondary", "code")]
        return segs
    if "re-login" in (kind + clean).lower():
        segs = [("Log in with Claude Code, then ", "secondary", "secondary")]
        if cmds:
            segs.append((cmds[-1], "code", "secondary", "code"))
        return segs
    return [(clean.split(" — ")[-1][:80], "secondary", "secondary")]


def _attention_spec(A: Any, snap: Any, actions: ThemeActions) -> dict[str, Any] | None:
    items = []
    by_slot = {r.slot: r for r in snap.accounts}
    claude_relogin_fn = getattr(actions, "claude_relogin", None)
    for vendor, ref in A.needs_attention_rows(snap):
        if vendor == "claude":
            row = by_slot.get(ref)
            raw_note = snap.account_notes.get(ref, "")
            note = _rebrand_bswap(raw_note)
            kind = snap.account_note_kinds.get(ref, "")
            state, cause = _short_state(note, kind)
            age = (
                f"{A._age_label(row.usage_age_seconds)} ago"
                if row and row.usage_age_seconds is not None
                else ""
            )
            name = A._display_name(row) if row else f"slot {ref}"
            tip_text = f"{name} (slot {ref}) · {note}"
            slot_chip = f"bswap login {ref}"
            if callable(claude_relogin_fn):
                slot_action: Callable[[], Any] | None = lambda s=ref, fn=claude_relogin_fn: fn(s)
            else:
                slot_action = lambda cmd=slot_chip: _copy_cmd_to_pasteboard(cmd)
            items.append(
                {
                    "key": f"belkins-attn-claude-{ref}",
                    "slot": ref,
                    "name": name,
                    "provider": "Claude",
                    "state": state,
                    "state_role": "warn_text",
                    "cause": cause,
                    "age": age,
                    "chip": slot_chip,
                    "action_segs": _short_action(note, kind),
                    "action": slot_action,
                    "tip": tip_text,
                }
            )
        else:
            row = ref
            act = actions.codex_login_for(row)
            login = getattr(A, "_codex_login", None)
            detail = _rebrand_bswap(login.relogin_detail(row)) if login is not None else ""
            if act is not None:
                segs = [("Log in again…", "secondary_med", "belkins_flame_text")]
            else:
                segs = [(detail, "secondary", "secondary")] if detail else []
            items.append(
                {
                    "key": f"belkins-attn-codex-{row.slot}",
                    "slot": row.slot,
                    "name": A._quota_alias(row),
                    "provider": "Codex",
                    "state": row.attention_note,
                    "state_role": "crit_text" if row.attention_kind == "crit" else "warn_text",
                    "cause": detail,
                    "age": f"{A._age_label(row.usage_age_seconds)} ago" if row.usage_age_seconds else "",
                    "chip": "Log in again" if act is not None else "Re-login",
                    "action_segs": segs,
                    "action": act,
                    "tip": "\n".join(
                        x for x in (f"Codex {A._quota_head(row)} · {row.attention_note}", detail) if x
                    ),
                }
            )
    extras = [_rebrand_bswap(e) for e in actions.attention_extras if e]
    if not items and not extras:
        return None
    return {"items": items, "extras": extras}


def _claude_bars(A: Any, row: Any, now: float) -> list[tuple[str, float, str, bool]]:
    dead = set(row.expired_windows or ())
    out = []
    for label, key, pct, raw in (
        ("5h", "five_hour", row.five_hour_pct, row.five_hour_resets_at),
        ("7d", "seven_day", row.seven_day_pct, row.seven_day_resets_at),
    ):
        if pct is not None:
            out.append((label, pct, A._reset_mark_text(raw, now), key in dead))
    for name, pct in row.scoped_windows:
        if pct is not None:
            raw = next((r for n, r in row.scoped_resets_at if n == name), None)
            out.append((name, pct, A._reset_mark_text(raw, now), name in dead))
    return out



_FABLE_ETA_TOOLTIP_MAX_MIN = 240.0
_FABLE_ETA_CAPTION_MAX_MIN = 45.0
_SAFE_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


def _valid_fable_eta(snap: Any, *, max_minutes: float = _FABLE_ETA_TOOLTIP_MAX_MIN) -> float | None:
    raw = getattr(snap, "fable_burn_eta_minutes", None)
    if raw is None or isinstance(raw, bool):
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(val) or val <= 0.0 or val > max_minutes:
        return None
    return val


def _valid_fable_rate(snap: Any) -> float | None:
    raw = getattr(snap, "fable_burn_rate_pct_per_min", None)
    if raw is None or isinstance(raw, bool):
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(val) or val <= 0.0:
        return None
    return val


def _fmt_burn_eta(eta_min: float) -> str:
    mins = max(1, int(round(eta_min)))
    if mins < 60:
        return f"~{mins}m to wall"
    hrs, rem = divmod(mins, 60)
    return f"~{hrs}h {rem}m to wall" if rem else f"~{hrs}h to wall"


def _concise_reset_clock(
    A: Any,
    row: Any,
    window_label: str,
    reset_mark: str,
    now: float,
) -> str:
    """Compact reset countdown/clock (e.g. ``↺ 3h``, ``↺ 4d``, ``↺ Mon``, ``↺ 13:00``)."""
    epoch: float | None = None
    vendor = str(getattr(row, "vendor", "claude") or "claude")
    raw_reset: Any = None
    if vendor == "claude":
        if window_label:
            raw_reset = A._window_reset(row, window_label)
        if not raw_reset:
            raw_reset = A._primary_reset(row)
    else:
        raw_reset = getattr(row, "seven_day_resets_at", None) or A._primary_reset(row)
        soonest = getattr(row, "soonest_reset_at", None)
        if isinstance(soonest, (int, float)) and not isinstance(soonest, bool):
            epoch = float(soonest)
    if epoch is None and raw_reset:
        try:
            from .. import resets as _resets_mod

            parser = getattr(_resets_mod, "parse_reset_epoch", None)
            if callable(parser):
                epoch = parser(raw_reset, now=now)
        except Exception:
            epoch = None
        if epoch is None and isinstance(raw_reset, str):
            try:
                epoch = A._reset_clock_epoch(raw_reset, now)
            except Exception:
                epoch = None
    if epoch is not None and math.isfinite(epoch):
        secs = epoch - float(now)
        if secs > 0.0:
            if secs < 60.0:
                return "↺ <1m"
            if secs < 3_600.0:
                mins = max(1, int(round(secs / 60.0)))
                return "↺ 1h" if mins >= 60 else f"↺ {mins}m"
            if secs < 86_400.0:
                hrs = max(1, int(round(secs / 3_600.0)))
                return "↺ 1d" if hrs >= 24 else f"↺ {hrs}h"
            days = max(1, int(round(secs / 86_400.0)))
            return f"↺ {days}d"
    return _short_reset_mark(reset_mark or "", ultra_short=True)


def _fleet_reset_radar(A: Any, snapshot: Any, now: float) -> Any | None:
    """Lazily build ``FleetResetRadar`` via ``cc_usage_widget.resets`` (safe fallback when absent)."""
    try:
        from .. import resets as _resets_mod
    except Exception:
        return None
    builder = getattr(_resets_mod, "build_fleet_reset_radar", None)
    if not callable(builder):
        return None
    try:
        visible_quota = A._visible_quota_rows_of(snapshot)
        radar_kwargs: dict[str, Any] = {
            "account_notes": getattr(snapshot, "account_notes", None),
            "now": now,
            "fable_guard": bool(snapshot.settings.get("belkins_fable_guard", True)),
        }
        try:
            sig = inspect.signature(builder)
            if "antigravity" in sig.parameters or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            ):
                radar_kwargs["antigravity"] = getattr(snapshot, "antigravity", None)
        except (TypeError, ValueError):
            pass
        return builder(
            getattr(snapshot, "accounts", ()) or (),
            visible_quota,
            **radar_kwargs,
        )
    except Exception:
        return None


def _format_relogin_in(login_expires_at: Any, now: float) -> str:
    """Subtle Claude login expiry countdown when within 7 days (``0 < exp - now <= 7d``)."""
    if login_expires_at is None or isinstance(login_expires_at, bool):
        return ""
    try:
        exp = float(login_expires_at)
    except (TypeError, ValueError):
        return ""
    if not math.isfinite(exp):
        return ""
    secs = exp - float(now)
    if secs <= 0.0 or secs > 7.0 * 86_400.0:
        return ""
    if secs >= 86_400.0:
        days = max(1, int(secs // 86_400.0))
        return f"re-login in {days}d"
    hrs = max(1, int(math.ceil(secs / 3_600.0)))
    return f"re-login in {hrs}h"


def _claude_tip(
    A: Any,
    row: Any,
    now: float,
    note: str = "",
    accounts: tuple = (),
    *,
    fable_eta_min: float | None = None,
    fable_rate_ppm: float | None = None,
) -> str:
    parts = [f"{A._display_name(row)} · slot #{row.slot} · {row.email}"]
    plan = " · ".join(
        x
        for x in (
            A._claude_plan_text(accounts, row),
            row.org_name,
            A._same_login_note(accounts, row),
        )
        if x
    )
    if plan:
        parts.append(plan)
    if note:
        parts.append(_rebrand_bswap(note))
    else:
        matched_fable_bar = False
        for label, pct, mark, expired in _claude_bars(A, row, now):
            eta_suffix = ""
            if (
                not expired
                and fable_eta_min is not None
                and str(label).strip().lower().startswith("fable")
            ):
                matched_fable_bar = True
                eta_lbl = _fmt_burn_eta(fable_eta_min)
                if fable_rate_ppm is not None:
                    eta_suffix = f" · {fable_rate_ppm:.1f}%/min ({eta_lbl})"
                else:
                    eta_suffix = f" · {eta_lbl}"
            parts.append(
                f"{label} {format_pct(pct)}{' (window ended)' if expired else ''} {mark}{eta_suffix}".strip()
            )
        if fable_eta_min is not None and not matched_fable_bar:
            eta_lbl = _fmt_burn_eta(fable_eta_min)
            if fable_rate_ppm is not None:
                parts.append(f"Fable burn: {fable_rate_ppm:.1f}%/min ({eta_lbl})")
            else:
                parts.append(f"Fable burn: {eta_lbl}")
    if row.usage_is_stale:
        parts.append(f"reading {A._age_label(row.usage_age_seconds)} old")
    prio = int(getattr(row, "priority", 0) or 0)
    if prio > 0:
        parts.append(f"priority tier P{prio}")
    if bool(getattr(row, "plan_expired", False)):
        parts.append("subscription lapsed (expired)")
    relogin_in = _format_relogin_in(getattr(row, "login_expires_at", None), now)
    if relogin_in:
        parts.append(f"OAuth login expires soon ({relogin_in})")
    if row.disabled:
        parts.append("disabled (bswap disable): never auto-selected, still polled")
    parts.append("active login" if row.is_active else f"click to switch (bswap {row.slot})")
    return "\n".join(parts)


def _nice_plan_label(raw_plan: str | None, fallback: str = "") -> str:
    raw = str(raw_plan or "").strip()
    low = raw.lower().replace("_", "").replace("-", "").replace(" ", "")
    mapped = {
        "promax": "Pro Max",
        "max20x": "Max 20x",
        "max5x": "Max 5x",
        "pro": "Pro",
        "plus": "Plus",
        "max": "Max",
        "team": "Team",
        "business": "Business",
        "enterprise": "Enterprise",
        "free": "Free",
    }.get(low)
    return mapped or (fallback.replace("_", " ") if fallback else "") or raw.replace("_", " ")


def _claude_fallback_active(A: Any, snap: Any) -> bool:
    """Scoped ``5h/7d`` fallback: Fable is exhausted fleet-wide, so Claude runs on 5h/7d headroom.

    Only the engine decides it (``UiSnapshot.scoped_fallback_models`` names Fable, filled on the
    worker every pass from ``accounts.scoped_fallback_models()``), read through the app's own
    :func:`app._fable_fallback_active` so the panel and the title cannot disagree. The numbers alone
    never say it: the engine also weighs ``autoswitch.model``, quarantine, notes and a non-active
    seat's room, so a panel guess could show a fallback the engine is not in.
    """
    return bool(A._fable_fallback_active(snap))


def _short_alias(alias: str, max_chars: int = 13) -> str:
    """A display alias that never needs an ellipsis: ``alexandra.morales`` -> ``a.morales``,
    ``dev.christina.k`` -> ``dev.christina``; the full alias stays in the tooltip."""
    s = str(alias or "").strip()
    if "@" in s:
        s = s.split("@", 1)[0]
    if len(s) <= max_chars:
        return s
    parts = [p for p in re.split(r"[._\-]", s) if p]
    seps = re.findall(r"[._\-]", s)
    sep = seps[0] if seps else "."
    while len(parts) > 1 and len(parts[-1]) <= 2:
        parts.pop()
        cand = sep.join(parts)
        if len(cand) <= max_chars:
            return cand
    if len(parts) >= 2:
        cand = f"{parts[0][0]}{sep}{parts[-1]}"
        if len(cand) <= max_chars:
            return cand
        if len(parts[0]) <= max_chars:
            return parts[0]
    return s[:max_chars]


def _claude_spec(A: Any, R: Any, snap: Any, now: float, actions: ThemeActions) -> dict[str, Any] | None:
    if not snap.accounts:
        return None
    fallback = _claude_fallback_active(A, snap)
    # Scoped 5h/7d fallback (Fable exhausted fleet-wide): Claude still answers on every seat whose
    # 5h/7d windows have room, so the honest binding is max(5h, 7d) - never the dead Fable window.
    models = () if fallback else tuple(snap.autoswitch_models or ())
    notes = snap.account_notes
    active = snap.active or next((r for r in snap.accounts if getattr(r, "is_active", False)), None)
    room = A._claude_room(snap)  # counts the 5h/7d room itself while the engine is in fallback
    right = []
    if room:
        right.append(f"{room[0]}/{room[1]} room")
    if snap.autoswitch_enabled:
        right.append("AUTO")
    if snap.settings.get("scoped_fleet_line_enabled", True):
        scoped = dict.fromkeys(n for r in snap.accounts for n, _ in r.scoped_windows)
        right += [
            h
            for h in (
                A._scoped_fleet_heading(snap.accounts, name=n, now=now, notes=notes) for n in scoped
            )
            if h
        ]
    hero = None
    accounts = tuple(snap.accounts)
    if active is not None:
        note = _rebrand_bswap(notes.get(active.slot, ""))
        binding = None if note else A._binding_window(active, models)
        captions = []
        if active.usage_is_stale and not note:
            captions.append((f"reading {A._age_label(active.usage_age_seconds)} old", "dim"))
        spend = A._spend_of(active)
        if spend:
            used, limit, cur = spend
            sp = A._spend_pct(active)
            captions.append(
                (
                    f"extra usage {A._money(used, cur)} of {A._money(limit, cur)}",
                    R.severity(sp) if sp else "dim",
                )
            )
        fable_eta = None if note else _valid_fable_eta(snap, max_minutes=_FABLE_ETA_TOOLTIP_MAX_MIN)
        fable_rate = None if note else _valid_fable_rate(snap)
        burn_eta_caption = ""
        if fable_eta is not None and fable_eta <= _FABLE_ETA_CAPTION_MAX_MIN:
            burn_eta_caption = _fmt_burn_eta(fable_eta)
            cap_text = (
                f"Fable {burn_eta_caption} ({fable_rate:.1f}%/min)"
                if fable_rate is not None
                else f"Fable {burn_eta_caption}"
            )
            captions.append((cap_text, "warn"))
        raw_plan = A._claude_plan_text(accounts, active) or A.plan_label(active.plan_type)
        if binding and fallback:
            big_sev = "crit" if float(binding[1]) >= 100.0 else "warn"
        elif binding:
            big_sev = R.severity(binding[1])
        else:
            big_sev = "dim"
        meta_override: list[str] = []
        if fallback and binding and not note:
            meta_override.append(f"{binding[0]} {format_pct(binding[1])}")
            fable_pct = next(
                (p for n, p in (active.scoped_windows or ()) if p is not None and str(n).lower().startswith("fable")),
                None,
            )
            if fable_pct is not None:
                meta_override.append(f"Fable {format_pct(fable_pct)}")
        raw_held = getattr(snap, "active_stale_held_followers", 0)
        held_followers = (
            raw_held
            if (isinstance(raw_held, int) and not isinstance(raw_held, bool) and raw_held > 0)
            else 0
        )
        stale_hold_caption = (
            f"Usage API 429 — holding switch for {held_followers} "
            f"{'follower' if held_followers == 1 else 'followers'}"
            if held_followers > 0
            else ""
        )
        hero_tip = _claude_tip(
            A,
            active,
            now,
            note,
            accounts,
            fable_eta_min=fable_eta,
            fable_rate_ppm=fable_rate,
        )
        if stale_hold_caption:
            hero_tip = f"{hero_tip}\n{stale_hold_caption}"
        hero = {
            "name": A._display_name(active),
            "slot": active.slot,
            "plan": _nice_plan_label(active.plan_type, raw_plan),
            "sub": active.email,
            "raw_pct": binding[1] if binding else None,
            "big": (format_pct(binding[1]), binding[0], big_sev) if binding else None,
            "fallback": bool(fallback and binding and not note),
            "free_suffix": f" ({binding[0]})" if (fallback and binding and not note) else "",
            "meta_override": meta_override,
            "status": (
                _rebrand_bswap(
                    A._account_status_note(
                        active, note, snap.account_note_kinds.get(active.slot, "")
                    )
                ),
                "warn",
            )
            if note
            else None,
            "bars": [] if note else _claude_bars(A, active, now),
            "captions": captions,
            "burn_eta_caption": burn_eta_caption,
            "stale_hold_caption": stale_hold_caption,
            "priority": int(getattr(active, "priority", 0) or 0),
            "plan_expired": bool(getattr(active, "plan_expired", False)),
            "relogin_in": _format_relogin_in(getattr(active, "login_expires_at", None), now),
            "tip": hero_tip,
            "action": None,
        }
    from .. import accounts as _accounts_mod

    targets = [r for r in A._switch_targets(snap.accounts) if r.slot not in notes]
    fable_guard = bool(snap.settings.get("belkins_fable_guard", True))
    has_fable_fleet = _accounts_mod.fleet_has_fable_accounts(snap.accounts, sentinels=notes)
    if fable_guard and has_fable_fleet:
        targets.sort(key=lambda r: (1 if _accounts_mod.row_lacks_fable_quota(r) else 0))
    nxt = next(
        (
            r
            for r in targets
            if not r.disabled
            and not (fable_guard and has_fable_fleet and _accounts_mod.row_lacks_fable_quota(r))
        ),
        None,
    )
    rows = []
    toggle_fn = getattr(actions, "toggle_slot_disabled", None)
    for r in targets:
        binding = A._binding_window(r, models)
        lacks_fable = bool(fable_guard and has_fable_fleet and _accounts_mod.row_lacks_fable_quota(r))
        caps = []
        if r is nxt:
            caps.append(("NEXT", "tag"))
        elif lacks_fable and not r.disabled:
            caps.append(("NO FABLE", "tag"))
        sub = A._subscription_caption(accounts, r)
        if sub:
            caps.append((sub, "dim"))
        if r.disabled:
            caps.append(("disabled · bswap enable", "dim"))
        if r.usage_is_stale:
            caps.append((f"{A._age_label(r.usage_age_seconds)} old", "dim"))
        if r.five_hour_pct is not None and r.seven_day_pct is not None:
            dual_win = f"5h {format_pct(r.five_hour_pct)}  ·  7d {format_pct(r.seven_day_pct)}"
        elif binding and binding[1] is not None:
            dual_win = f"{binding[0]} {format_pct(binding[1])}"
        else:
            dual_win = r.email or ""
        free_pct = (
            max(0, 100 - int(round(float(binding[1]))))
            if (binding and binding[1] is not None)
            else None
        )
        row_tip = _claude_tip(A, r, now, accounts=accounts)
        if lacks_fable:
            row_tip = (
                f"{row_tip}\nNo included Fable weekly allowance (Fable 5.2 requires usage credits) — "
                "skipped by Fable Auto-Switch. Click only if switching manually for Sonnet/Opus."
            )
        reset_mark = A._reset_mark_text(A._window_reset(r, binding[0]), now) if binding else (
            A._reset_mark_text(A._primary_reset(r), now)
        )
        reset_short = _concise_reset_clock(A, r, binding[0] if binding else "", reset_mark, now)
        rows.append(
            {
                "key": f"belkins-claude-{r.slot}",
                "slot": f"#{r.slot}",
                "slot_num": r.slot,
                "name": A._display_name(r),
                "plan": _nice_plan_label(r.plan_type, A.plan_label(r.plan_type)),
                "email": r.email or "",
                "dual_win": dual_win,
                "free_pct": free_pct,
                "disabled": bool(r.disabled),
                "no_fable": lacks_fable,
                "priority": int(getattr(r, "priority", 0) or 0),
                "plan_expired": bool(getattr(r, "plan_expired", False)),
                "relogin_in": _format_relogin_in(getattr(r, "login_expires_at", None), now),
                "is_next": bool(r is nxt),
                "needs_relogin": False,
                "label": binding[0] if binding else "",
                "pct": binding[1] if binding else None,
                "sev": R.severity(binding[1]) if binding else "dim",
                "reset": reset_mark,
                "reset_short": reset_short,
                "withheld": None,
                "captions": caps,
                "tip": row_tip,
                "action": (lambda slot=r.slot: actions.switch_to(slot)),
                "toggle_disable_action": (
                    (lambda slot=r.slot: toggle_fn(slot)) if callable(toggle_fn) else None
                ),
            }
        )

    thr = getattr(snap, "autoswitch_threshold", 85.0)
    thr_int = int(round(float(thr if thr is not None else 85.0)))
    strat_raw = str(getattr(snap, "autoswitch_strategy", _LIVE_AUTOSWITCH_STRATEGY) or "best").strip().lower()
    _strat_short = {
        "weekly-first": "Weekly",
        "consume-first": "Consume",
        "priority-consume-first": "Prio",
    }
    strat_tag = _strat_short.get(strat_raw, "")
    if strat_tag and getattr(snap, "autoswitch_enabled", False):
        right.append(f"Strategy: {strat_tag}")

    def _claude_auto_pill_lbl(t_default: int = thr_int, s_default: str = strat_raw) -> str:
        if not _LIVE_AUTOSWITCH:
            return "Auto OFF"
        pct_i = int(round(_LIVE_AUTOSWITCH_THRESHOLD or t_default))
        cur_s = str(_LIVE_AUTOSWITCH_STRATEGY or s_default or "best").strip().lower()
        tag = _strat_short.get(cur_s, "")
        return f"⚡ {tag} {pct_i}%" if tag else f"⚡ Auto {pct_i}%"

    header_pills: list[tuple[Any, Any, Any, Callable[[], Any]]] = [
        (
            _claude_auto_pill_lbl,
            lambda: "good_text" if _LIVE_AUTOSWITCH else "belkins_cmm_sub",
            lambda: "belkins_good_pill" if _LIVE_AUTOSWITCH else "belkins_plan_pill",
            lambda: _toggle_autoswitch_ui(actions),
        ),
    ]
    if nxt is not None and callable(actions.switch_best):
        header_pills.append(
            ("⚡ Best", "belkins_cmm_aqua", "belkins_tab_active_glass", actions.switch_best)
        )
    relogin_fn = getattr(actions, "claude_relogin", None)
    header_pills.append(
        (
            "+ Add",
            "belkins_flame_text",
            "belkins_flame_pill",
            relogin_fn if callable(relogin_fn) else (lambda: _copy_cmd_to_pasteboard("bswap add")),
        )
    )
    base_room = f"{room[0]}/{len(accounts)} ready" if room else f"{len(accounts)} slots"
    if fallback and room:
        base_room = f"{room[0]}/{room[1]} ready"
    return {
        "title": "Claude Party",
        "icon": "sparkles",
        "rule": "belkins_claude_rule",
        "right": " · ".join(right),
        "right_parts": right,
        "room_badge": base_room,
        "mode_pill": ("5h/7d fallback", "warn_text", "belkins_warn_pill") if fallback else None,
        "fallback": fallback,
        "strategy_tag": strat_tag,
        "header_pills": header_pills,
        "relogin_action": relogin_fn if callable(relogin_fn) else (lambda: _copy_cmd_to_pasteboard("bswap add")),
        "hero": hero,
        "rows": rows,
        "total_count": len(accounts),
        "key": "claude",
    }


def _codex_caps(A: Any, row: Any, *, compact: bool = False) -> list[tuple[str, str]]:
    caps = []
    if row.attention_note and row.attention_kind == "crit":
        caps.append((row.attention_note, "crit"))
    for line in row.info_notes or ():
        if (line.startswith("↺") and "usable now" in line) or re.search(r"\bback\b", line):
            caps.append((line, "good"))
        elif line.startswith(A._PACE_NOTE_PREFIX):
            caps.append((line, "warn"))
        elif not compact:
            caps.append((line, "dim"))
    if row.usage_is_stale:
        caps.append((f"{A._age_label(row.usage_age_seconds)} old", "dim"))
    if row.disabled:
        caps.append(("disabled", "dim"))
    return caps


def _codex_tip(A: Any, row: Any, now: float) -> str:
    lines = [f"Codex {A._quota_head(row)} · {row.email}"]
    win = A._plan_window(row)
    if win and win[1] is not None:
        lines.append(f"{win[0]} {format_pct(win[1])} {A._quota_reset_mark(row, now)}")
    avail_cr = int(getattr(row, "reset_credits_available", None) or 0)
    usable_cr = int(getattr(row, "reset_credits_usable", None) or 0)
    if avail_cr > 0 or usable_cr > 0:
        lines.append(f"Banked reset credits: {avail_cr}× ({usable_cr}× usable now)")
    note, _ = A._quota_note(row)
    if note:
        lines.append(note)
    lines += list(row.info_notes or ())
    lines.append("active in ~/.codex" if row.is_active else "Click to switch active ~/.codex account (or bswap codex switch)")
    return "\n".join(lines)


def _codex_spec(A: Any, R: Any, snap: Any, now: float, actions: ThemeActions) -> dict[str, Any] | None:
    rows_all = A._visible_quota_rows_of(snap)
    live = [r for r in rows_all if r.vendor != A.VENDOR_CLAUDE and r.slot < 0]
    if not live:
        return None
    parts = (
        A._codex_fleet_parts(rows_all, now=now)
        if snap.settings.get("codex_fleet_line_enabled", True)
        else None
    )
    right = []
    if parts:
        right.append(f"{parts.room}/{parts.total} room")
        if _LIVE_CODEX_AUTOSWITCH:
            right.append("AUTO")
        mark = R.reset_mark(parts.next_at, now)
        if mark:
            right.append(f"next {mark}" + (f" ({parts.next_alias})" if parts.next_alias else ""))
        if parts.resets:
            right.append(parts.resets)
    elif _LIVE_CODEX_AUTOSWITCH:
        right.append("AUTO")
    active = next((r for r in live if r.is_active), None)
    best_of = getattr(A, "best_codex_row", None)
    best = best_of(live) if best_of is not None else None
    hero = None
    if active is not None:
        win = A._plan_window(active)
        alarm = A._quota_alarm(active)
        known = bool(win) and win[1] is not None and not alarm
        act = actions.codex_login_for(active)
        caps = _codex_caps(A, active, compact=False)
        caps_compact = _codex_caps(A, active, compact=True)
        if act is not None:
            caps.append(("Log in again…", "accent"))
            caps_compact.append(("Log in again…", "accent"))
        hero = {
            "name": A._quota_alias(active),
            "plan": _nice_plan_label(active.plan_type, A.plan_label(active.plan_type)),
            "slot": None,
            "sub": active.email,
            "raw_pct": win[1] if known else None,
            "big": (format_pct(win[1]), win[0], "dim" if win[2] else R.severity(win[1]))
            if known
            else None,
            "status": (active.attention_note, "warn") if alarm else None,
            "bars": [(win[0], win[1], A._quota_reset_mark(active, now), win[2])] if known else [],
            "captions": caps,
            "captions_compact": caps_compact,
            "reset_credits_available": int(getattr(active, "reset_credits_available", None) or 0),
            "reset_credits_usable": int(getattr(active, "reset_credits_usable", None) or 0),
            "tip": _codex_tip(A, active, now),
            "action": act,
        }
    rows = []
    for r in live:
        if r is active or A._quota_alarm(r):
            continue
        win = A._plan_window(r)
        relogin_act = actions.codex_login_for(r)
        act = relogin_act
        row_alias = A._quota_alias(r)
        if act is None and row_alias:
            act = (lambda target=row_alias: actions.switch_codex(target))
        caps = _codex_caps(A, r, compact=True)
        if r is best:
            caps.insert(0, ("BEST", "tag"))
        if relogin_act is not None:
            caps.append(("Log in again…", "accent"))
        plan_nice = _nice_plan_label(r.plan_type, A.plan_label(r.plan_type))
        sub_parts = [p for p in (plan_nice, r.email) if p]
        free_pct = (
            max(0, 100 - int(round(float(win[1]))))
            if (win and win[1] is not None and not win[2])
            else None
        )
        reset_mark = A._quota_reset_mark(r, now) if win else ""
        reset_short = _concise_reset_clock(A, r, "7d", reset_mark, now) if win else ""
        rows.append(
            {
                "key": f"belkins-codex-{r.slot}",
                "slot": "",
                "slot_num": r.slot,
                "name": row_alias,
                "plan": plan_nice,
                "email": r.email or "",
                "dual_win": " · ".join(sub_parts),
                "free_pct": free_pct,
                "disabled": bool(r.disabled),
                "is_next": bool(r is best),
                "needs_relogin": bool(relogin_act is not None),
                "label": "",
                "pct": win[1] if win else None,
                "sev": "dim" if (not win or win[2]) else R.severity(win[1]),
                "reset": reset_mark,
                "reset_short": reset_short,
                "reset_credits_available": int(getattr(r, "reset_credits_available", None) or 0),
                "reset_credits_usable": int(getattr(r, "reset_credits_usable", None) or 0),
                "withheld": None,
                "captions": caps,
                "tip": _codex_tip(A, r, now),
                "action": act,
                "toggle_disable_action": None,
            }
        )

    header_pills: list[tuple[Any, Any, Any, Callable[[], Any]]] = [
        (
            lambda: "⚡ Auto" if _LIVE_CODEX_AUTOSWITCH else "Auto OFF",
            lambda: "good_text" if _LIVE_CODEX_AUTOSWITCH else "belkins_cmm_sub",
            lambda: "belkins_good_pill" if _LIVE_CODEX_AUTOSWITCH else "belkins_plan_pill",
            lambda: _toggle_codex_autoswitch_ui(actions),
        ),
    ]
    best_alias = A._quota_alias(best) if (best is not None and not best.is_active) else ""
    if best_alias and callable(actions.switch_codex):
        header_pills.append(
            (
                "⚡ Best",
                "belkins_cmm_aqua",
                "belkins_tab_active_glass",
                lambda target=best_alias: actions.switch_codex(target),
            )
        )
    new_login_fn = getattr(actions, "codex_new_login", None)
    if callable(new_login_fn):
        header_pills.append(
            ("+ Login", "good_text", "belkins_good_pill", new_login_fn)
        )
    return {
        "title": "Codex Party",
        "icon": "terminal.fill",
        "rule": "belkins_codex_rule",
        "right": " · ".join(right),
        "right_parts": right,
        "room_badge": f"{parts.room}/{parts.total} ready" if parts else "",
        "header_pills": header_pills,
        "relogin_action": new_login_fn if callable(new_login_fn) else None,
        "hero": hero,
        "rows": rows,
        "total_count": len(live),
        "key": "codex",
    }


# ---------------------------------------------------------------- painters ---


def _short_reset_mark(mark: str, *, ultra_short: bool = False) -> str:
    """Trim redundant trailing ` HH:MM` from multi-day calendar reset marks (`↺ Nov 2 00:59` -> `↺ Nov 2`) so reset labels never truncate."""
    s = str(mark or "").strip()
    if not s:
        return ""
    # e.g. `↺ Nov 2 00:59` -> `↺ Nov 2`
    s = re.sub(
        r"^(↺\s+[A-Z][a-z]{2}\s+\d{1,2})\s+\d{1,2}:\d{2}$",
        r"\1",
        s,
    )
    if ultra_short:
        # e.g. `↺ Sat 12:59` -> `↺ Sat`
        s = re.sub(
            r"^(↺\s+(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun))\s+\d{1,2}:\d{2}$",
            r"\1",
            s,
        )
    return s


def _attn_item(it: dict[str, Any]) -> Callable[[Any, float], float]:
    def draw(pen: Any, y0: float) -> float:
        b1 = y0 + 16.0
        cmd_chip = str(it.get("chip") or "").strip() or next(
            (seg[0] for seg in (it.get("action_segs") or ()) if len(seg) >= 4 and seg[3] == "code"),
            "bswap login" if it.get("provider") == "Claude" else "Re-login",
        )
        chip_w = text_w(pen, cmd_chip, "code") + 8.0
        pen.chip(
            cmd_chip,
            X1 - chip_w,
            b1,
            F["code"][0],
            role="belkins_flame_text",
            bg="belkins_flame_pill",
            weight=F["code"][1],
        )
        right_lim = X1 - chip_w - 8.0
        wname = text(pen, it["name"], "primary_med", "label", X0, b1, maxw=110.0)
        sx = X0 + wname + 6.0
        st_s = f"· {it['state']}" + (f" ({it['age']})" if it.get("age") else "")
        text(pen, st_s, "caption_med", it["state_role"], sx, b1, maxw=max(40.0, right_lim - sx))
        return b1 + 8.0

    return draw


def _gap(h: float) -> Callable[[Any, float], float]:
    return lambda pen, y0: y0 + h


def _hair() -> Callable[[Any, float], float]:
    def draw(pen: Any, y0: float) -> float:
        hairline(pen, X0, X1, y0 + 2)
        return y0 + 3

    return draw


def _select_header_pills(spec: dict[str, Any], *, one_line: bool = False) -> list[tuple]:
    all_pills = list(spec.get("header_pills") or ())
    if not all_pills:
        return []
    if one_line:
        return all_pills[:1]
    return all_pills[:3]


def _card_head(spec: dict[str, Any], *, one_line: bool = False, show_chevron: bool = False) -> Callable[[Any, float], float]:
    def draw(pen: Any, y0: float) -> float:
        base = y0 + HEAD_BASE
        if spec.get("icon"):
            symbol(pen, spec["icon"], X0, base - 4.2, 11.5, spec.get("rule", "belkins_flame_text"), "semibold")
        tx = X0 + (18.0 if spec.get("icon") else 0.0)
        disp_title = spec["title"].replace(" Party", "") if one_line else spec["title"]
        tw = text(pen, disp_title, "title", "label", tx, base)
        right_edge = X1
        if show_chevron:
            symbol(pen, "chevron.right", X1 - 7.0, base - 3.8, 8.5, "belkins_cmm_sub", "semibold")
            right_edge = X1 - 12.0

        pills = _select_header_pills(spec, one_line=one_line)
        cur_r = right_edge
        for raw_lbl, raw_role, raw_bg, _fn in reversed(pills):
            lbl = str(raw_lbl() if callable(raw_lbl) else raw_lbl)
            role = str(raw_role() if callable(raw_role) else raw_role)
            bg = str(raw_bg() if callable(raw_bg) else raw_bg)
            pw = _pill_w(pen, lbl)
            if cur_r - pw < tx + tw + 10.0:
                break
            pen.pill(lbl, cur_r - pw, base - 0.5, F["tag"][0], role=role, bg=bg, weight="semibold")
            cur_r -= pw + 5.0

        room_badge = (spec.get("room_badge") or "").replace(" ready", "").strip()
        left_x = tx + tw
        if room_badge and (tx + tw + 8.0 + text_w(pen, f"·  {room_badge}", "caption_med") <= cur_r - 4.0):
            text(pen, f"·  {room_badge}", "caption_med", "belkins_cmm_sub", tx + tw + 7.5, base - 0.5)
            left_x = tx + tw + 7.5 + text_w(pen, f"·  {room_badge}", "caption_med")
        mode = spec.get("mode_pill")
        if mode:
            m_lbl, m_role, m_bg = mode
            m_w = _pill_w(pen, m_lbl)
            if left_x + 7.0 + m_w <= cur_r - 2.0:
                pen.pill(m_lbl, left_x + 7.0, base - 0.5, F["tag"][0], role=m_role, bg=m_bg, weight="semibold")
        return base + HEAD_AFTER

    return draw


def _card_head_click_x(
    spec: dict[str, Any],
    *,
    one_line: bool = False,
    show_chevron: bool = False,
    block_ref: list[Block] | None = None,
) -> Callable[[float], None] | None:
    pills = _select_header_pills(spec, one_line=one_line)
    if not pills:
        return None

    def on_click_x(click_x: float) -> None:
        m = _Measure()
        tx = X0 + (18.0 if spec.get("icon") else 0.0)
        disp_title = spec["title"].replace(" Party", "") if one_line else spec["title"]
        tw = text(m, disp_title, "title", "label", tx, HEAD_BASE)
        cur_r = (X1 - 12.0) if show_chevron else X1
        for raw_lbl, _role, _bg, fn in reversed(pills):
            lbl = str(raw_lbl() if callable(raw_lbl) else raw_lbl)
            pw = _pill_w(m, lbl)
            if cur_r - pw < tx + tw + 10.0:
                break
            x_start = cur_r - pw - 2.0
            x_end = cur_r + 2.0
            if x_start <= click_x <= x_end and callable(fn):
                if block_ref:
                    for blk in block_ref:
                        blk.keep_open = ("Auto" in lbl)
                fn()
                return
            cur_r -= pw + 5.0
        # Dead-space click on provider header must NEVER dismiss the popover.
        if block_ref:
            for blk in block_ref:
                blk.keep_open = True

    return on_click_x


def _hero(hero: dict[str, Any], *, compact: bool = False) -> Callable[[Any, float], float]:
    from .. import render as R

    def _draw_inner(pen: Any, y0: float) -> float:
        px0 = X0 + 6.0
        px1 = X1 - 6.0
        b1 = y0 + 19.0
        big = hero["big"]
        bw = 0.0
        sev_dot = "belkins_good_fill"
        master_sev = "ok"
        raw_val = hero.get("raw_pct")
        if hero["status"]:
            sev_dot = "belkins_warn_fill"
            master_sev = "warn"
        elif big:
            pct_str, win_lbl, sev = big
            master_sev = sev
            if sev == "crit":
                sev_dot = "belkins_crit_fill"
                badge_role = "crit_text"
            elif sev == "warn":
                sev_dot = "belkins_warn_fill"
                badge_role = "warn_text"
            elif sev == "dim":
                sev_dot = "dead_fill"
                badge_role = "secondary"
            else:
                sev_dot = "belkins_good_fill"
                badge_role = "good_text"
            if raw_val is not None:
                free_pct = max(0, 100 - int(round(float(raw_val))))
                badge_txt = f"{free_pct}% free{hero.get('free_suffix') or ''}"
            else:
                badge_txt = f"{pct_str} · {win_lbl}"
            bw = text_w(pen, badge_txt, "primary_med")
            text(pen, badge_txt, "primary_med", badge_role, px1, b1, right=True)

        # Codex banked / usable reset-credit pill beside the right-aligned readout
        cred_usable = int(hero.get("reset_credits_usable", 0) or 0)
        cred_avail = int(hero.get("reset_credits_available", 0) or 0)
        if cred_usable > 0 or cred_avail > 0:
            cred_lbl = f"↺ USE {cred_usable}×" if cred_usable > 0 else f"↺ {cred_avail}×"
            cred_role = "good_text" if cred_usable > 0 else "belkins_cmm_aqua"
            cred_bg = "belkins_good_pill" if cred_usable > 0 else "belkins_plan_pill"
            cred_w = _pill_w(pen, cred_lbl)
            cred_x = (px1 - bw - 6.0 - cred_w) if bw > 0 else (px1 - cred_w)
            pen.pill(cred_lbl, cred_x, b1 - 0.5, F["tag"][0], role=cred_role, bg=cred_bg, weight="semibold")
            bw = (bw + 6.0 + cred_w) if bw > 0 else cred_w

        # Live status dot + Account Name + ACTIVE badge (Plan label shown in expanded tab view)
        pen.circle(px0, b1 - 7.5, 6.4, sev_dot)
        nx = px0 + 11.5
        name_max = max(56.0, px1 - bw - 10.0 - nx)
        act_lbl = "ACTIVE"
        act_w = _pill_w(pen, act_lbl) + 6.5
        plan_raw = (hero.get("plan") or "").split("·")[0].strip() if not compact else ""
        nw = text(
            pen,
            hero["name"],
            "hero_name",
            "label",
            nx,
            b1,
            maxw=max(48.0, name_max - act_w),
        )
        cur_x = nx + nw
        if nw + act_w <= name_max + 4.0:
            act_role = (
                "crit_text"
                if master_sev == "crit"
                else ("warn_text" if master_sev == "warn" else "good_text")
            )
            act_bg = (
                "belkins_crit_pill"
                if master_sev == "crit"
                else ("belkins_warn_pill" if master_sev == "warn" else "belkins_good_pill")
            )
            pen.pill(
                act_lbl,
                cur_x + 6.5,
                b1 - 0.5,
                F["tag"][0],
                role=act_role,
                bg=act_bg,
                weight="semibold",
            )
            cur_x += act_w
        if plan_raw:
            plan_lbl = f"·  {plan_raw}"
            if (cur_x - nx) + 7.5 + text_w(pen, plan_lbl, "caption_med") <= name_max:
                text(pen, plan_lbl, "caption_med", "belkins_cmm_sub", cur_x + 7.0, b1 - 0.5)
                cur_x += 7.0 + text_w(pen, plan_lbl, "caption_med")
        if not compact:
            if bool(hero.get("plan_expired", False)):
                lp_w = _pill_w(pen, "LAPSED")
                if (cur_x + 5.5 + lp_w) <= (px1 - bw - 6.0):
                    pen.pill("LAPSED", cur_x + 5.5, b1 - 0.5, F["tag"][0], role="crit_text", bg="belkins_crit_pill", weight="semibold")
                    cur_x += 5.5 + lp_w
        hero_prio = int(hero.get("priority", 0) or 0)
        if hero_prio > 0:
            pr_lbl = f"P{hero_prio}"
            pr_w = _pill_w(pen, pr_lbl)
            if (cur_x + 5.0 + pr_w) <= (px1 - bw - 6.0):
                pen.pill(pr_lbl, cur_x + 5.0, b1 - 0.5, F["tag"][0], role="belkins_gold_text", bg="belkins_gold_pill", weight="semibold")
                cur_x += 5.0 + pr_w

        # Sculptural Minimalist Mode for `Hub`: 1 Master Stamina Bar + 1 Whisper-Clean Telemetry Line
        if compact and not hero["status"]:
            bar_y = b1 + 10.5
            # Stamina polarity: the bar fills by FREE% so it agrees with the "N% free" readout above
            # it (91% free -> 91% emerald, 19% free -> 19% amber, 0% free -> empty track).
            bar_pct = max(0.0, 100.0 - float(raw_val)) if raw_val is not None else 0.0
            luxury_bar(
                pen,
                px0,
                bar_y,
                px1 - px0,
                bar_pct,
                master_sev,
                h=5.5,
                expired=(master_sev == "dim"),
            )
            b_meta = bar_y + 18.0
            meta_parts: list[str] = []
            first_rst = ""
            override = [str(p) for p in (hero.get("meta_override") or ()) if p]
            if override:
                meta_parts = list(override)
                nxt_unlock = str(hero.get("next_unlock") or "").strip()
                if nxt_unlock:
                    meta_parts.append(nxt_unlock)
                sep = "  ·  "
                avail = px1 - px0
                while len(meta_parts) > 1 and text_w(pen, sep.join(meta_parts), "caption") > avail:
                    meta_parts.pop()
                text(pen, sep.join(meta_parts), "caption", "belkins_cmm_sub", px0, b_meta, maxw=avail)
                return b_meta + 12.0
            for label, pct, mark, expired in hero["bars"][:2]:
                short_m = "ended" if expired else _short_reset_mark(mark, ultra_short=True)
                if short_m and not first_rst:
                    first_rst = short_m
                if label == "weekly":
                    meta_parts.append(f"Weekly {format_pct(pct)}")
                else:
                    meta_parts.append(f"{label} {format_pct(pct)}")
            if first_rst:
                meta_parts.append(first_rst)
            burn_eta_cap = str(hero.get("burn_eta_caption") or "").strip()
            if burn_eta_cap:
                meta_parts.append(burn_eta_cap)
            meta_line = "   ·   ".join(meta_parts)
            text(pen, meta_line, "caption", "belkins_cmm_sub", px0, b_meta, maxw=px1 - px0)
            return b_meta + 12.0

        ink = b1 + 6.0
        if hero["status"]:
            s, kind = hero["status"]
            b = ink + 16.0
            text(pen, s, "primary_med", SEV_TEXT.get(kind, kind), nx, b, maxw=px1 - nx)
            ink = b + INK

        bx = HX + WIN_LABEL_W
        b = ink + 17.5 - WIN_STEP
        for label, pct, mark, expired in hero["bars"]:
            b += WIN_STEP
            sev = R.severity(pct)
            text(pen, label, "secondary_med", "belkins_cmm_sub", px0 + 2.0, b, maxw=WIN_LABEL_W - 4.0)
            luxury_bar(
                pen,
                bx,
                b - 3.8,
                COL_PCT_R - COL_PCT_W - 6.0 - bx,
                pct,
                sev,
                h=5.4,
                expired=expired,
            )
            pct_role = "belkins_cmm_sub" if expired else (SEV_TEXT[sev] if sev != "ok" else "label")
            text(pen, format_pct(pct), "num_bar", pct_role, COL_PCT_R, b, right=True)
            short_mark = "↺ ended" if expired else _short_reset_mark(mark, ultra_short=True)
            text(
                pen,
                short_mark,
                "num_small",
                "belkins_cmm_sub",
                px1,
                b,
                right=True,
                maxw=max(32.0, px1 - COL_PCT_R - 6.0),
            )
            ink = b + INK

        caps_source = hero.get("captions_compact") if compact and "captions_compact" in hero else hero["captions"]
        banners = [
            c
            for c in caps_source
            if (c[1] == "good" and c[0].startswith("↺"))
            or (c[1] == "warn" and ("pace" in c[0].lower() or "to wall" in c[0].lower()))
        ][:1]
        for cap, kind in banners:
            y = ink + 7.0
            is_warn = kind == "warn"
            bg_r = "belkins_warn_pill" if is_warn else "belkins_good_pill"
            txt_r = "warn_text" if is_warn else "good_text"
            ic_name = "bolt.fill" if is_warn else "arrow.counterclockwise.circle.fill"
            pen.rrect(px0, y, px1 - px0, 21.0, 6.0, bg_r)
            clean_cap = cap.lstrip("↺ ").strip()
            if is_warn and clean_cap[:1].islower():
                clean_cap = clean_cap[:1].upper() + clean_cap[1:]
            symbol(pen, ic_name, px0 + 6.5, y + 10.5, 9.5, txt_r, "semibold")
            text(pen, clean_cap, "caption_med", txt_r, px0 + 19.5, y + 14.2, maxw=px1 - px0 - 25.0)
            ink = y + 21.0

        relogin_in = str(hero.get("relogin_in") or "").strip()
        if relogin_in and not compact:
            rb = ink + 13.5
            text(pen, f"⏱ {relogin_in}", "caption_med", "warn_text", px0 + 2.0, rb, maxw=px1 - px0 - 4.0)
            ink = rb + 3.0

        stale_hold = str(hero.get("stale_hold_caption") or "").strip()
        if stale_hold and not compact:
            sy = ink + 6.0
            pen.rrect(px0, sy, px1 - px0, 20.0, 6.0, "belkins_plan_pill")
            symbol(pen, "shield.lefthalf.filled", px0 + 6.5, sy + 10.0, 9.0, "belkins_cmm_aqua", "semibold")
            text(pen, stale_hold, "caption", "belkins_cmm_sub", px0 + 19.0, sy + 13.5, maxw=px1 - px0 - 24.0)
            ink = sy + 20.0

        return ink + 11.5

    def draw(pen: Any, y0: float) -> float:
        end_y = _draw_inner(_Measure(), y0)
        if not isinstance(pen, _Measure):
            pen.rrect(
                X0 - 2.0,
                y0 + 1.5,
                W_INNER + 4.0,
                max(24.0, end_y - y0 - 5.5),
                10.0,
                "belkins_inner_panel",
                stroke="belkins_inner_edge",
                stroke_width=0.75,
            )
            _draw_inner(pen, y0)
        return end_y

    return draw


def _row_hub(r: dict[str, Any]) -> Callable[[Any, float], float]:
    """Minimalist 27pt Party Roster row for `Hub` — clean typography, zero extra progress bars, 1-click switch."""
    def draw(pen: Any, y0: float) -> float:
        b = y0 + 17.0
        free_pct = r.get("free_pct")
        dot_col = "belkins_good_fill" if (free_pct is None or free_pct >= 50) else ("belkins_warn_fill" if free_pct >= 20 else "belkins_crit_fill")
        pen.circle(X0 + 4.0, b - 6.8, 5.4, dot_col)
        x = X0 + 16.0

        # Right side: clean percentage readout (`100%` or `43%`) without duplicate progress bars
        if free_pct is not None:
            free_s = f"{free_pct}% free"
            free_role = "good_text" if free_pct >= 50 else ("warn_text" if free_pct >= 20 else "crit_text")
        elif r["pct"] is not None:
            free_s = format_pct(r["pct"])
            free_role = "label"
        else:
            free_s = "Ready"
            free_role = "belkins_cmm_sub"

        rw = text_w(pen, free_s, "caption_med")
        text(pen, free_s, "caption_med", free_role, X1 - 2.0, b, right=True)

        cred_usable = int(r.get("reset_credits_usable", 0) or 0)
        cred_avail = int(r.get("reset_credits_available", 0) or 0)
        if cred_usable > 0 or cred_avail > 0:
            c_lbl = f"↺ USE {cred_usable}×" if cred_usable > 0 else f"↺ {cred_avail}×"
            c_role = "good_text" if cred_usable > 0 else "belkins_cmm_aqua"
            c_bg = "belkins_good_pill" if cred_usable > 0 else "belkins_plan_pill"
            c_w = _pill_w(pen, c_lbl)
            if (X1 - 2.0 - rw - 6.0 - c_w) >= x + 64.0:
                pen.pill(
                    c_lbl,
                    X1 - 2.0 - rw - 6.0 - c_w,
                    b - 0.5,
                    F["tag"][0],
                    role=c_role,
                    bg=c_bg,
                    weight="semibold",
                )
                rw += c_w + 6.0

        # Left side: Account Name + quiet `NEXT` / `BEST` + optional `P<tier>` priority pill
        avail_w = max(60.0, (X1 - rw - 14.0) - x)
        tag_cap = next((c[0] for c in r["captions"] if c[1] == "tag"), "")
        row_prio = int(r.get("priority", 0) or 0)
        prio_lbl = f"P{row_prio}" if row_prio > 0 else ""
        prio_w = (_pill_w(pen, prio_lbl) + 5.5) if prio_lbl else 0.0
        sub_w = (text_w(pen, tag_cap, "tag") + 10.0) if tag_cap in ("NEXT", "BEST") else 0.0
        nw = text(pen, r["name"], "primary_med", "label", x, b, maxw=max(46.0, avail_w - sub_w - prio_w))
        cx_row = x + nw
        if tag_cap in ("NEXT", "BEST") and (cx_row - x + sub_w <= avail_w + 4.0):
            text(pen, tag_cap, "tag", "belkins_cmm_aqua", cx_row + 7.0, b - 0.5)
            cx_row += 7.0 + text_w(pen, tag_cap, "tag")
        if prio_lbl and (cx_row - x + prio_w <= avail_w + 4.0):
            pen.pill(prio_lbl, cx_row + 5.5, b - 0.5, F["tag"][0], role="belkins_gold_text", bg="belkins_gold_pill", weight="semibold")

        return b + 9.5

    return draw


def _row(r: dict[str, Any]) -> Callable[[Any, float], float]:
    """Spacious 1-line 30pt Standby Account row for `Claude` & `Codex` tabs — zero 2nd-line clutter."""
    def draw(pen: Any, y0: float) -> float:
        x = X0 + 20.0 if r["slot"] else X0 + 15.0
        b = y0 + 18.5

        right_edge = X1
        disabled = bool(r.get("disabled", False))
        needs_relogin = bool(r.get("needs_relogin", False))
        has_toggle = callable(r.get("toggle_disable_action"))
        free_pct = r.get("free_pct")

        if disabled:
            btn_lbl = "▶ Enable"
            btn_w = _pill_w(pen, btn_lbl)
            pen.pill(
                btn_lbl,
                right_edge - btn_w,
                b - 0.5,
                F["tag"][0],
                role="warn_text",
                bg="belkins_warn_pill",
                weight="semibold",
            )
            right_edge -= btn_w + 8.0
        elif needs_relogin:
            btn_lbl = "Re-login"
            btn_w = _pill_w(pen, btn_lbl)
            pen.pill(
                btn_lbl,
                right_edge - btn_w,
                b - 0.5,
                F["tag"][0],
                role="belkins_flame_text",
                bg="belkins_flame_pill",
                weight="semibold",
            )
            right_edge -= btn_w + 8.0
        else:
            if has_toggle:
                pause_lbl = "⏸"
                pw_pause = _pill_w(pen, pause_lbl)
                pen.pill(
                    pause_lbl,
                    right_edge - pw_pause,
                    b - 0.5,
                    F["tag"][0],
                    role="belkins_cmm_sub",
                    bg="belkins_plan_pill",
                    weight="semibold",
                )
                right_edge -= pw_pause + 6.0

            if free_pct is not None:
                rst_s = str(
                    r.get("reset_short") or _short_reset_mark(r.get("reset") or "", ultra_short=True)
                ).strip()
                if free_pct <= 0:
                    rst_bare = rst_s.lstrip("↺ ").strip()
                    sw_lbl = f"Capped · {rst_bare}" if rst_bare else "Capped"
                    sw_role = "crit_text"
                    bar_val: float | None = 0.0
                    bar_sev = "crit"
                elif free_pct <= 35:
                    sw_lbl = f"{free_pct}%"
                    sw_role = "warn_text"
                    bar_val = float(free_pct)
                    bar_sev = "warn"
                else:
                    sw_lbl = f"{free_pct}%"
                    sw_role = "good_text"
                    bar_val = float(free_pct)
                    bar_sev = "ok"
                sw_w = max(32.0, text_w(pen, sw_lbl, "caption_med"))
                text(pen, sw_lbl, "caption_med", sw_role, right_edge, b, right=True)
                right_edge -= sw_w + 6.0
                if free_pct > 0:
                    bar_w = 38.0
                    luxury_bar(pen, right_edge - bar_w, b - 3.6, bar_w, bar_val, bar_sev, h=4.2)
                    right_edge -= bar_w + 7.0
                    if rst_s:
                        rst_w = text_w(pen, rst_s, "num_small")
                        if right_edge - rst_w - 6.0 >= x + 52.0:
                            text(pen, rst_s, "num_small", "belkins_cmm_sub", right_edge, b, right=True)
                            right_edge -= rst_w + 6.0

            cred_usable = int(r.get("reset_credits_usable", 0) or 0)
            cred_avail = int(r.get("reset_credits_available", 0) or 0)
            if cred_usable > 0 or cred_avail > 0:
                c_lbl = f"↺ USE {cred_usable}×" if cred_usable > 0 else f"↺ {cred_avail}×"
                c_role = "good_text" if cred_usable > 0 else "belkins_cmm_aqua"
                c_bg = "belkins_good_pill" if cred_usable > 0 else "belkins_plan_pill"
                c_w = _pill_w(pen, c_lbl)
                if right_edge - c_w - 6.0 >= x + 48.0:
                    pen.pill(
                        c_lbl,
                        right_edge - c_w,
                        b - 0.5,
                        F["tag"][0],
                        role=c_role,
                        bg=c_bg,
                        weight="semibold",
                    )
                    right_edge -= c_w + 6.0

        if r["slot"]:
            text(pen, r["slot"], "slot", "belkins_cmm_sub", X0 + 15.0, b, right=True)
        else:
            dot_c = "dead_fill" if disabled else ("belkins_good_fill" if (free_pct or 0) > 35 else "belkins_warn_fill")
            pen.circle(X0 + 3.0, b - 6.8, 5.4, dot_c)

        plan_expired = bool(r.get("plan_expired", False))
        prio = int(r.get("priority", 0) or 0)
        relogin_in = str(r.get("relogin_in") or "").strip()

        inline_badges: list[tuple[str, str, str]] = []
        if disabled:
            inline_badges.append(("PAUSED", "warn_text", "belkins_warn_pill"))
        elif plan_expired:
            inline_badges.append(("LAPSED", "crit_text", "belkins_crit_pill"))
        else:
            tag_cap = next((c[0] for c in r["captions"] if c[1] == "tag"), "")
            if tag_cap in ("NEXT", "BEST", "NO FABLE"):
                t_role = "warn_text" if tag_cap == "NO FABLE" else "belkins_cmm_aqua"
                t_bg = "belkins_warn_pill" if tag_cap == "NO FABLE" else "belkins_tab_active_glass"
                inline_badges.append((tag_cap, t_role, t_bg))
        if prio > 0:
            inline_badges.append((f"P{prio}", "belkins_gold_text", "belkins_gold_pill"))

        badges_total_w = sum(_pill_w(pen, b_lbl) + 5.0 for b_lbl, _, _ in inline_badges)
        avail_w = max(48.0, right_edge - x)
        no_fable = bool(r.get("no_fable", False))
        name_role = "belkins_cmm_sub" if (disabled or no_fable or plan_expired) else "label"
        nw = text(pen, r["name"], "primary_med", name_role, x, b, maxw=max(42.0, avail_w - badges_total_w))
        bx_cur = x + nw + 5.0
        for b_lbl, b_role, b_bg in inline_badges:
            bw_p = _pill_w(pen, b_lbl)
            if bx_cur + bw_p <= right_edge + 2.0:
                pen.pill(b_lbl, bx_cur, b - 0.5, F["tag"][0], role=b_role, bg=b_bg, weight="semibold")
                bx_cur += bw_p + 4.5

        if relogin_in:
            b_sub = b + 13.0
            text(pen, f"⏱ {relogin_in}", "caption", "warn_text", x, b_sub, maxw=max(60.0, X1 - x))
            return b_sub + 8.0

        return b + 11.0

    return draw


def _row_click_x(r: dict[str, Any]) -> Callable[[float], None] | None:
    toggle_fn = r.get("toggle_disable_action")
    act_fn = r.get("action")
    if not callable(toggle_fn):
        return None
    disabled = bool(r.get("disabled", False))

    def on_click_x(click_x: float) -> None:
        if disabled and click_x >= (X1 - 70.0):
            toggle_fn()
            return
        if (not disabled) and click_x >= (X1 - 26.0):
            toggle_fn()
            return
        if callable(act_fn):
            act_fn()

    return on_click_x


def _ax(tip: str) -> str:
    return tip.replace("\n", ". ")


def _copy_text(text_s: str, actions: ThemeActions | None = None) -> bool:
    """Copy *text_s* via ``actions.copy_text`` when injected, else ``app.copy_text``
    (which honours ``CC_USAGE_WIDGET_NO_REVEAL`` so tests never touch the clipboard)."""
    copy_fn = getattr(actions, "copy_text", None) if actions is not None else None
    if callable(copy_fn):
        try:
            return bool(copy_fn(text_s))
        except Exception:
            return False
    try:
        from .. import app as A

        return bool(A.copy_text(text_s))
    except Exception:
        return False


def _copy_cmd_to_pasteboard(cmd: str = "bswap add") -> None:
    """Copy a CLI remedy (`bswap add`) to the macOS pasteboard on click."""
    _copy_text(cmd)


def _provider_card(
    spec: dict[str, Any],
    attn_items: list[dict[str, Any]] | None = None,
    *,
    key_prefix: str = "belkins",
    expand_attn: bool = False,
    extra_notes: list[str] | None = None,
    hub_rows: int = 2,
) -> _Card:
    card = _Card("belkins_card", "belkins_card_edge", rule=spec.get("rule"))
    key = spec["key"]
    is_hub = not expand_attn
    head_block_ref: list[Block] = []
    head_click_x = _card_head_click_x(spec, one_line=is_hub, block_ref=head_block_ref)
    relogin_fn = spec.get("relogin_action")
    if relogin_fn is None and key == "claude":
        relogin_fn = lambda: _copy_cmd_to_pasteboard("bswap add")
    head_tip_parts = [spec["right"] or spec["title"]] + list(extra_notes or ())
    head_ax_parts = [f"{spec['title']}. {spec['right']}".strip(". ")] + list(extra_notes or ())
    head_pills = _select_header_pills(spec, one_line=is_hub)
    card.add(
        _card_head(spec, one_line=is_hub),
        key=f"{key_prefix}-{key}-head",
        ax=". ".join(p for p in head_ax_parts if p),
        tooltip="\n".join(p for p in head_tip_parts if p),
        action=head_pills[0][3] if head_pills else None,
        on_click_x=head_click_x,
        keep_open=True,
        no_hover_bg=True,
        block_ref=head_block_ref,
    )
    hero = spec["hero"]
    if hero:
        card.add(
            _hero(hero, compact=is_hub),
            key=f"{key_prefix}-{key}-active",
            tooltip=hero["tip"],
            ax=_ax(hero["tip"]),
            action=hero["action"],
            **ROW_HL,
        )

    all_rows = spec["rows"] or []
    if is_hub:
        # On Hub: show at most 2 ready standby accounts (`free > 0%`, not paused, and Fable-eligible)
        ready_rows = [
            r
            for r in all_rows
            if not r.get("disabled")
            and not r.get("no_fable")
            and (r.get("free_pct") is None or r.get("free_pct", 0) > 0)
        ]
        shown_ready = ready_rows[: max(1, int(hub_rows))]
        hidden_ready = max(0, len(ready_rows) - len(shown_ready))
        capped_cnt = sum(
            1
            for r in all_rows
            if not r.get("disabled") and not r.get("no_fable") and r.get("free_pct") == 0
        )
        paused_cnt = sum(1 for r in all_rows if r.get("disabled"))
        no_fable_cnt = sum(1 for r in all_rows if not r.get("disabled") and r.get("no_fable"))
        relogin_cnt = len(attn_items or ())

        if shown_ready:
            card.add(_hair(), key=f"{key_prefix}-{key}-rule")
            for r in shown_ready:
                row_key = r["key"] if key_prefix == "belkins" else r["key"].replace("belkins-", f"{key_prefix}-", 1)
                card.add(
                    _row_hub(r),
                    key=row_key,
                    tooltip=r["tip"],
                    ax=_ax(r["tip"]),
                    action=r["action"],
                    **ROW_HL,
                )

        other_cnt = hidden_ready + capped_cnt + paused_cnt + no_fable_cnt
        fallback_hint = bool(spec.get("fallback")) and key == "claude"
        if relogin_cnt or other_cnt:
            card.add(_hair(), key=f"{key_prefix}-{key}-attn-rule")
            if relogin_cnt and fallback_hint:
                # Fable is out fleet-wide: the dead-token seats are the only Fable left to win back.
                lead = f"{relogin_cnt} locked · re-login recovers Fable"
            elif relogin_cnt:
                lead = f"{relogin_cnt} need re-login"
            else:
                lead = ""
            more = (f"+{other_cnt} more" if relogin_cnt else f"+{other_cnt} more in party") if other_cnt else ""
            sum_str = "  ·  ".join(p for p in (lead, more) if p)
            all_attn_tips = [it["tip"] for it in (attn_items or ())]
            footer_tip = "\n".join([sum_str] + all_attn_tips + [f"Click to manage all {spec['title']} accounts"])

            def draw_hub_footer(pen: Any, y0: float, s_lead: str = lead, s_more: str = more) -> float:
                b = y0 + 16.5
                avail = W_INNER - 52.0
                s_txt = "  ·  ".join(p for p in (s_lead, s_more) if p)
                if s_lead and s_more and text_w(pen, s_txt, "caption") > avail:
                    s_txt = s_lead  # the count that matters stays whole; "+N more" is in the tooltip
                text(pen, s_txt, "caption", "warn_text" if fallback_hint and s_lead else "belkins_cmm_sub",
                     X0 + 4.0, b, maxw=avail)
                text(pen, "All ▸", "caption_med", "belkins_cmm_aqua", X1, b, right=True)
                return b + 8.0

            card.add(
                draw_hub_footer,
                key=f"{key_prefix}-{key}-attn-grouped",
                tooltip=footer_tip,
                ax=_ax(footer_tip),
                action=lambda t=key: set_active_tab(t),
                keep_open=True,
                **ROW_HL,
            )
        own = spec.get("ownership") if key == "claude" else None
        if own and own.get("hub_line"):
            if not (relogin_cnt or other_cnt):
                card.add(_hair(), key=f"{key_prefix}-{key}-own-rule")
            own_line = str(own["hub_line"])
            own_pill = own.get("hub_pill")

            def draw_own_footer(pen: Any, y0: float, s_txt: str = own_line, pill: Any = own_pill) -> float:
                b = y0 + 15.0
                symbol(pen, "person.2.fill", X0 + 4.0, b - 3.8, 9.0, "belkins_cmm_icon", "semibold")
                right = X1
                if pill:
                    p_lbl, p_role, p_bg = pill
                    p_w = _pill_w(pen, p_lbl)
                    pen.pill(p_lbl, X1 - p_w, b - 0.5, F["tag"][0], role=p_role, bg=p_bg, weight="semibold")
                    right = X1 - p_w - 6.0
                text(pen, s_txt, "caption", "belkins_cmm_sub", X0 + 20.0, b, maxw=max(40.0, right - (X0 + 20.0)))
                return b + 7.0

            own_tip = str(own.get("tip") or own_line)
            card.add(
                draw_own_footer,
                key=f"{key_prefix}-{key}-ownership",
                tooltip=own_tip,
                ax=_ax(own_tip),
                action=lambda: set_active_tab("claude"),
                keep_open=True,
                **ROW_HL,
            )
    else:
        if all_rows:
            card.add(_hair(), key=f"{key_prefix}-{key}-rule")
            for r in all_rows:
                row_key = r["key"] if key_prefix == "belkins" else r["key"].replace("belkins-", f"{key_prefix}-", 1)
                row_cx = _row_click_x(r)
                card.add(
                    _row(r),
                    key=row_key,
                    tooltip=r["tip"],
                    ax=_ax(r["tip"]),
                    action=r["action"],
                    on_click_x=row_cx,
                    **ROW_HL,
                )
        if attn_items:
            card.add(_hair(), key=f"{key_prefix}-{key}-attn-rule")
            # Dedicated Claude & Codex tabs render INDIVIDUAL clickable attention
            # rows so every expired slot / account_id can be re-logged directly.
            for idx, it in enumerate(attn_items):
                row_act = it.get("action")
                if row_act is None and key == "claude":
                    slot_ref = it.get("slot")
                    if callable(relogin_fn):
                        if slot_ref is not None:
                            row_act = lambda s=slot_ref, fn=relogin_fn: fn(s)
                        else:
                            row_act = relogin_fn
                    else:
                        chip_cmd = str(it.get("chip") or "bswap add")
                        row_act = lambda c=chip_cmd: _copy_cmd_to_pasteboard(c)
                elif row_act is None and key == "codex":
                    # Only bind Codex relogin fallback on actual relogin/auth issues
                    # (never on "out of credits", and NEVER copy Claude's "bswap add"!).
                    low_st = str(it.get("state") or "").lower()
                    if callable(relogin_fn) and ("relogin" in low_st or "re-login" in low_st or "expired" in low_st):
                        row_act = relogin_fn
                row_key = (
                    f"{key_prefix}-{key}-attn-single"
                    if len(attn_items) == 1
                    else f"{key_prefix}-{key}-attn-{idx}"
                )
                card.add(
                    _attn_item(it),
                    key=row_key,
                    tooltip=it["tip"],
                    ax=_ax(it["tip"]),
                    action=row_act,
                    **(ROW_HL if row_act is not None else {}),
                )
    card.add(_gap(8.0), key=f"{key_prefix}-{key}-foot")
    return card


def _owner_of(s: Any) -> int | None:
    """The slot a session STARTED as (F4 ``owner_account_slot``, else the legacy ``owner_slot``)."""
    for attr in ("owner_account_slot", "owner_slot"):
        v = getattr(s, attr, None)
        if v is None or isinstance(v, bool):
            continue
        try:
            return int(v)
        except (TypeError, ValueError):
            continue
    return None


def _is_shifted(s: Any) -> bool:
    return bool(getattr(s, "account_shifted", False) or getattr(s, "org_shifted", False))


def _restore_allowed(owner: int | None, sessions: Any, notes: Any = ()) -> bool:
    """F5 safety rule: ``Restore #N`` moves the GLOBAL login, which every unpinned follower reads.

    Offer it only when every live follower is attributed to ``#N``; an unattributed follower or one
    started since on another seat would be moved by the switch, so mixed or unknown owners never get it.
    The rule itself is :func:`fleet.followers_by_owner` (the one copy the CLI uses too); *notes* are
    the fleet pass's notes, whose unreadable registry records each count as a follower of unknown owner.
    """
    if owner is None:
        return False
    from .. import fleet as _fleet

    try:
        missing = _fleet.unreadable_records(notes or ())
    except TypeError:
        missing = 1
    return set(_fleet.followers_by_owner(sessions or (), unreadable=missing)) == {owner}


def _ownership_summary(snapshot: Any) -> dict[str, Any] | None:
    """Followers (default-profile sessions, grouped by the slot each started as) vs pinned
    (isolated ``bswap claude N`` profiles), plus the ASKING / THINKING counts. ``None`` when idle."""
    sessions = tuple(getattr(snapshot, "sessions", ()) or ())
    if not sessions:
        return None
    pinned = [s for s in sessions if getattr(s, "pinned", False)]
    followers = [s for s in sessions if not getattr(s, "pinned", False)]
    by_owner: dict[int, int] = {}
    for s in followers:
        o = _owner_of(s)
        if o is not None:
            by_owner[o] = by_owner.get(o, 0) + 1
    owners = sorted(by_owner.items(), key=lambda kv: (-kv[1], kv[0]))
    asking = sum(1 for s in sessions if getattr(s, "awaiting_account_choice", False))
    thinking = sum(1 for s in sessions if getattr(s, "thinking_dropped", False))
    shifted = sum(1 for s in followers if _is_shifted(s))
    n_f, n_p = len(followers), len(pinned)
    parts: list[str] = []
    if n_f:
        noun = "follower" if n_f == 1 else "followers"
        if len(owners) == 1:
            parts.append(f"{n_f} {noun} (#{owners[0][0]})")
        elif owners:
            parts.append(f"{n_f} {noun} ({len(owners)} owners)")
        else:
            parts.append(f"{n_f} {noun}")
    if n_p:
        parts.append(f"{n_p} pinned")
    hub_pill: tuple[str, str, str] | None = None
    if asking:
        hub_pill = (f"{asking} asking", "warn_text", "belkins_warn_pill")
    elif thinking:
        hub_pill = (f"{thinking} thinking lost", "crit_text", "belkins_crit_pill")
    groups = [f"{c} started as #{o}" for o, c in owners]
    tip = [
        f"{n_f} follower(s) on the shared ~/.claude login, {n_p} pinned (isolated bswap claude N profiles)",
    ]
    if groups:
        tip.append("Followers by owner: " + ", ".join(groups))
    if asking:
        tip.append(f"{asking} session(s) asking which account to use (send a message in that terminal)")
    if thinking:
        tip.append(f"{thinking} session(s) lost extended thinking after an organization change")
    if shifted:
        tip.append(f"{shifted} follower(s) now spend a different account than they started on")
    tip.append("Click to open the Claude tab")
    return {
        "followers": n_f,
        "pinned": n_p,
        "owners": owners,
        "groups": groups,
        "asking": asking,
        "thinking": thinking,
        "shifted": shifted,
        "hub_line": " \u00b7 ".join(parts),
        "hub_pill": hub_pill,
        "tip": "\n".join(tip),
    }


def _hooks_label(snapshot: Any) -> tuple[str, bool | None]:
    raw = getattr(snapshot, "hooks_installed", None)
    if raw is None:
        return "Hooks: n/a", None
    return ("Hooks: ON" if raw else "Hooks: OFF"), bool(raw)


def _ownership_guard_bits(snapshot: Any) -> list[tuple[str, str]]:
    """``(label, dot_role)`` for the Shim / Hooks / Dialog strip, read straight off the snapshot
    (the worker fills these; nothing here touches the disk)."""
    shim_raw = getattr(snapshot, "shim_active", None)
    if shim_raw is None:
        shim = ("Shim: n/a", "dead_fill")
    else:
        shim = ("Shim: ON", "belkins_good_fill") if shim_raw else ("Shim: OFF", "belkins_warn_fill")
    h_lbl, h_on = _hooks_label(snapshot)
    hooks = (h_lbl, "dead_fill" if h_on is None else ("belkins_good_fill" if h_on else "belkins_warn_fill"))
    settings = getattr(snapshot, "settings", None) or {}
    dialog_off = bool(_LIVE_SETTINGS.get("account_dialog_off", settings.get("account_dialog_off", False)))
    supported = bool(getattr(snapshot, "account_dialog_off_supported", False))
    if dialog_off:
        dialog = ("Dialog: off", "belkins_warn_fill")
    elif supported:
        dialog = ("Dialog: default", "belkins_good_fill")
    else:
        dialog = ("Dialog: default", "dead_fill")
    return [shim, hooks, dialog]


def _claude_sessions_card(snapshot: Any, actions: ThemeActions | None = None) -> _Card | None:
    """Ownership-aware Active Sessions card on the `\u2728 Claude` tab.

    Each folder row carries ONE status badge, by priority: ``\u26a1 LATCHED`` > ``ASKING`` (the
    ownership dialog is waiting) > ``THINKING`` (extended thinking dropped after an org change)
    > ``\u26a0 ORG SHIFTED`` > ``PINNED #N`` > ``FOLLOWS #N``. ``Restore #N`` (a global switch) is
    offered only when every live follower started as ``#N`` (:func:`_restore_allowed`); otherwise
    the row offers ``Resume #N``, which copies ``bswap claude N -- --resume <id>`` and moves nobody.
    """
    sessions = getattr(snapshot, "sessions", ()) or ()
    if not sessions:
        return None
    card = _Card("belkins_card", "belkins_card_edge", rule="belkins_claude_rule")
    total_sess = len(sessions)
    summary = _ownership_summary(snapshot) or {}

    by_dir: dict[str, list[Any]] = {}
    for s in sessions:
        cwd = str(getattr(s, "cwd", "") or "").strip()
        short_dir = cwd.rstrip("/").split("/")[-1] if cwd else "Workspace"
        by_dir.setdefault(short_dir, []).append((cwd, s))

    def _guard_on() -> bool:
        if "belkins_thinking_guard" in _LIVE_SETTINGS:
            return bool(_LIVE_SETTINGS["belkins_thinking_guard"])
        return bool(snapshot.settings.get("belkins_thinking_guard", True))

    def _toggle_guard() -> None:
        global _LAST_CFG_NOTE
        nxt = not _guard_on()
        _LIVE_SETTINGS["belkins_thinking_guard"] = nxt
        _LAST_CFG_NOTE = "Guard: ON \u2713" if nxt else "Guard: OFF"
        if actions is not None and callable(getattr(actions, "set_setting", None)):
            actions.set_setting("belkins_thinking_guard", nxt)

    def draw_head(pen: Any, y0: float) -> float:
        base = y0 + HEAD_BASE
        symbol(pen, "terminal.fill", X0, base - 4.0, 11.5, "belkins_claude_rule", "semibold")
        tw = text(pen, "Active Sessions", "title", "label", X0 + 18.0, base)
        g_on = _guard_on()
        badge = "\U0001f6e1\ufe0f Guard ON" if g_on else "\U0001f6e1\ufe0f Guard OFF"
        bw = _pill_w(pen, badge)
        pen.pill(
            badge,
            X1 - bw,
            base - 0.5,
            F["tag"][0],
            role="good_text" if g_on else "belkins_cmm_sub",
            bg="belkins_good_pill" if g_on else "belkins_badge_off",
            weight="semibold",
        )
        cnt_s = f"\u00b7  {total_sess}"
        text(pen, cnt_s, "caption_med", "belkins_cmm_sub", X0 + 18.0 + tw + 7.0, base - 0.5)
        return base + HEAD_AFTER

    card.add(
        draw_head,
        key="belkins-claude-sessions-head",
        ax=f"Active Claude CLI Sessions: {total_sess} running. Preserved-Thinking Guard {'ON' if _guard_on() else 'OFF'}",
        tooltip=(
            f"{total_sess} active Claude Code CLI processes across {len(by_dir)} workspaces.\n"
            "Click [\U0001f6e1\ufe0f Guard ON/OFF] to toggle Preserved-Thinking Guard (holds mid-turn proactive switches <=90s, up to 91.5% Fable / 88% proactive buffer, switching cleanly at turn boundary).\n"
            "Tip: Run `bswap claude` in a project to launch an org-locked session that never loses thinking!"
        ),
        action=_toggle_guard,
        keep_open=True,
    )

    # Followers grouped by the seat each STARTED as (F4): the one fact a Restore depends on.
    groups = list(summary.get("groups") or ())
    if groups or summary.get("pinned"):
        n_f, n_p = int(summary.get("followers", 0)), int(summary.get("pinned", 0))
        lines: list[str] = []
        if groups:
            lines.append(f"{n_f} {'follower' if n_f == 1 else 'followers'}: " + ", ".join(groups)
                         + (f" \u00b7 {n_p} pinned" if n_p else ""))
            lines.append(f"{n_f} fol: " + ", ".join(g.replace(" started as ", " as ") for g in groups)
                         + (f" \u00b7 {n_p} pin" if n_p else ""))
            lines.append(f"{n_f} followers \u00b7 {len(groups)} owners" + (f" \u00b7 {n_p} pinned" if n_p else ""))
        else:
            lines.append(f"{n_p} pinned \u00b7 no followers on the shared login")

        def draw_owner_line(pen: Any, y0: float, cands: list[str] = lines) -> float:
            b = y0 + 13.0
            symbol(pen, "person.2.fill", X0 + 1.0, b - 3.6, 9.0, "belkins_cmm_icon", "semibold")
            avail = W_INNER - 18.0
            pick = next((c for c in cands if text_w(pen, c, "caption") <= avail), cands[-1])
            text(pen, pick, "caption", "belkins_cmm_sub", X0 + 16.0, b, maxw=avail)
            return b + 6.0

        card.add(
            draw_owner_line,
            key="belkins-claude-sessions-owners",
            tooltip=str(summary.get("tip") or ""),
            ax=_ax(str(summary.get("tip") or "")),
        )
    card.add(_hair(), key="belkins-claude-sessions-rule")

    active_slot_default = getattr(getattr(snapshot, "active", None), "slot", None)
    pin_fn = getattr(actions, "pin_session_dir", None) if actions is not None else None
    unpin_fn = getattr(actions, "unpin_session_dir", None) if actions is not None else None
    switch_to_fn = getattr(actions, "switch_to", None) if actions is not None else None

    shifted_sess = sum(1 for s in sessions if not getattr(s, "pinned", False) and _is_shifted(s))
    asking_sess = sum(1 for s in sessions if getattr(s, "awaiting_account_choice", False))
    thinking_sess = sum(1 for s in sessions if getattr(s, "thinking_dropped", False))
    affected_sess = sum(
        1
        for s in sessions
        if getattr(s, "awaiting_account_choice", False)
        or getattr(s, "thinking_dropped", False)
        or (not getattr(s, "pinned", False) and _is_shifted(s))
    )
    calm_alerts = affected_sess >= 3
    can_calm_restore = False
    unanimous_owner: int | None = None
    if calm_alerts:
        owners_list = list(summary.get("owners") or ())
        unanimous_owner = owners_list[0][0] if len(owners_list) == 1 else None
        can_calm_restore = bool(
            unanimous_owner is not None
            and _restore_allowed(unanimous_owner, sessions, getattr(snapshot, "fleet_notes", ()))
            and callable(switch_to_fn)
        )
        if can_calm_restore:
            from .. import accounts as _acc_mod

            own_r = next((a for a in (snapshot.accounts or ()) if a.slot == unanimous_owner), None)
            fg_on = bool(snapshot.settings.get("belkins_fable_guard", True))
            if (
                own_r is not None
                and fg_on
                and _acc_mod.fleet_has_fable_accounts(snapshot.accounts or ())
                and _acc_mod.row_lacks_fable_quota(own_r)
            ):
                can_calm_restore = False

        c_parts: list[str] = []
        if shifted_sess:
            c_parts.append(f"{shifted_sess} shifted")
        if asking_sess:
            c_parts.append(f"{asking_sess} asking")
        if thinking_sess:
            c_parts.append(f"{thinking_sess} thinking")
        counts_str = " · ".join(c_parts)
        hint_str = (
            f"click Restore #{unanimous_owner} or run bswap setup"
            if can_calm_restore
            else "run bswap setup to isolate sessions"
        )
        banner_pill_lbl = f"Restore #{unanimous_owner}" if can_calm_restore else "bswap setup"
        banner_pill_bg = "belkins_plan_pill"

        def draw_calm_banner(
            pen: Any,
            y0: float,
            cnts: str = counts_str,
            hint: str = hint_str,
            plbl: str = banner_pill_lbl,
            pbg: str = banner_pill_bg,
        ) -> float:
            pen.rrect(X0, y0 + 4.0, 2.5, 25.0, 1.25, "belkins_warn_fill")
            b1 = y0 + 15.0
            b2 = y0 + 27.5
            pw = _pill_w(pen, plbl)
            pen.pill(plbl, X1 - pw, b1 - 0.5, F["tag"][0], role="belkins_cmm_aqua", bg=pbg, weight="semibold")
            left_x = X0 + 8.5
            avail_top = max(60.0, (X1 - pw - 6.0) - left_x)
            text(pen, cnts, "caption_med", "warn_text", left_x, b1, maxw=avail_top)
            text(pen, hint, "caption", "belkins_cmm_sub", left_x, b2, maxw=max(60.0, X1 - left_x))
            return y0 + 34.0

        def _calm_banner_act(
            do_restore: bool = can_calm_restore,
            target_s: int | None = unanimous_owner,
        ) -> None:
            global _LAST_CFG_NOTE
            if do_restore and target_s is not None and callable(switch_to_fn):
                switch_to_fn(int(target_s))
            else:
                _copy_text("bswap setup", actions)
                _LAST_CFG_NOTE = "Copied `bswap setup` ✓"

        banner_tip = f"{counts_str} — {hint_str}"
        card.add(
            draw_calm_banner,
            key="belkins-claude-sessions-calm-banner",
            ax=_ax(banner_tip),
            tooltip=banner_tip,
            action=_calm_banner_act,
            keep_open=not can_calm_restore,
            **ROW_HL,
        )

    for idx, (short_dir, items) in enumerate(by_dir.items()):
        full_cwd = items[0][0] or short_dir
        has_abs_cwd = full_cwd.startswith("/")
        cnt = len(items)
        objs = [s_obj for _c, s_obj in items]
        any_latched = any(bool(getattr(s_obj, "latched_credits", False)) for s_obj in objs)
        latched_sid = next(
            (
                str(getattr(s_obj, "session_id", "") or "").strip()
                for s_obj in objs
                if bool(getattr(s_obj, "latched_credits", False))
                and str(getattr(s_obj, "session_id", "") or "").strip()
            ),
            "",
        )
        resume_cmd = (
            f"claude --resume {latched_sid}"
            if (latched_sid and _SAFE_SESSION_ID_RE.fullmatch(latched_sid))
            else "claude --resume"
        )
        any_pinned = any(bool(getattr(s_obj, "pinned", False)) for s_obj in objs)
        any_asking = any(bool(getattr(s_obj, "awaiting_account_choice", False)) for s_obj in objs)
        any_thinking = any(bool(getattr(s_obj, "thinking_dropped", False)) for s_obj in objs)
        any_shifted = any(_is_shifted(s_obj) for s_obj in objs) and not any_pinned
        owner_slot = next((_owner_of(s_obj) for s_obj in objs if _owner_of(s_obj) is not None), None)
        pinned_slot = next(
            (getattr(s_obj, "slot", None) for s_obj in objs if getattr(s_obj, "pinned", False)
             and getattr(s_obj, "slot", None) is not None),
            owner_slot,
        )
        pin_target = owner_slot if owner_slot is not None else active_slot_default
        follow_slot = owner_slot if owner_slot is not None else active_slot_default
        own_sid = next(
            (
                str(getattr(s_obj, "session_id", "") or "").strip()
                for s_obj in objs
                if _SAFE_SESSION_ID_RE.fullmatch(str(getattr(s_obj, "session_id", "") or "").strip() or "-!")
            ),
            "",
        )
        owner_resume_cmd = (
            f"bswap claude {owner_slot} -- --resume {own_sid}" if (owner_slot is not None and own_sid)
            else (f"bswap claude {owner_slot}" if owner_slot is not None else "")
        )
        busy_cnt = sum(1 for s_obj in objs if str(getattr(s_obj, "status", "") or "") == "busy")
        restore_ok = _restore_allowed(owner_slot, sessions, getattr(snapshot, "fleet_notes", ()))
        sess_block_ref: list[Block] = []

        # One status badge per row (priority order in the docstring; muted when calm_alerts is active).
        if any_latched:
            status_badge: tuple[str, str, str] | None = ("\u26a1 LATCHED", "belkins_flame_text", "belkins_flame_pill")
            dot_role = "belkins_cmm_coral"
        elif any_asking:
            if calm_alerts:
                lbl_c = f"asking · #{owner_slot}" if owner_slot is not None else "asking"
                status_badge = (lbl_c, "belkins_cmm_sub", "belkins_plan_pill")
                dot_role = "belkins_warn_fill"
            else:
                status_badge = ("ASKING", "warn_text", "belkins_warn_pill")
                dot_role = "belkins_warn_fill"
        elif any_thinking:
            if calm_alerts:
                lbl_c = f"thinking · #{owner_slot}" if owner_slot is not None else "thinking"
                status_badge = (lbl_c, "belkins_cmm_sub", "belkins_plan_pill")
                dot_role = "belkins_warn_fill"
            else:
                status_badge = ("THINKING", "crit_text", "belkins_crit_pill")
                dot_role = "belkins_cmm_coral"
        elif any_shifted:
            if calm_alerts:
                lbl_c = f"shifted · #{owner_slot}" if owner_slot is not None else "shifted"
                status_badge = (lbl_c, "belkins_cmm_sub", "belkins_plan_pill")
                dot_role = "belkins_warn_fill"
            else:
                status_badge = ("\u26a0 ORG SHIFTED", "crit_text", "belkins_crit_pill")
                dot_role = "belkins_cmm_coral"
        elif any_pinned:
            status_badge = (f"PINNED #{pinned_slot}" if pinned_slot is not None else "PINNED",
                            "belkins_cmm_aqua", "belkins_plan_pill")
            dot_role = "belkins_cmm_aqua"
        else:
            status_badge = (f"FOLLOWS #{follow_slot}", "belkins_plan_text", "belkins_plan_pill") if follow_slot is not None else None
            dot_role = "belkins_good_fill"

        def _row_right_pills(
            is_latch: bool = any_latched,
            is_pin: bool = any_pinned,
            is_ask: bool = any_asking,
            is_think: bool = any_thinking,
            is_shift: bool = any_shifted,
            own_s: Any = owner_slot,
            pin_t: Any = pin_target,
            abs_c: bool = has_abs_cwd,
            can_restore: bool = restore_ok,
            own_cmd: str = owner_resume_cmd,
            is_calm: bool = calm_alerts,
            banner_restores: bool = can_calm_restore,
        ) -> list[tuple[str, str, str]]:
            from .. import accounts as _acc_mod

            out_p: list[tuple[str, str, str]] = []
            if is_latch:
                out_p.append(("Copy Resume", "belkins_flame_text", "belkins_flame_pill"))
                return out_p
            own_row = next((a for a in (snapshot.accounts or ()) if a.slot == own_s), None) if own_s is not None else None
            fg_on = bool(snapshot.settings.get("belkins_fable_guard", True))
            fable_fleet = _acc_mod.fleet_has_fable_accounts(snapshot.accounts or ())
            own_ineligible = bool(
                own_row is not None
                and fg_on
                and fable_fleet
                and _acc_mod.row_lacks_fable_quota(own_row)
            )
            restore_pill = (f"Restore #{own_s}", "belkins_cmm_aqua", "belkins_tab_active_glass")
            resume_pill = (f"Resume #{own_s}", "belkins_cmm_aqua", "belkins_plan_pill")
            if is_pin:
                if abs_c and callable(unpin_fn):
                    out_p.append(("Unpin", "belkins_cmm_sub", "belkins_badge_off"))
            elif (is_ask or is_think or is_shift) and own_s is not None and not own_ineligible:
                if is_calm:
                    # Summary banner owns the fleet-wide Restore #N action; keep rows calm.
                    if not banner_restores and own_cmd:
                        out_p.append(resume_pill)
                else:
                    if can_restore and callable(switch_to_fn):
                        out_p.append(restore_pill)
                    elif is_think and abs_c and callable(pin_fn):
                        out_p.append((f"Pin #{own_s}", "belkins_cmm_sub", "belkins_badge_off"))
                    elif own_cmd:
                        out_p.append(resume_pill)
                    if is_shift and abs_c and callable(pin_fn):
                        out_p.append(("\U0001f4cc", "good_text", "belkins_good_pill"))
            elif not (is_ask or is_think or is_shift) and abs_c and pin_t is not None and callable(pin_fn):
                out_p.append((f"Pin #{pin_t}", "belkins_cmm_sub", "belkins_badge_off"))
            return out_p

        right_pills = _row_right_pills()

        def draw_sess_row(
            pen: Any,
            y0: float,
            name_s: str = short_dir,
            n_cnt: int = cnt,
            badge: tuple[str, str, str] | None = status_badge,
            dot: str = dot_role,
            r_pills: list[tuple[str, str, str]] = right_pills,
        ) -> float:
            b = y0 + 17.5
            pen.circle(X0 + 4.0, b - 6.8, 5.6, dot)
            text(pen, str(n_cnt), "caption_med", "belkins_cmm_sub", X1 - 2.0, b, right=True)
            cur_r = X1 - 16.0
            for plbl, prole, pbg in reversed(r_pills):
                pw = _pill_w(pen, plbl)
                pen.pill(plbl, cur_r - pw, b - 0.5, F["tag"][0], role=prole, bg=pbg, weight="semibold")
                cur_r -= pw + 4.5
            status_reserve = (_pill_w(pen, badge[0]) + 8.0) if badge else 0.0
            max_nw = max(48.0, cur_r - (X0 + 16.0) - status_reserve - 6.0)
            nw = text(pen, name_s, "primary_med", "label", X0 + 16.0, b, maxw=max_nw)
            if badge:
                pen.pill(badge[0], X0 + 16.0 + nw + 6.0, b - 0.5, F["tag"][0], role=badge[1], bg=badge[2], weight="semibold")
            return b + 9.5

        row_action: Callable[[], None] | None = None
        row_click_x: Callable[[float], None] | None = None
        default_keep_open = True

        if right_pills:
            def _make_sess_handlers(
                cwd_p: str = full_cwd,
                is_latch: bool = any_latched,
                resume_s: str = resume_cmd,
                own_cmd: str = owner_resume_cmd,
                is_shift: bool = any_shifted,
                own_s: Any = owner_slot,
                pin_t: Any = pin_target,
                r_pills: list[tuple[str, str, str]] = right_pills,
                bref: list[Block] = sess_block_ref,
                urgent: bool = bool(any_latched or any_shifted or any_asking or any_thinking),
            ) -> tuple[Callable[[], None] | None, Callable[[float], None], bool]:
                def _exec_pill(lbl: str) -> None:
                    global _LAST_CFG_NOTE
                    if lbl == "Copy Resume":
                        for blk in bref:
                            blk.keep_open = True
                        _copy_text(resume_s, actions)
                        _LAST_CFG_NOTE = (
                            "Copied `claude --resume \u2026` \u2014 paste in terminal to clear credits latch \u2713"
                        )
                    elif lbl.startswith("Restore #") and own_s is not None and callable(switch_to_fn):
                        for blk in bref:
                            blk.keep_open = False
                        switch_to_fn(int(own_s))
                    elif lbl.startswith("Resume #") and own_cmd:
                        for blk in bref:
                            blk.keep_open = True
                        _copy_text(own_cmd, actions)
                        _LAST_CFG_NOTE = f"Copied `bswap claude {own_s} -- --resume \u2026` \u2713"
                    elif lbl in ("\U0001f4cc",) or lbl.startswith("Pin #"):
                        slot_val = int(own_s if (is_shift or lbl.startswith("Pin #")) and own_s is not None else pin_t)
                        if lbl.startswith("Pin #"):
                            try:
                                slot_val = int(lbl.split("#", 1)[1])
                            except (IndexError, ValueError):
                                pass
                        for blk in bref:
                            blk.keep_open = True
                        if callable(pin_fn):
                            pin_fn(cwd_p, slot_val)
                        _LAST_CFG_NOTE = f"Pinned \u2192 #{slot_val} \u2713"
                    elif lbl == "Unpin" and callable(unpin_fn):
                        for blk in bref:
                            blk.keep_open = True
                        unpin_fn(cwd_p)
                        _LAST_CFG_NOTE = "Unpinned \u2713"

                def _on_cx(click_x: float) -> None:
                    m = _Measure()
                    cur_r = X1 - 16.0
                    for plbl, _pr, _pb in reversed(r_pills):
                        pw = _pill_w(m, plbl)
                        if cur_r - pw - 2.0 <= click_x <= cur_r + 2.0:
                            _exec_pill(plbl)
                            return
                        cur_r -= pw + 4.5
                    # Clicking anywhere on a row that needs recovery defaults to its primary action
                    if urgent and r_pills:
                        _exec_pill(r_pills[0][0])

                def _default_act() -> None:
                    _exec_pill(r_pills[0][0])

                return _default_act, _on_cx, not r_pills[0][0].startswith("Restore #")

            row_action, row_click_x, default_keep_open = _make_sess_handlers()

        if any_latched:
            mode_str = (
                f"\u26a1 Usage-credits latch active! Run `/exit && {resume_cmd}` to reload onto the healthy active seat "
                "(click Copy Resume to copy command)."
            )
        elif any_asking:
            mode_str = (
                f"Claude Code is asking which account to use (this session started as #{owner_slot}). "
                + (f"Restore #{owner_slot} switches the shared login back." if restore_ok
                   else f"Other followers started on other seats, so Restore is withheld: Resume #{owner_slot} "
                        f"copies `bswap claude {owner_slot} -- --resume \u2026` for an isolated relaunch.")
            )
        elif any_thinking:
            mode_str = (
                "Extended thinking was dropped: the conversation crossed into another organization. "
                + (f"Restore #{owner_slot} switches back." if restore_ok
                   else f"Pin #{owner_slot} keeps this folder on its own seat from the next launch.")
            )
        elif any_pinned:
            mode_str = "Org-Pinned profile (immune to global switches; click Unpin to release)"
        elif any_shifted:
            mode_str = (
                f"\u26a0 Organization shifted since session started on slot #{owner_slot}! "
                + (f"Click Restore #{owner_slot} to switch back or \U0001f4cc to org-pin this folder." if restore_ok
                   else f"Followers started on other seats too, so Restore is withheld; Resume #{owner_slot} or \U0001f4cc.")
            )
        else:
            mode_str = (
                f"Follows the shared ~/.claude login (started as #{follow_slot}); protected by Thinking Guard while busy. "
                "Click Pin to lock its org"
            )

        badge_ax = f" \u00b7 {status_badge[0]}" if status_badge else ""
        card.add(
            draw_sess_row,
            key=f"belkins-claude-session-dir-{idx}",
            ax=f"{short_dir}: {cnt} active Claude sessions ({full_cwd}){badge_ax}",
            tooltip=f"{full_cwd}\n{cnt} session(s) ({busy_cnt} busy) \u00b7 {mode_str}\nTip: Run `bswap claude` in this folder to launch an isolated session.",
            action=row_action,
            on_click_x=row_click_x,
            keep_open=default_keep_open,
            block_ref=sess_block_ref,
            **(ROW_HL if row_action is not None else {}),
        )

    # 24 pt Ownership Guard strip: is the shim routing launches, are the hooks firing, and is
    # Claude Code's own cross-account dialog on (default) or opted out. Click -> Settings > Engine.
    guard_bits = _ownership_guard_bits(snapshot)

    def draw_guard_strip(pen: Any, y0: float, bits: list[tuple[str, str]] = guard_bits) -> float:
        b = y0 + 15.5
        x = X0 + 1.0
        for lbl, dot in bits:
            pen.circle(x + 3.0, b - 6.4, 4.6, dot)
            x += 10.0 + text(pen, lbl, "caption_med", "belkins_cmm_sub", x + 10.0, b) + 12.0
        symbol(pen, "gearshape.fill", X1 - 9.0, b - 3.8, 9.5, "belkins_cmm_icon", "semibold")
        return y0 + 24.0

    guard_tip = (
        " \u00b7 ".join(lbl for lbl, _d in guard_bits)
        + "\nShim: the bswap claude/codex shims route new launches to their owner seat"
        "\nHooks: Belkins Claude Code hooks record ownership crossings as they happen"
        "\nDialog: Claude Code's cross-account dialog (default ON; CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG opts out,"
        " it never fixes cross-org thinking)\nClick to open Settings \u25b8 Engine & Updates"
    )

    def _open_engine() -> None:
        set_cfg_subtab("engine")
        set_active_tab("config")

    card.add(
        draw_guard_strip,
        key="belkins-claude-sessions-guard",
        ax=_ax(guard_tip),
        tooltip=guard_tip,
        action=_open_engine,
        keep_open=True,
        **ROW_HL,
    )

    # SPEC-CAPACITY 13.5: the per-session memory, spend and state live on the Mac tab; this card
    # keeps its folder controls and gains one row that goes there, the menu kept open.
    def draw_mac_link(pen: Any, y0: float) -> float:
        b = y0 + 14.0
        symbol(pen, "memorychip", X0, b - 3.6, 9.5, "belkins_cmm_icon", "semibold")
        text(pen, "Memory, spend and state per session", "caption_med", "belkins_cmm_sub", X0 + 16.0, b,
             maxw=X1 - 40.0 - (X0 + 16.0))
        text(pen, "Mac \u25b8", "caption_med", "belkins_cmm_aqua", X1 - 2.0, b, right=True)
        return y0 + 20.0

    card.add(
        draw_mac_link,
        key="belkins-claude-sessions-mac-link",
        ax="Open the Mac tab: memory, spend and state for each session",
        tooltip="Open the Mac tab: each session's account, spend today, memory and state",
        action=lambda: set_active_tab("mac"),
        keep_open=True,
        **ROW_HL,
    )
    card.add(_gap(8.0), key="belkins-claude-sessions-foot")
    return card


# ------------------------------------------ Interactive Tabs, Dex & Shop ---


def _tab_count_s(n: int) -> str:
    """The count a tab carries after its label: nothing at zero, ``99+`` past 99 (a count that
    would not fit is never cut to a wrong number)."""
    return "" if n <= 0 else ("99+" if n > 99 else str(n))


def _tab_bar_block(claude_count: int, codex_count: int, mac_count: int = 0, mac_tip: str = "") -> Block:
    """Spacious 5-tab primary bar (`Hub | Claude | Codex | Mac | AGY`, 336 pt) with a bottom energy bar.

    ``Evo``/``Vault`` live behind the command header's pills and ``Settings`` behind the dock's
    gear, so no pill is narrower than 58 pt and no label ever collides with its symbol. While one
    of those secondary views is open no primary pill is lit, which is what tells the eye it is
    off the main row.

    The Mac tab carries how many sessions need the person now (``needs.count``, SPEC-CAPACITY
    17.4) after its label, in the warning colour, whatever tab is open: the person learns that a
    session waits without opening the Mac tab. Nothing is drawn at zero. *mac_tip* is the
    answer's own sentence, added to the bar's tooltip while the count shows.
    """
    del claude_count, codex_count
    mac_s = _tab_count_s(int(mac_count or 0))
    bar_w = W - 2 * CARD_X
    bounds = _tab_bounds()
    bar_h = 32.0
    total_h = 36.0
    game_icons = {
        "party": "square.grid.2x2.fill",
        "mac": "memorychip",
        "claude": "sparkles",
        "codex": "terminal.fill",
        "antigravity": "atom",
    }

    def paint(pen: Pen, w: float, h: float) -> None:
        _draw_cmm_backdrop(pen, w, h)
        y = 2.5
        fill, edge, _ = _card_surface_roles("belkins_card", "belkins_card_edge", None)
        draw_glass_tile(pen, CARD_X, y, bar_w, bar_h, 9.5, fill, edge)
        pen.rrect(CARD_X + 1.0, y + 1.0, bar_w - 2.0, bar_h - 2.0, 8.5, "belkins_tab_bar")

        try:
            from AppKit import NSBezierPath, NSColor
            from Foundation import NSMakeRect
        except Exception:
            NSBezierPath = None  # type: ignore[assignment]

        active_idx = next((i for i, (tid, _, _, _) in enumerate(bounds) if tid == _ACTIVE_TAB), -1)
        if not isinstance(pen, _Measure) and NSBezierPath is not None:
            NSColor.colorWithSRGBRed_green_blue_alpha_(1.0, 1.0, 1.0, 0.07).setFill()
            for div_i in range(1, len(bounds)):
                if div_i in (active_idx, active_idx + 1):
                    continue
                dx = bounds[div_i][2]
                NSBezierPath.fillRect_(NSMakeRect(dx - 0.25, y + 7.0, 0.5, bar_h - 14.0))

        for tab_id, label, tx, tx1 in bounds:
            seg_w = tx1 - tx
            is_act = _ACTIVE_TAB == tab_id
            accent_role = _TAB_ACCENTS.get(tab_id, "belkins_cmm_aqua")
            if is_act:
                px = tx + 1.5
                py = y + 2.0
                pw = seg_w - 3.0
                ph = bar_h - 4.0
                draw_glass_tile(
                    pen,
                    px,
                    py,
                    pw,
                    ph,
                    7.5,
                    "belkins_tab_active_glass",
                    "belkins_tab_active_edge",
                    stroke_width=0.85,
                )
                if not isinstance(pen, _Measure) and NSBezierPath is not None:
                    NSColor.colorWithSRGBRed_green_blue_alpha_(1.0, 1.0, 1.0, 0.16).setFill()
                    NSBezierPath.fillRect_(NSMakeRect(px + 4.0, py + 0.8, max(2.0, pw - 8.0), 0.9))
                eb_w = max(12.0, pw - 14.0)
                eb_x = px + (pw - eb_w) / 2.0
                eb_y = py + ph - 3.2
                pen.rrect(eb_x, eb_y, eb_w, 2.0, 1.0, accent_role)

            txt_role = "label" if is_act else "belkins_cmm_sub"
            ic_role = (accent_role if tab_id == "antigravity" else "belkins_cmm_aqua") if is_act else "belkins_cmm_icon"
            ic_name = _TAB_ICONS.get(tab_id, game_icons.get(tab_id, "sparkles"))
            fk_lbl = "tab"
            tw_lbl = text_w(pen, label, fk_lbl)
            count_s = mac_s if tab_id == "mac" else ""
            cw = (text_w(pen, count_s, "tab") + 3.0) if count_s else 0.0
            ic_sz = 8.5
            ic_adv = 14.0
            tot_w = ic_adv + tw_lbl + cw
            start_x = tx + max(4.0, (seg_w - tot_w) / 2.0)
            mid_y = y + 15.0
            sw = symbol(pen, ic_name, start_x, mid_y, ic_sz, ic_role, "semibold")
            txt_x = start_x + max(ic_adv, (sw + 4.0) if sw > 0 else ic_adv)
            txt_x = min(txt_x, (tx1 - 3.0) - tw_lbl - cw)
            avail_w = max(10.0, (tx1 - 3.0) - txt_x - cw)
            if count_s:
                text(pen, count_s, "tab", "warn_text", txt_x + tw_lbl + 3.0, y + 18.8)
            text(
                pen,
                label,
                fk_lbl,
                txt_role,
                txt_x,
                y + 18.8,
                maxw=avail_w,
            )

    def on_click_x(click_x: float) -> None:
        clamped = max(CARD_X, min(CARD_X + bar_w - 0.01, float(click_x)))
        for tab_id, _label, x0, x1 in bounds:
            if x0 <= clamped < x1:
                set_active_tab(tab_id)
                return
        set_active_tab(TABS[-1][0])

    def cycle_tab() -> None:
        ids = [t[0] for t in TABS]
        cur = ids.index(_ACTIVE_TAB) if _ACTIVE_TAB in ids else -1
        set_active_tab(ids[(cur + 1) % len(ids)])

    need_s = f"\nMac: {mac_tip}" if mac_s and mac_tip else ""
    return Block(
        total_h,
        paint,
        key="belkins-tab-bar",
        tooltip=(
            "Switch Belkins Command Center tabs (Hub, Claude, Codex, Mac, AGY).\n"
            "Evo & Vault: click Lv / ✦ in the header · Settings: ⚙ in the dock" + need_s
        ),
        ax="Belkins Tabs: Hub, Claude, Codex, Mac, AGY" + (f". Mac: {mac_tip}" if mac_s and mac_tip else ""),
        action=cycle_tab,
        on_click_x=on_click_x,
        keep_open=True,
        no_hover_bg=True,
    )


def _compact_usd_str(val: float) -> str:
    v = float(val or 0.0)
    if v >= 10_000.0:
        return f"${v / 1000.0:.1f}K"
    if v >= 1_000.0:
        return f"${v:,.0f}"
    if v >= 100.0:
        return f"${v:.0f}"
    return format_usd(v)


def _best_bento_switch_row(spec: dict[str, Any] | None) -> dict[str, Any] | None:
    """Return the optimal switch candidate row (`NEXT` / `BEST` tagged first, else first actionable Fable-eligible row)."""
    if not spec:
        return None
    rows = spec.get("rows") or []
    for r in rows:
        if (
            not r.get("disabled")
            and not r.get("no_fable")
            and callable(r.get("action"))
            and any(tag in ("NEXT", "BEST") for tag, _ in (r.get("captions") or ()))
        ):
            return r
    return next(
        (
            r
            for r in rows
            if not r.get("disabled") and not r.get("no_fable") and callable(r.get("action"))
        ),
        None,
    )


def _draw_provider_bento_tile(
    pen: Pen,
    spec: dict[str, Any] | None,
    tx: float,
    ty: float,
    tw: float,
    th: float,
    tile_fill: str,
    tile_edge: str,
    fallback_title: str,
    fallback_icon: str,
    accent_role: str,
) -> None:
    """Render a spacious 164x88pt Game HUD Bento tile with 4 zero-clutter elements and 1-click rotation."""
    fill, edge, _ = _card_surface_roles(tile_fill, tile_edge, None)
    draw_glass_tile(pen, tx, ty, tw, th, 12.0, fill, edge)

    pad_x = 12.5
    ix_left = tx + pad_x
    ix_right = tx + tw - pad_x
    inner_w = max(40.0, ix_right - ix_left)

    # 1. Top-Left: Provider vector icon (warm ember for Claude, cyber-emerald for Codex) + bold title
    b1 = ty + 21.0
    raw_title = spec["title"] if spec else fallback_title
    title = raw_title.replace(" Party", "").replace(" Quota", "") if tw < 190.0 else raw_title
    icon_name = spec["icon"] if spec else fallback_icon
    icon_role = (spec.get("rule") if spec else None) or accent_role or "belkins_cmm_icon"
    symbol(pen, icon_name, ix_left, b1 - 4.0, 13.0, icon_role, "semibold")
    ix_title = ix_left + 18.5
    text(pen, title, "hero_name", "label", ix_title, b1, maxw=78.0)

    if not spec:
        text(pen, "No accounts linked", "caption", "belkins_cmm_sub", ix_left, ty + 42.0, maxw=inner_w)
        luxury_bar(pen, ix_left, ty + 53.0, inner_w, 0.0, "dim", h=3.5, expired=True)
        return

    right_parts = spec.get("right_parts") or []
    room_part = next((p for p in right_parts if "room" in p), "")
    room_short = room_part.replace(" room", "").strip() if room_part else ""

    # 2. Top-Right: Crisp `% free` readout in emerald (>50%), amber (16-50%), or coral (<=15%)
    hero = spec.get("hero")
    raw_pct = hero.get("raw_pct") if hero else None
    has_status = bool(hero and hero.get("status"))
    if raw_pct is not None and not has_status:
        used_pct = max(0.0, min(100.0, float(raw_pct)))
        free_pct = max(0, min(100, int(round(100.0 - used_pct))))
        top_right_s = f"{free_pct}% free"
        if free_pct <= 15:
            top_right_role = "belkins_cmm_coral"
            bar_sev = "crit"
        elif free_pct <= 50:
            top_right_role = "warn_text"
            bar_sev = "warn"
        else:
            top_right_role = "good_text"
            bar_sev = "good"
        bar_pct: float | None = float(free_pct)
        bar_expired = False
    else:
        top_right_s = f"{room_short} ok" if room_short else "—"
        top_right_role = "belkins_cmm_coral" if has_status else "belkins_cmm_sub"
        bar_pct = 0.0
        bar_sev = "crit" if has_status else "dim"
        bar_expired = not has_status

    if top_right_s:
        text(pen, top_right_s, "caption_med", top_right_role, ix_right, b1, right=True)

    # 3. Middle Row: Full-width active account + fleet status (`podol · 3/7 ok`) + 3.5pt progress bar
    b2 = ty + 41.5
    if hero:
        if has_status:
            st_txt, _ = hero["status"]
            mid_s = f"{hero.get('name') or 'Active'} · {st_txt}"
            mid_role = "belkins_cmm_coral"
        else:
            hero_nm = str(hero.get("name") or "Active")
            mid_s = f"{hero_nm} · {room_short} ok" if room_short else hero_nm
            mid_role = "belkins_cmm_sub"
    else:
        mid_s = f"No active · {room_short} ok" if room_short else "No active session"
        mid_role = "belkins_cmm_sub"
    text(pen, mid_s, "caption_med", mid_role, ix_left, b2, maxw=inner_w)

    luxury_bar(
        pen,
        ix_left,
        ty + 53.0,
        inner_w,
        bar_pct,
        bar_sev,
        h=3.5,
        expired=bar_expired,
    )

    # 4. Bottom-Right: Clean borderless 1-click rotation link (`⚡ Switch → calloway`)
    b3 = ty + th - 12.5
    best_r = _best_bento_switch_row(spec)
    if best_r is not None:
        nm = str(best_r.get("name") or "next")
        act_txt = f"⚡ Switch → {nm}"
    else:
        total_c = int(spec.get("total_count") or 1)
        act_txt = f"Fleet ({total_c}) →"
    text(pen, act_txt, "caption_med", "belkins_cmm_aqua", ix_right, b3, right=True, maxw=inner_w)


def _reset_radar_card(
    radar: Any,
    snapshot: Any,
    actions: ThemeActions,
    *,
    expanded: bool = False,
    key_prefix: str = "belkins-hub-radar",
    hide_relogin_advisor: bool = False,
    compact_limit: int = 3,
) -> _Card | None:
    """Unified Minimalist Luxury ``↺ Reset Radar`` card for the Hub tab.

    Every fact appears once: banked Codex credits live in the Codex runway box (not again in
    the header), the next Fable unlock's alias lives on its timeline row (the runway box says
    only *when*), and the re-login advisor stays off the Hub when the provider cards above
    already count the locked seats (``hide_relogin_advisor``).
    """
    if radar is None:
        return None
    events = tuple(getattr(radar, "events", ()) or ())
    credits = getattr(radar, "credits", None)
    cap = getattr(radar, "capacity", None)
    rec = getattr(radar, "recommendation", None)

    live_credits = int(getattr(credits, "live_available", 0) or 0)
    total_credits = int(getattr(credits, "total_available", 0) or 0)
    usable_credits = int(getattr(credits, "total_usable", 0) or 0)
    credit_accounts = tuple(getattr(credits, "accounts", ()) or ())

    fable_free = float(getattr(cap, "claude_fable_free_seats", 0.0) or 0.0)
    fable_total = int(getattr(cap, "claude_fable_total_seats", 0) or 0)
    claude_locked = int(getattr(cap, "claude_locked_relogin_seats", 0) or 0)
    claude_next = getattr(cap, "claude_next_unlock", None)
    codex_free = float(getattr(cap, "codex_free_seats", 0.0) or 0.0)
    codex_total = int(getattr(cap, "codex_total_seats", 0) or 0)
    codex_locked = int(getattr(cap, "codex_locked_relogin_seats", 0) or 0)
    codex_next = getattr(cap, "codex_next_unlock", None)
    perishable_48h = float(getattr(cap, "perishable_seats_48h", 0.0) or 0.0)

    if not events and live_credits <= 0 and fable_total <= 0 and codex_total <= 0:
        return None

    codex_alias_by_slot: dict[int, str] = {}
    for row in getattr(snapshot, "quota_rows", ()) or ():
        if getattr(row, "vendor", "") == "codex":
            al = str(getattr(row, "alias", "") or "").strip()
            if al:
                try:
                    codex_alias_by_slot[int(getattr(row, "slot", 0))] = al
                except (TypeError, ValueError):
                    pass

    card = _Card("belkins_card", "belkins_card_edge", rule="belkins_codex_rule")
    can_expand = len(events) > compact_limit
    toggle_lbl = "Compact" if expanded else "Show all"

    # 1. Header: `↺ Reset Radar` + expandable toggle pill (banked credits live in the Codex box)
    def draw_head(pen: Any, y0: float) -> float:
        base = y0 + HEAD_BASE
        cur_r = X1
        if can_expand:
            tw_tog = _pill_w(pen, toggle_lbl)
            pen.pill(
                toggle_lbl,
                cur_r - tw_tog,
                base - 0.5,
                F["tag"][0],
                role="belkins_cmm_aqua",
                bg="belkins_plan_pill",
                weight="semibold",
            )
            cur_r -= tw_tog + 5.0
        text(pen, "↺ Reset Radar", "title", "label", X0, base, maxw=max(80.0, cur_r - X0 - 4.0))
        return base + HEAD_AFTER - 2.0

    head_tips = [f"Reset Radar · {len(events)} upcoming reset(s)"]
    if live_credits > 0 or total_credits > 0:
        head_tips.append(
            f"Banked reset credits: {live_credits}× live / {total_credits}× total ({usable_credits}× usable now)"
        )
        for ca in credit_accounts:
            ca_alias = str(getattr(ca, "alias", "") or f"#{getattr(ca, 'slot', '?')}")
            ca_avail = int(getattr(ca, "available", 0) or 0)
            ca_usable = int(getattr(ca, "usable", 0) or 0)
            ca_relogin = " [re-login]" if getattr(ca, "needs_relogin", False) else ""
            head_tips.append(f"  · {ca_alias}: {ca_avail}× ({ca_usable}× usable){ca_relogin}")
    if perishable_48h > 0.0:
        head_tips.append(f"Perishable quota <=48h: {perishable_48h:.1f} seat-eq")
    if can_expand:
        head_tips.append("Click to toggle Show all / Compact")

    card.add(
        draw_head,
        key=f"{key_prefix}-head",
        ax=". ".join(head_tips[:2]),
        tooltip="\n".join(head_tips),
        action=toggle_reset_radar_expanded if can_expand else None,
        keep_open=True,
    )

    # 2. Compact 2-pill Fleet Runway Strip (Claude Fable + Codex)
    fable_line1 = f"✦ Fable: {fable_free:.1f}/{fable_total} seats" if fable_total > 0 else "✦ Fable: —"
    if claude_next is not None:
        # The alias is on the timeline row right below; the box says only when.
        fable_line2 = f"🔓 next in {getattr(claude_next, 'countdown_label', '')}".strip()
        fable_line2_role = "good_text"
    elif claude_locked > 0:
        fable_line2 = f"{claude_locked} locked (re-login)"
        fable_line2_role = "warn_text"
    else:
        fable_line2 = "All seats open" if fable_total > 0 else "No Fable seats"
        fable_line2_role = "belkins_cmm_sub"

    codex_line1 = f"◈ Codex: {codex_free:.1f}/{codex_total} seats" if codex_total > 0 else "◈ Codex: —"
    if live_credits > 0 and codex_next is not None:
        codex_line2 = f"↺ {live_credits}× banked · 🔓 {getattr(codex_next, 'countdown_label', '')}".strip()
        codex_line2_role = "good_text" if usable_credits > 0 else "belkins_cmm_aqua"
    elif live_credits > 0:
        codex_line2 = (
            f"↺ {live_credits}× ({usable_credits} usable)"
            if usable_credits > 0
            else f"↺ {live_credits}× banked"
        )
        codex_line2_role = "good_text" if usable_credits > 0 else "belkins_cmm_aqua"
    elif codex_next is not None:
        codex_line2 = f"Next 🔓 {getattr(codex_next, 'alias', '')} {getattr(codex_next, 'countdown_label', '')}".strip()
        codex_line2_role = "good_text"
    elif codex_locked > 0:
        codex_line2 = f"{codex_locked} locked (re-login)"
        codex_line2_role = "warn_text"
    else:
        codex_line2 = "All seats open" if codex_total > 0 else "No Codex seats"
        codex_line2_role = "belkins_cmm_sub"

    def draw_runway(pen: Any, y0: float) -> float:
        gap = 6.0
        pw = (W_INNER - gap) / 2.0
        ph = 37.0
        ly = y0 + 1.0
        rx = X0 + pw + gap
        pen.rrect(X0, ly, pw, ph, 8.0, "belkins_inner_panel", stroke="belkins_inner_edge", stroke_width=0.7)
        pen.rrect(rx, ly, pw, ph, 8.0, "belkins_inner_panel", stroke="belkins_inner_edge", stroke_width=0.7)

        b1 = ly + 14.5
        b2 = ly + 29.0
        inner_max = pw - 14.0
        text(pen, fable_line1, "caption_med", "label", X0 + 7.5, b1, maxw=inner_max)
        text(pen, fable_line2, "tag", fable_line2_role, X0 + 7.5, b2, maxw=inner_max)
        text(pen, codex_line1, "caption_med", "label", rx + 7.5, b1, maxw=inner_max)
        text(pen, codex_line2, "tag", codex_line2_role, rx + 7.5, b2, maxw=inner_max)
        return ly + ph + 5.0

    runway_tip = f"{fable_line1} ({fable_line2})\n{codex_line1} ({codex_line2})\nClick left for Claude tab, right for Codex tab"
    card.add(
        draw_runway,
        key=f"{key_prefix}-runway",
        ax=f"{fable_line1}, {fable_line2}. {codex_line1}, {codex_line2}.",
        tooltip=runway_tip,
        action=lambda: set_active_tab("claude"),
        on_click_x=lambda cx: set_active_tab("claude" if cx < W / 2.0 else "codex"),
        keep_open=True,
    )

    # 3. Upcoming Resets Timeline (top 3 in compact, up to 8 in expanded)
    limit = 8 if expanded else compact_limit
    shown_events = events[:limit]
    if shown_events:
        card.add(_hair(), key=f"{key_prefix}-rule")
        for idx, ev in enumerate(shown_events):
            ev_vendor = str(getattr(ev, "vendor", "claude") or "claude")
            ev_slot = int(getattr(ev, "slot", 0) or 0)
            ev_alias = str(getattr(ev, "alias", "") or f"#{ev_slot}")
            ev_window = str(getattr(ev, "window", "") or "")
            ev_kind = str(getattr(ev, "kind", "upcoming") or "upcoming")
            ev_countdown = str(getattr(ev, "countdown_label", "") or "")
            ev_reset_lbl = str(getattr(ev, "reset_label", "") or "")
            ev_secs = float(getattr(ev, "seconds_until", 0.0) or 0.0)
            ev_disabled = bool(getattr(ev, "disabled", False))
            ev_no_fable = bool(getattr(ev, "no_fable", False))
            ev_active = bool(getattr(ev, "is_active", False))

            time_s = ev_countdown or ev_reset_lbl
            if ev_kind == "unlock":
                p_lbl, p_role, p_bg = "🔓", "good_text", "belkins_good_pill"
            elif ev_kind == "perishable":
                p_lbl, p_role, p_bg = "⏳ USE", "warn_text", "belkins_warn_pill"
            else:
                p_lbl, p_role, p_bg = "↺", "belkins_cmm_sub", "belkins_plan_pill"

            if ev_vendor == "antigravity":
                glyph = "✦"
                glyph_role = "belkins_agy_rule"
            elif ev_vendor == "claude":
                glyph = "✦"
                glyph_role = "belkins_claude_rule"
            else:
                glyph = "◈"
                glyph_role = "belkins_codex_rule"
            short_alias = _short_alias(ev_alias)
            label_s = short_alias
            lbl_role = "belkins_cmm_sub" if (ev_disabled or ev_no_fable) else "label"
            time_role = "good_text" if (ev_kind == "unlock" and ev_secs <= 3_600.0) else "belkins_cmm_sub"

            ev_act: Callable[[], Any] | None = None
            if ev_kind == "perishable" and not ev_disabled and not ev_active and not ev_no_fable:
                if ev_vendor == "claude" and callable(actions.switch_to):
                    ev_act = lambda s=ev_slot: actions.switch_to(s)
                elif ev_vendor == "codex" and callable(actions.switch_codex):
                    target_alias = codex_alias_by_slot.get(ev_slot, ev_alias)
                    if target_alias:
                        ev_act = lambda a=target_alias: actions.switch_codex(a)

            def draw_event_row(
                pen: Any,
                y0: float,
                g: str = glyph,
                gr: str = glyph_role,
                lbl: str = label_s,
                lr: str = lbl_role,
                pl: str = p_lbl,
                pr: str = p_role,
                pb: str = p_bg,
                ts: str = time_s,
                tr: str = time_role,
                win: str = ev_window,
            ) -> float:
                b = y0 + 16.5
                tw_time = text(pen, ts, "num_small", tr, X1, b, right=True, maxw=78.0)
                pw_st = _pill_w(pen, pl)
                pill_x = X1 - tw_time - 6.0 - pw_st
                pen.pill(pl, pill_x, b - 0.5, F["tag"][0], role=pr, bg=pb, weight="semibold")
                gw = text(pen, g, "caption_med", gr, X0 + 2.0, b)
                lx = X0 + 2.0 + gw + 4.5
                lw = text(pen, lbl, "caption_med", lr, lx, b, maxw=max(42.0, pill_x - lx - 6.0))
                # The window name is a quiet suffix: drawn whole when it fits, else left to the tooltip.
                if win:
                    win_s = f"·  {win}"
                    wx = lx + lw + 6.0
                    if wx + text_w(pen, win_s, "caption") <= pill_x - 6.0:
                        text(pen, win_s, "caption", "belkins_cmm_sub", wx, b)
                return b + 9.0

            v_label = (
                "Antigravity"
                if ev_vendor == "antigravity"
                else ("Claude" if ev_vendor == "claude" else "Codex")
            )
            used_s = format_pct(getattr(ev, "used_pct", None))
            free_s = format_pct(getattr(ev, "free_pct", None))
            tip_lines = [
                f"{v_label} · {ev_alias} ({ev_window})",
                f"Used {used_s} · Free {free_s} · Resets {ev_reset_lbl} (in {ev_countdown})",
            ]
            if ev_act is not None:
                tip_lines.append("Click to switch straight onto this seat before quota expires")
            ev_tip = "\n".join(tip_lines)

            card.add(
                draw_event_row,
                key=f"{key_prefix}-ev-{idx}",
                ax=f"{v_label} {ev_alias} {ev_window}: {'unlocks' if ev_kind == 'unlock' else p_lbl} in {ev_countdown}, {ev_reset_lbl}",
                tooltip=ev_tip,
                action=ev_act,
                keep_open=False,
                **(ROW_HL if ev_act is not None else {}),
            )

    # 4. 1-Line Smart Fleet Advisor Strip (when recommendation is actionable)
    rec_kind = str(getattr(rec, "kind", "") or "") if rec is not None else ""
    rec_headline = str(getattr(rec, "headline", "") or "").strip() if rec is not None else ""
    rec_detail = str(getattr(rec, "detail", "") or "").strip() if rec is not None else ""
    if (
        rec_kind in ("burn_perishable", "use_reset_credit", "unlock_soon", "relogin_capacity")
        and rec_headline
        and not (hide_relogin_advisor and rec_kind == "relogin_capacity")
    ):
        adv_style = {
            "use_reset_credit": ("belkins_good_pill", "good_text", "bolt.fill"),
            "burn_perishable": ("belkins_warn_pill", "warn_text", "hourglass"),
            "unlock_soon": ("belkins_good_pill", "good_text", "lock.open.fill"),
            "relogin_capacity": ("belkins_warn_pill", "warn_text", "exclamationmark.triangle.fill"),
        }[rec_kind]
        adv_bg, adv_role, adv_ic = adv_style

        adv_act: Callable[[], Any] | None = None
        adv_keep_open = True
        tv = getattr(rec, "target_vendor", None)
        ts_raw = getattr(rec, "target_slot", None)
        if rec_kind == "burn_perishable" and tv and ts_raw is not None:
            if tv == "claude" and callable(actions.switch_to):
                adv_act = lambda s=int(ts_raw): actions.switch_to(s)
                adv_keep_open = False
            elif tv == "codex" and callable(actions.switch_codex):
                ta = codex_alias_by_slot.get(int(ts_raw), "")
                if ta:
                    adv_act = lambda a=ta: actions.switch_codex(a)
                    adv_keep_open = False
        elif rec_kind == "relogin_capacity":
            adv_act = lambda t=("codex" if tv == "codex" else "claude"): set_active_tab(t)
            adv_keep_open = True

        def draw_advisor(pen: Any, y0: float) -> float:
            ay = y0 + 4.0
            ah = 22.0
            pen.rrect(X0, ay, W_INNER, ah, 6.0, adv_bg)
            symbol(pen, adv_ic, X0 + 7.0, ay + ah / 2.0, 9.5, adv_role, "semibold")
            text(pen, rec_headline, "caption_med", adv_role, X0 + 20.5, ay + 14.5, maxw=W_INNER - 26.0)
            return ay + ah + 3.0

        adv_tip = f"{rec_headline}\n{rec_detail}" if rec_detail else rec_headline
        card.add(
            draw_advisor,
            key=f"{key_prefix}-advisor",
            ax=f"Fleet Advisor: {rec_headline}. {rec_detail}".strip(),
            tooltip=adv_tip,
            action=adv_act,
            keep_open=adv_keep_open,
            **(ROW_HL if adv_act is not None else {}),
        )

    card.add(_gap(6.0), key=f"{key_prefix}-foot")
    return card


def _update_ready_banner_block(
    snapshot: Any,
    actions: ThemeActions,
    *,
    key_prefix: str = "belkins-hub",
) -> Block | None:
    """Sleek 36pt update banner at the top of Hub when a newer release is ready."""
    info = getattr(snapshot, "update_info", None)
    if info is None or not bool(getattr(info, "update_available", False)):
        return None

    brand = str(getattr(info, "brand", "") or APP_BRAND).strip() or APP_BRAND
    cur_ver = str(getattr(info, "current_version", "") or WIDGET_VERSION).strip().lstrip("vV") or WIDGET_VERSION
    latest_ver = str(getattr(info, "latest_version", "") or "").strip().lstrip("vV")
    panel_avail = bool(getattr(info, "panel_update_available", False))
    is_mock = bool(getattr(info, "is_mock", False))
    eng_avail = bool(getattr(info, "engine_update_available", False))
    eng_latest = str(getattr(info, "engine_latest_version", "") or "").strip().lstrip("vV")
    release_url = str(getattr(info, "release_url", "") or "").strip()

    if (panel_avail or is_mock) and latest_ver:
        headline = f"Update Ready · {brand} v{latest_ver}"
    else:
        headline = f"Update Ready · {brand}"

    pill_s = "Update ▸"
    pill_hit_x = X1 - _pill_w(_Measure(), pill_s) - 6.0

    def _run_update() -> None:
        global _LAST_CFG_NOTE
        _LAST_CFG_NOTE = f"Updating {brand}…"
        fn = getattr(actions, "update_app", None)
        if callable(fn):
            fn()

    def _open_notes_or_update() -> None:
        open_fn = getattr(actions, "open_url", None)
        if release_url and callable(open_fn):
            open_fn(release_url)
        else:
            _run_update()

    def on_banner_click(click_x: float) -> None:
        if click_x >= pill_hit_x:
            _run_update()
        else:
            _open_notes_or_update()

    def paint_update_banner(pen: Pen, w: float, h: float) -> None:
        _draw_cmm_backdrop(pen, w, h)
        fill, edge, _ = _card_surface_roles("belkins_card", "belkins_flame_rule", None)
        draw_glass_tile(pen, CARD_X, 2.0, W - 2 * CARD_X, 32.0, 9.0, fill, edge)
        b = 21.8
        symbol(pen, "arrow.down.circle.fill", X0 - 1.0, b - 4.0, 11.5, "belkins_flame_rule", "semibold")
        pw = _pill_w(pen, pill_s)
        pen.pill(
            pill_s,
            X1 - pw,
            b - 0.5,
            F["tag"][0],
            role="belkins_flame_text",
            bg="belkins_flame_pill",
            weight="semibold",
        )
        text(
            pen,
            headline,
            "caption_med",
            "label",
            X0 + 16.5,
            b,
            maxw=max(60.0, (X1 - pw - 6.0) - (X0 + 16.5)),
        )

    tip_lines = [headline]
    if (panel_avail or is_mock) and latest_ver:
        tip_lines.append(f"Current v{cur_ver} → v{latest_ver}")
    elif eng_avail and eng_latest:
        tip_lines.append(f"Current v{cur_ver} · runtime v{eng_latest} available")
    tip_lines.append("Click Update ▸ to run `bswap update`, or click text for release notes.")

    return Block(
        36.0,
        paint_update_banner,
        key=f"{key_prefix}-update-banner",
        ax=f"{headline}. Click Update to install or text to view release notes.",
        tooltip="\n".join(tip_lines),
        action=_run_update,
        on_click_x=on_banner_click,
        keep_open=False,
        no_hover_bg=True,
    )


def _hub_bento_blocks(
    claude_spec: dict[str, Any] | None,
    codex_spec: dict[str, Any] | None,
    snapshot: Any,
    attn: dict[str, Any] | None,
    actions: ThemeActions,
    *,
    view_mode: str = "luxury",
    key_prefix: str = "belkins-hub",
    radar: Any = None,
    density: int = 0,
) -> list[Block]:
    """Build Unified Dual-Party Command Center supporting all 4 Hub View Styles (`luxury`, `detailed`, `bento`, `cleanmymac`).

    ``density`` folds the Hub step by step until it fits the 760 pt budget (see :func:`build`):
    1 tightens card gaps and the spend tiles, 2 shows two Reset Radar rows, 3 one standby seat
    per provider card, 4 one Reset Radar row. Nothing is ever cut mid-word; what folds is in
    the provider tabs, the expanded radar and every tooltip.
    """
    out: list[Block] = []
    upd_banner = _update_ready_banner_block(snapshot, actions, key_prefix=key_prefix)
    if upd_banner is not None:
        out.append(upd_banner)
    tile_gap = 8.0
    tile_w = (W - 2 * CARD_X - tile_gap) / 2.0
    lx0 = CARD_X
    rx0 = CARD_X + tile_w + tile_gap
    companion = companion_from_snapshot(snapshot)

    items = (attn.get("items") or []) if attn else []
    extras = (attn.get("extras") or []) if attn else []
    claude_attn = [it for it in items if it.get("provider") == "Claude"]
    codex_attn = [it for it in items if it.get("provider") == "Codex"]

    urgent_extras = [e for e in extras if not str(e).lower().startswith("last switch")]

    if view_mode == "bento":
        # Mode 3 (`bento`): Side-by-side 2×2 Game Bento Tiles + compact Quest Alert Banner
        if claude_spec or codex_spec:
            best_c = _best_bento_switch_row(claude_spec)
            best_x = _best_bento_switch_row(codex_spec)

            def paint_bento_pair(pen: Pen, w: float, h: float) -> None:
                _draw_cmm_backdrop(pen, w, h)
                _draw_provider_bento_tile(
                    pen,
                    claude_spec,
                    lx0,
                    2.0,
                    tile_w,
                    88.0,
                    "belkins_tile_claude",
                    "belkins_tile_claude_edge",
                    "Claude Party",
                    "sparkles",
                    "belkins_claude_rule",
                )
                _draw_provider_bento_tile(
                    pen,
                    codex_spec,
                    rx0,
                    2.0,
                    tile_w,
                    88.0,
                    "belkins_tile_codex",
                    "belkins_tile_codex_edge",
                    "Codex Party",
                    "terminal.fill",
                    "belkins_codex_rule",
                )

            bento_blk: Block | None = None

            def on_bento_click(click_x: float) -> None:
                if click_x < W / 2.0:
                    if best_c and callable(best_c.get("action")):
                        if bento_blk is not None:
                            bento_blk.keep_open = False
                        best_c["action"]()
                    else:
                        if bento_blk is not None:
                            bento_blk.keep_open = True
                        set_active_tab("claude")
                else:
                    if best_x and callable(best_x.get("action")):
                        if bento_blk is not None:
                            bento_blk.keep_open = False
                        best_x["action"]()
                    else:
                        if bento_blk is not None:
                            bento_blk.keep_open = True
                        set_active_tab("codex")

            ax_parts = []
            if claude_spec:
                ax_parts.append(claude_spec["title"])
            if codex_spec:
                ax_parts.append(f"{codex_spec['title']}: {codex_spec['right']}".strip(": "))
            ax_parts += list(extras)
            bento_blk = Block(
                92.0,
                paint_bento_pair,
                key=f"{key_prefix}-bento-providers",
                ax=". ".join(p for p in ax_parts if p),
                tooltip="\n".join(p for p in ax_parts if p),
                action=lambda: on_bento_click(lx0 + 10.0),
                on_click_x=on_bento_click,
                keep_open=True,
                no_hover_bg=True,
            )
            out.append(bento_blk)

        if items or urgent_extras:
            q_cnt = len(items)
            q_txt = f"{q_cnt} {'account needs' if q_cnt == 1 else 'accounts need'} re-login" if q_cnt else str(urgent_extras[0])
            q_tips = [it["tip"] for it in items] + list(urgent_extras)

            def paint_quest_banner(pen: Pen, w: float, h: float, msg: str = q_txt) -> None:
                _draw_cmm_backdrop(pen, w, h)
                fill, edge, _ = _card_surface_roles("belkins_card", "belkins_card_edge", None)
                draw_glass_tile(pen, CARD_X, 2.0, W - 2 * CARD_X, 32.0, 9.0, fill, edge)
                b = 22.0
                symbol(pen, "exclamationmark.triangle.fill", X0, b - 4.0, 11.0, "belkins_warn_fill", "semibold")
                text(pen, msg, "caption_med", "warn_text", X0 + 16.5, b, maxw=W_INNER - 64.0)
                text(pen, "Fix ▸", "caption_med", "belkins_cmm_aqua", X1, b, right=True)

            out.append(
                Block(
                    36.0,
                    paint_quest_banner,
                    key=f"{key_prefix}-bento-quest",
                    ax=f"Quest Alert: {q_txt}. Click to fix.",
                    tooltip="\n".join(q_tips),
                    action=lambda: set_active_tab("claude" if claude_attn else "codex"),
                    keep_open=True,
                    no_hover_bg=True,
                )
            )
    elif view_mode == "cleanmymac":
        # Mode 4 (`cleanmymac`): CleanMyMac Indigo Glass Protection Banner + Side-by-Side Cyan Action Tiles
        q_cnt = len(items)
        q_tips = [it["tip"] for it in items] + list(extras)

        def paint_cmm_banner(pen: Pen, w: float, h: float) -> None:
            _draw_cmm_backdrop(pen, w, h)
            fill, edge, _ = _card_surface_roles("belkins_card", "belkins_card_edge", None)
            draw_glass_tile(pen, CARD_X, 2.0, W - 2 * CARD_X, 44.0, 11.0, fill, edge)
            b1 = 20.0
            b2 = 35.0
            if q_cnt > 0:
                ic_nm, ic_rl = "exclamationmark.shield.fill", "belkins_cmm_coral"
                hdr_s = f"Action Needed: {q_cnt} {'Account' if q_cnt == 1 else 'Accounts'}"
                sub_s = "Expired or capped credentials in party pool"
                pill_s, pill_r, pill_bg = "Fix Now ▸", "crit_text", "belkins_crit_pill"
            else:
                ic_nm, ic_rl = "checkmark.shield.fill", "belkins_cmm_aqua"
                hdr_s = "Fleet Protected & Ready"
                sub_s = "Auto-Switch active · All active quotas healthy"
                pill_s, pill_r, pill_bg = "Protected ✓", "good_text", "belkins_good_pill"
            symbol(pen, ic_nm, X0, b1 + 3.0, 16.0, ic_rl, "semibold")
            pw = _pill_w(pen, pill_s)
            pen.pill(pill_s, X1 - pw, b1 + 4.5, F["tag"][0], role=pill_r, bg=pill_bg, weight="semibold")
            max_tx = max(60.0, (X1 - pw - 8.0) - (X0 + 24.0))
            text(pen, hdr_s, "primary_med", "label", X0 + 24.0, b1, maxw=max_tx)
            text(pen, sub_s, "caption", "belkins_cmm_sub", X0 + 24.0, b2, maxw=max_tx)

        out.append(
            Block(
                48.0,
                paint_cmm_banner,
                key=f"{key_prefix}-cmm-banner",
                ax="Fleet Protection Status. " + (" ".join(q_tips) if q_tips else "All active quotas healthy."),
                tooltip="\n".join(q_tips) if q_tips else "Fleet Protected & Ready",
                action=lambda: set_active_tab("claude" if claude_attn else "codex"),
                keep_open=True,
                no_hover_bg=True,
            )
        )

        if claude_spec or codex_spec:
            def paint_cmm_pair(pen: Pen, w: float, h: float) -> None:
                _draw_cmm_backdrop(pen, w, h)
                _draw_provider_bento_tile(
                    pen,
                    claude_spec,
                    lx0,
                    2.0,
                    tile_w,
                    88.0,
                    "belkins_tile_claude",
                    "belkins_tile_claude_edge",
                    "Claude Quota",
                    "sparkles",
                    "belkins_cmm_aqua",
                )
                _draw_provider_bento_tile(
                    pen,
                    codex_spec,
                    rx0,
                    2.0,
                    tile_w,
                    88.0,
                    "belkins_tile_codex",
                    "belkins_tile_codex_edge",
                    "Codex Quota",
                    "terminal.fill",
                    "belkins_cmm_aqua",
                )

            ax_cmm = []
            if claude_spec:
                ax_cmm.append(claude_spec["title"])
            if codex_spec:
                ax_cmm.append(f"{codex_spec['title']}: {codex_spec['right']}".strip(": "))
            out.append(
                Block(
                    92.0,
                    paint_cmm_pair,
                    key=f"{key_prefix}-cmm-providers",
                    ax=". ".join(p for p in ax_cmm if p),
                    tooltip="\n".join(p for p in ax_cmm if p),
                    action=lambda: set_active_tab("claude"),
                    on_click_x=lambda cx: set_active_tab("claude" if cx < W / 2.0 else "codex"),
                    keep_open=True,
                    no_hover_bg=True,
                )
            )
    else:
        # Mode 1 (`luxury`, Default) & Mode 2 (`detailed`, Expanded 2-Line Party Command Center)
        expand_all = view_mode == "detailed"
        agy_would_show = bool(
            snapshot.settings.get("antigravity_enabled", True)
            and getattr(snapshot, "antigravity", None) is not None
            and str(getattr(getattr(snapshot, "antigravity", None), "probe_mode", "") or "").lower() != "disabled"
        )
        dense_luxury = bool(view_mode == "luxury" and upd_banner is not None and agy_would_show and radar is not None)
        dense_luxury = dense_luxury or density >= 1
        card_gap = 2.0 if dense_luxury else 4.0
        hub_rows = 1 if density >= 3 else 2
        if urgent_extras and not claude_spec and not codex_spec:
            extra_card = _Card("belkins_card", "belkins_card_edge", rule="belkins_attn_rule")
            for i, line in enumerate(urgent_extras):
                extra_card.add(_attn_extra(line), key=f"{key_prefix}-attn-extra-{i}", tooltip=line, ax=line)
            extra_card.add(_gap(4.0), key=f"{key_prefix}-attn-extra-foot")
            out += extra_card.blocks(card_gap, card_gap)

        if claude_spec:
            out += _provider_card(
                claude_spec,
                claude_attn,
                key_prefix=key_prefix,
                expand_attn=expand_all,
                extra_notes=list(extras),
                hub_rows=hub_rows,
            ).blocks(card_gap, card_gap)

        if codex_spec:
            out += _provider_card(
                codex_spec,
                codex_attn,
                key_prefix=key_prefix,
                expand_attn=expand_all,
                extra_notes=list(extras) if not claude_spec else None,
                hub_rows=hub_rows,
            ).blocks(card_gap, card_gap)

    # 3a. Compact Antigravity & Gemini 4 Glass Strip (36pt, across all 4 Hub views)
    agy_strip = _hub_antigravity_strip_block(snapshot, key_prefix=key_prefix)
    if agy_strip is not None:
        out.append(agy_strip)

    # 3a'. Mac capacity strip (36pt, all 4 Hub views; absent while Capacity is off)
    cap_strip = _hub_capacity_strip_block(snapshot, actions, key_prefix=key_prefix)
    if cap_strip is not None:
        out.append(cap_strip)

    dense_hub = bool(view_mode == "luxury" and upd_banner is not None and agy_strip is not None and radar is not None)
    dense_hub = dense_hub or density >= 1
    radar_gap = 2.0 if dense_hub else 4.0
    compact_limit = 1 if density >= 4 else (2 if density >= 2 else 3)

    # 3b. Unified Fleet Reset Radar Card (compact top-3 + expandable top-8 in-menu!)
    if radar is not None:
        radar_events = tuple(getattr(radar, "events", ()) or ())
        compact_radar = _reset_radar_card(
            radar,
            snapshot,
            actions,
            expanded=False,
            key_prefix=f"{key_prefix}-radar",
            hide_relogin_advisor=bool(items),
            compact_limit=compact_limit,
        )
        if compact_radar is not None:
            compact_blocks = compact_radar.blocks(radar_gap, radar_gap)
            if len(radar_events) > compact_limit:
                for blk in compact_blocks:
                    blk.is_visible = lambda: not _RESET_RADAR_EXPANDED
                out += compact_blocks
                exp_radar = _reset_radar_card(
                    radar,
                    snapshot,
                    actions,
                    expanded=True,
                    key_prefix=f"{key_prefix}-radar-exp",
                    hide_relogin_advisor=bool(items),
                )
                if exp_radar is not None:
                    exp_blocks = exp_radar.blocks(radar_gap, radar_gap)
                    for blk in exp_blocks:
                        blk.is_visible = lambda: bool(_RESET_RADAR_EXPANDED)
                    out += exp_blocks
            else:
                out += compact_blocks

    # 4. Minimalist Side-by-Side Single-Line Telemetry Pills (`Today` & `30d`)
    cost = getattr(snapshot, "cost", None)
    if cost is not None and not getattr(cost, "is_partial", False):
        today_w = getattr(cost, "today", None)
        last7_w = getattr(cost, "last_7d", None)
        last30_w = getattr(cost, "last_30d", None)
        if today_w is not None and last7_w is not None and last30_w is not None:
            usd_today = float(getattr(today_w, "usd", 0.0) or 0.0)
            tok_today = int(getattr(today_w, "total_tokens", 0) or 0)
            usd_7d = float(getattr(last7_w, "usd", 0.0) or 0.0)
            usd_30d = float(getattr(last30_w, "usd", 0.0) or 0.0)
            if usd_30d > 0.0 or tok_today > 0:
                avg_7d = usd_7d / 7.0
                sess_cnt = len(getattr(snapshot, "sessions", ()) or ())
                xp_today = int(getattr(companion, "xp_today", 0) or 0)
                if xp_today >= 1_000_000:
                    xp_str = f"+{xp_today / 1_000_000.0:.1f}M XP"
                elif xp_today >= 1_000:
                    xp_str = f"+{int(round(xp_today / 1000.0))}K XP"
                elif xp_today > 0:
                    xp_str = f"+{xp_today} XP"
                else:
                    xp_str = "+0 XP"

                open_dash = getattr(actions, "open_dashboard", None)
                dash_on = bool(snapshot.settings.get("dashboard_enabled", True))
                dash_act = open_dash if (callable(open_dash) and dash_on) else None

                tel_block_h = 34.0 if dense_hub else 45.0
                tel_pill_h = 28.0 if dense_hub else 38.0
                tel_ty = 2.0 if dense_hub else 3.0
                tel_base_off = 18.0 if dense_hub else 23.5

                def paint_telemetry(
                    pen: Pen,
                    w: float,
                    h: float,
                    ty: float = tel_ty,
                    th: float = tel_pill_h,
                    boff: float = tel_base_off,
                ) -> None:
                    _draw_cmm_backdrop(pen, w, h)
                    b = ty + boff
                    fill, edge, _ = _card_surface_roles("belkins_card", "belkins_card_edge", None)

                    # Left Pill: Today (`⚡ Today est.` · `$388`) - notional API list-price spend (SPEC 4.3)
                    draw_glass_tile(pen, lx0, ty, tile_w, th, 10.0, fill, edge)
                    symbol(pen, "bolt.fill", lx0 + 13.0, b - 3.8, 10.5, "belkins_flame_rule", "semibold")
                    tw_today = text(pen, "Today", "primary_med", "belkins_cmm_sub", lx0 + 28.0, b)
                    text(pen, "est.", "caption", "belkins_cmm_sub", lx0 + 28.0 + tw_today + 4.0, b)
                    text(pen, _compact_usd_str(usd_today), "hero_name", "label", lx0 + tile_w - 14.0, b, right=True)

                    # Right Pill: 30d (`◈ 30d est.` · `$58.1K`)
                    draw_glass_tile(pen, rx0, ty, tile_w, th, 10.0, fill, edge)
                    symbol(pen, "sparkles", rx0 + 13.0, b - 3.8, 10.5, "belkins_cmm_icon", "semibold")
                    tw_30 = text(pen, "30d", "primary_med", "belkins_cmm_sub", rx0 + 28.0, b)
                    text(pen, "est.", "caption", "belkins_cmm_sub", rx0 + 28.0 + tw_30 + 4.0, b)
                    text(pen, _compact_usd_str(usd_30d), "hero_name", "label", rx0 + tile_w - 14.0, b, right=True)

                burn_key = "belkins-party-burn-velocity" if key_prefix == "belkins-hub" else f"{key_prefix}-burn-velocity"
                out.append(
                    Block(
                        tel_block_h,
                        paint_telemetry,
                        key=burn_key,
                        ax=f"Today Burn {format_usd(usd_today)} ({xp_str}), 30d Spend {format_usd(usd_30d)}, 7d average {format_usd(avg_7d)} per day. Estimated at API list prices.",
                        tooltip=f"Today: {format_usd(usd_today)} · {format_tokens(tok_today)} tokens ({xp_str})\n30d: {format_usd(usd_30d)} · {format_usd(avg_7d)}/d avg · {sess_cnt} active CLI sessions\nest. = notional spend at API list prices, not what a subscription bills\nClick to open the full HTML Command Center.",
                        action=dash_act,
                        no_hover_bg=True,
                    )
                )

    return out


# ----------------------------------------- Antigravity & Gemini Models Tab ---

_AGY_PLACEHOLDER_RE = re.compile(r"\bMODEL_PLACEHOLDER_[A-Za-z0-9_]+\b", re.IGNORECASE)
_AGY_EMAIL_RE = re.compile(r"[^\s@<>\"']+@[^\s@<>\"']+\.[^\s@<>\"']+")
_AGY_SECRET_RE = re.compile(r"\b(?:AIza[0-9A-Za-z_\-]{20,}|Bearer\s+\S+)\b", re.IGNORECASE)
_AGY_PLAN_LABELS: dict[str, str] = {
    "auto": "Auto",
    "free": "Free",
    "pro": "Pro",
    "ultra": "Ultra",
    "enterprise": "Ent",
}
_AGY_MONTHS: tuple[str, ...] = (
    "",
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)


def _safe_agy_str(val: Any, *, max_len: int = 100) -> str:
    """Defense-in-depth sanitizer: never render placeholders, emails, or secrets."""
    s = str(val or "").strip()
    if not s or _AGY_PLACEHOLDER_RE.fullmatch(s):
        return ""
    s = _AGY_PLACEHOLDER_RE.sub("", s)
    s = _AGY_EMAIL_RE.sub("", s)
    s = _AGY_SECRET_RE.sub("", s)
    s = " ".join(s.split())
    if len(s) > max_len:
        s = s[: max(1, max_len - 1)].rstrip() + "…"
    return s


def _short_ver(raw: Any) -> str:
    """``'2.35.2'`` -> ``'2.35'``; ``''`` -> ``''``."""
    s = _safe_agy_str(raw, max_len=24).lstrip("vV")
    if not s:
        return ""
    parts = s.split(".")
    return ".".join(parts[:2]) if len(parts) >= 2 else s


def _parse_iso_dep_date(deprecation_date: Any) -> dt.date | None:
    raw = _safe_agy_str(deprecation_date, max_len=24)
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})$", raw)
    if not m:
        return None
    try:
        return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def _agy_sunset_label(deprecation_date: Any, now: float | None = None) -> str:
    raw = _safe_agy_str(deprecation_date, max_len=24)
    if not raw:
        return ""
    dep = _parse_iso_dep_date(raw)
    if dep is not None:
        mon_day = f"{_AGY_MONTHS[dep.month]} {dep.day}"
        if now is not None:
            try:
                today = dt.datetime.fromtimestamp(float(now), tz=dt.timezone.utc).date()
                if dep == today:
                    return "Sunsetting today"
                if dep < today:
                    return f"Retired {mon_day}"
            except (OSError, OverflowError, ValueError):
                pass
        return f"Sunset {mon_day}"
    return f"Sunset {raw}"


def _agy_ctx_label(context_tokens: Any) -> str:
    if context_tokens is None or isinstance(context_tokens, bool):
        return ""
    try:
        n = int(context_tokens)
    except (TypeError, ValueError):
        return ""
    if n <= 0:
        return ""
    if n >= 1_000_000:
        val = n / 1_048_576.0 if n % 1_048_576 == 0 else n / 1_000_000.0
        return f"{int(round(val))}M" if abs(val - round(val)) < 0.05 else f"{val:.1f}M"
    if n >= 1_000:
        return f"{int(round(n / 1_000.0))}K"
    return str(n)


def _agy_reset_countdown(resets_at_epoch: Any, reset_label: Any, now: float) -> str:
    if resets_at_epoch is not None and not isinstance(resets_at_epoch, bool):
        try:
            ep = float(resets_at_epoch)
        except (TypeError, ValueError):
            ep = 0.0
        if math.isfinite(ep) and ep > float(now):
            secs = ep - float(now)
            if secs < 60.0:
                return "↺ <1m"
            if secs < 3_600.0:
                mins = max(1, int(round(secs / 60.0)))
                return "↺ 1h" if mins >= 60 else f"↺ {mins}m"
            if secs < 86_400.0:
                hrs = max(1, int(round(secs / 3_600.0)))
                return "↺ 1d" if hrs >= 24 else f"↺ {hrs}h"
            days = max(1, int(round(secs / 86_400.0)))
            return f"↺ {days}d"
    lbl = _safe_agy_str(reset_label, max_len=24)
    return f"↺ {lbl}" if lbl else ""


def _agy_model_meta(row: Any, now: float | None = None) -> tuple[str, str]:
    """Return ``(meta_text, role)`` for a compact 24pt model matrix row."""
    status = str(getattr(row, "status", "plan_ok") or "plan_ok").lower()
    dep_raw = getattr(row, "deprecation_date", None)
    sunset = _agy_sunset_label(dep_raw, now=now)
    if sunset:
        # Avoid repeating the pill label when pill already displays Sunsetting today / Retired
        if status in ("retired", "sunset_today") or sunset.startswith(("Retired", "Sunsetting")):
            return "", "belkins_cmm_sub"
        return sunset, "warn_text"
    parts: list[str] = []
    ctx = _agy_ctx_label(getattr(row, "context_tokens", None))
    if ctx:
        parts.append(ctx)
    levels = tuple(getattr(row, "thinking_levels", ()) or ())
    if levels:
        top_lvl = _safe_agy_str(levels[-1], max_len=12)
        if top_lvl:
            parts.append(top_lvl)
    elif getattr(row, "tier_badge", None):
        tb = _safe_agy_str(getattr(row, "tier_badge", ""), max_len=12)
        if tb and tb not in ("All", "Pro+"):
            parts.append(tb)
    return " · ".join(parts), "belkins_cmm_sub"


def _agy_status_visual(row: Any, probe_mode: str, now: float | None = None) -> tuple[str, str, str, str]:
    """Return ``(dot_role, pill_label, text_role, bg_role)`` for one model row."""
    status = str(getattr(row, "status", "plan_ok") or "plan_ok").lower()
    raw_lbl = _safe_agy_str(getattr(row, "status_label", ""), max_len=20)
    live_verified = bool(getattr(row, "live_verified", False))
    used_pct = getattr(row, "used_pct", None)
    tier_badge = _safe_agy_str(getattr(row, "tier_badge", ""), max_len=12) or "Pro+"
    dep = _parse_iso_dep_date(getattr(row, "deprecation_date", None))
    today: dt.date | None = None
    if dep is not None and now is not None:
        try:
            today = dt.datetime.fromtimestamp(float(now), tz=dt.timezone.utc).date()
        except (OSError, OverflowError, ValueError):
            today = None

    if status == "retired" or (dep is not None and today is not None and dep < today):
        ret_lbl = f"Retired {_AGY_MONTHS[dep.month]} {dep.day}" if dep is not None else (raw_lbl or "Retired")
        return "belkins_crit_fill", ret_lbl, "crit_text", "belkins_crit_pill"
    if status == "sunset_today" or (
        dep is not None and today is not None and dep == today and status in ("ready", "plan_ok")
    ):
        return "belkins_warn_fill", "Sunsetting today", "warn_text", "belkins_warn_pill"
    if status == "ready":
        if probe_mode in ("live_api", "live_api+cli") and live_verified:
            lbl = "Live API"
        else:
            lbl = raw_lbl or "Ready"
        return "belkins_good_fill", lbl, "good_text", "belkins_good_pill"
    if status == "plan_ok":
        return "belkins_agy_rule", (raw_lbl or "Plan ✓"), "belkins_agy_text", "belkins_agy_pill"
    if status == "warn":
        lbl = f"{int(round(float(used_pct)))}%" if isinstance(used_pct, (int, float)) else (raw_lbl or "Warn")
        return "belkins_warn_fill", lbl, "warn_text", "belkins_warn_pill"
    if status == "capped":
        return "belkins_crit_fill", "Capped", "crit_text", "belkins_crit_pill"
    if status == "degraded":
        return "belkins_warn_fill", "Degraded", "warn_text", "belkins_warn_pill"
    if status == "locked":
        return "dead_fill", (raw_lbl or tier_badge), "belkins_plan_text", "belkins_plan_pill"
    return "belkins_crit_fill", (raw_lbl or "Unavail"), "crit_text", "belkins_crit_pill"


def _agy_model_tooltip(row: Any, now: float | None = None) -> str:
    name = _safe_agy_str(getattr(row, "display_name", ""), max_len=64) or "Gemini Model"
    mid = _safe_agy_str(getattr(row, "model_id", ""), max_len=64)
    st_lbl = _safe_agy_str(getattr(row, "status_label", ""), max_len=24) or str(getattr(row, "status", "") or "")
    lines = [f"{name} ({mid}) · {st_lbl}" if mid else f"{name} · {st_lbl}"]
    ctx = _agy_ctx_label(getattr(row, "context_tokens", None))
    out_ctx = _agy_ctx_label(getattr(row, "output_tokens", None))
    levels = tuple(_safe_agy_str(lv, max_len=12) for lv in (getattr(row, "thinking_levels", ()) or ()) if _safe_agy_str(lv))
    meta_parts: list[str] = []
    if ctx:
        meta_parts.append(f"Context {ctx}")
    if out_ctx:
        meta_parts.append(f"Max out {out_ctx}")
    if levels:
        meta_parts.append("Thinking: " + "/".join(levels))
    if meta_parts:
        lines.append(" · ".join(meta_parts))
    plans = tuple(_AGY_PLAN_LABELS.get(str(p).lower(), str(p).title()) for p in (getattr(row, "plans", ()) or ()))
    if plans:
        lines.append("Plans: " + ", ".join(plans))
    sunset = _agy_sunset_label(getattr(row, "deprecation_date", None), now=now)
    if sunset:
        lines.append(f"Deprecation: {sunset}")
    used = getattr(row, "used_pct", None)
    if isinstance(used, (int, float)) and not isinstance(used, bool):
        lines.append(f"Live bucket used: {format_pct(float(used))}")
    return "\n".join(lines)


def _hub_antigravity_strip_block(
    snapshot: Any,
    *,
    key_prefix: str = "belkins-hub",
) -> Block | None:
    """Compact 36pt Antigravity & Gemini 4 glass strip shown below Claude/Codex on all 4 Hub views."""
    if not bool(snapshot.settings.get("antigravity_enabled", True)):
        return None
    agy = getattr(snapshot, "antigravity", None)
    if agy is None:
        return None
    probe_mode = str(getattr(agy, "probe_mode", "") or "").lower()
    if probe_mode == "disabled":
        return None

    models = [
        m
        for m in (getattr(agy, "models", ()) or ())
        if _safe_agy_str(getattr(m, "display_name", "")) and _safe_agy_str(getattr(m, "model_id", ""))
    ]
    g4 = [m for m in models if getattr(m, "family", "") == "gemini-4" and str(getattr(m, "status", "")).lower() != "retired"]
    total = len(g4)
    ready_cnt = sum(1 for m in g4 if str(getattr(m, "status", "")).lower() == "ready")
    plan_cnt = sum(1 for m in g4 if str(getattr(m, "status", "")).lower() in ("ready", "plan_ok", "sunset_today"))
    capped_cnt = sum(1 for m in g4 if str(getattr(m, "status", "")).lower() == "capped")
    health = getattr(agy, "service_health", None)
    h_status = str(getattr(health, "status", "") or "").lower()

    if h_status == "outage":
        status_phrase = "Outage"
        dot_role = "belkins_crit_fill"
    elif h_status == "degraded":
        status_phrase = "Degraded"
        dot_role = "belkins_warn_fill"
    elif total > 0 and capped_cnt == total:
        status_phrase = "Capped"
        dot_role = "belkins_crit_fill"
    elif ready_cnt > 0:
        status_phrase = f"{ready_cnt}/{total} Ready"
        dot_role = "belkins_good_fill"
    elif total > 0:
        status_phrase = f"{plan_cnt}/{total} ✓"
        dot_role = "belkins_agy_rule"
    else:
        status_phrase = "Catalog"
        dot_role = "belkins_agy_rule"

    act = getattr(agy, "activity", None)
    app_v = _short_ver(getattr(act, "app_version", "")) if act is not None else ""
    ver_suffix = f" · App v{app_v}" if app_v else ""
    label_txt = f"Antigravity · Gemini 4 ({status_phrase}){ver_suffix}"

    def paint_strip(pen: Pen, w: float, h: float) -> None:
        _draw_cmm_backdrop(pen, w, h)
        # Neutral card surface like every sibling: the sapphire lives in the atom and the pill.
        fill, edge, _ = _card_surface_roles("belkins_card", "belkins_card_edge", None)
        draw_glass_tile(pen, CARD_X, 2.0, W - 2 * CARD_X, 32.0, 9.0, fill, edge)
        b = 21.8
        symbol(pen, "atom", X0 - 3.0, b - 4.0, 11.0, "belkins_agy_rule", "semibold")
        pen.circle(X0 + 11.0, b - 6.6, 5.0, dot_role)
        pill_s = "Models ▸"
        pw = _pill_w(pen, pill_s)
        pen.pill(pill_s, X1 + 2.0 - pw, b - 0.5, F["tag"][0], role="belkins_agy_text", bg="belkins_agy_pill", weight="semibold")
        text(
            pen,
            label_txt,
            "caption_med",
            "label",
            X0 + 19.5,
            b,
            maxw=max(60.0, (X1 + 2.0 - pw - 5.0) - (X0 + 19.5)),
        )

    tip_lines = [label_txt]
    if h_status in ("degraded", "outage"):
        hl = _safe_agy_str(getattr(health, "headline", ""), max_len=100)
        if hl:
            tip_lines.append(f"GCP Gemini Health: {hl}")
    tip_lines.append("Click to open the Antigravity & Gemini Models Availability tab")
    tip = "\n".join(tip_lines)

    return Block(
        36.0,
        paint_strip,
        key=f"{key_prefix}-agy-strip",
        ax=f"{label_txt}. Open Antigravity models tab.",
        tooltip=tip,
        action=lambda: set_active_tab("antigravity"),
        keep_open=True,
        no_hover_bg=True,
    )


_COMPACT_STATE_PILL: dict[str, str] = {"running hot": "hot"}
"""Hub strip pill words shortened so the pill never crowds the figure beside it."""


def _slots_phrase(token: str) -> str:
    """``+4`` -> ``4 slots``, ``+1`` -> ``1 slot``; anything else (``mem!``, ``""``) verbatim."""
    m = re.fullmatch(r"\+(\d+)", str(token or "").strip())
    if not m:
        return str(token or "").strip()
    n = int(m.group(1))
    return f"{n} slot" if n == 1 else f"{n} slots"


def _hub_capacity_strip_block(
    snapshot: Any,
    actions: ThemeActions,
    *,
    key_prefix: str = "belkins-hub",
) -> Block | None:
    """Compact 36 pt Mac strip (SPEC-CAPACITY 4.13), modelled on the AGY strip.

    ``Mac · 4 slots · orbit-7c 2.1 GB`` with the state word in a pill
    tinted by the snapshot's severity; every other figure (machine lines,
    every holder, the panel's own footprint) is in the tooltip. One holder only,
    and dropped whole when it would not fit: a figure is never cut mid-number. An
    alarm takes the holder's place on the strip itself (``Mac · 4 slots · node
    vitest · growing fast``), and on a Mac whose state is calm the pill says
    ``runaway`` (or ``over cap``) in the warning tone: this is the default layout, and a
    tooltip is not where a process growing by gigabytes may hide.
    Absent snapshot, absent strip. A failed pass reads "readings unavailable"
    with its notes in the tooltip and draws no figure, and so does a reading the
    control room calls not current (``control.machine_current``, SPEC-CAPACITY 13.8):
    the strip then says ``reading not current`` and keeps no figure. A click
    opens the Mac tab and keeps the menu open (SPEC-CAPACITY 13.5); Activity
    Monitor moved to that tab's machine line.

    A leftover that asks for attention (SPEC-CAPACITY 12.5) takes the alarm's
    place when nothing outranks it (the order is in :func:`themes.capacity_view`:
    the critical state and a runaway that is not itself a leftover come first),
    ``Mac +4 · node vitest · left behind``, and the pill becomes the action:
    ``Stop``, ``Stop 3`` (every proven one), ``stopping…`` (nothing to click) or
    ``Force stop``. A click on the pill asks first (the menu closes for the sheet);
    a click anywhere else on the strip, and Return or VoiceOver when no Stop is
    offered, opens the Mac tab with the menu kept open. No new height: the strip
    stays 36 pt.
    """
    from .. import control as CTL
    from . import _cap_name, capacity_holders_line, capacity_view

    view = capacity_view(getattr(snapshot, "capacity", None))
    if view is None:
        return None
    room = getattr(snapshot, "control", None)
    current = room is None or CTL.machine_current(room)
    stop_act: Callable[[], Any] | None = None
    stop_says = ""
    if view.ok:
        from ..capacity import headroom_token

        token = headroom_token(snapshot.capacity) if current else ""
        alert_beside = view.alert_line or ""
        # One holder, never two: the strip must never cut a figure mid-number (every holder is
        # in the tooltip and on the Mac tab).
        beside = alert_beside or (capacity_holders_line(view, 1) if current else "")
        head_txt = " · ".join(p for p in ("Mac", _slots_phrase(token)) if p)  # no figure when not current
        label_txt = " · ".join(part for part in (head_txt, beside) if part)
        state = view.detail.split(" · ")[-1] if view.detail else ""
        pill_s = (view.alert_word if view.severity == "ok" else "") or state or "Mac"
        pill_s = _COMPACT_STATE_PILL.get(pill_s, pill_s)
        pill_role = SEV_TEXT.get(view.tone, "label")
        pill_bg = {"warn": "belkins_warn_pill", "crit": "belkins_crit_pill"}.get(view.tone, "belkins_good_pill")
        dot_role = SEV_FILL.get(view.tone, "belkins_good_fill")
        if not current:
            # An old reading's state word would be drawn as if it held now: say what is known.
            pill_s, pill_role, pill_bg, dot_role = "not current", "belkins_plan_text", "belkins_plan_pill", "dead_fill"
        if view.leftover_pill:
            pill_s = view.leftover_pill
            pill_role = SEV_TEXT.get("warn", "label")
            pill_bg = "belkins_warn_pill"
            targets = tuple(view.leftover_targets)
            if targets and view.leftover_force:
                target = targets[0]
                force_stop = getattr(actions, "capacity_force_stop", None)
                if callable(force_stop):
                    stop_act = lambda: force_stop(target)  # noqa: E731
                stop_says = f"force stops {_cap_name(target.label)} after asking"
            elif targets:
                stop = getattr(actions, "capacity_stop", None)
                if callable(stop):
                    stop_act = lambda: stop(targets)  # noqa: E731
                stop_says = (f"stops {_cap_name(targets[0].label)} after asking" if len(targets) == 1
                             else f"stops all {len(targets)} left behind after asking")
            else:
                stop_says = "a Stop is under way, nothing to click"
    else:
        label_txt = "Mac · readings unavailable"
        head_txt = label_txt
        alert_beside = ""
        pill_s, pill_role, pill_bg, dot_role = "no reading", "belkins_plan_text", "belkins_plan_pill", "dead_fill"

    tip_lines = [f"Mac: {view.headline}" if current else
                 f"Mac: the last reading is not current (it was: {view.headline})"]
    if view.ok:
        tip_lines += [line for line in view.tooltip.split("\n")[1:] if line]
    listed = False
    for row in view.section_rows():
        if row.group == "leftovers":
            continue
        tip_lines.append(f"{row.left}: {row.right}" if row.right else row.left)
    lefts = view.group("leftovers")
    if lefts:
        tip_lines.append("Leftovers:")
        for row in lefts:
            tip_lines.append(f"  {row.left}: {row.right}" + (f", {row.note}" if row.note else ""))
            listed = listed or str(getattr(row.leftover, "klass", "")) == "listed"
        if listed:
            tip_lines.append("A detached one is stopped with bswap capacity stop <token> "
                             "(bswap capacity orphans lists the tokens).")
    if stop_says:
        tip_lines.append(f"{pill_s}: {stop_says}.")
    tip_lines.append("Click to open the Mac tab" if not stop_says else "Click elsewhere to open the Mac tab")
    tip = "\n".join(tip_lines)

    def paint_strip(pen: Pen, w: float, h: float) -> None:
        _draw_cmm_backdrop(pen, w, h)
        fill, edge, _ = _card_surface_roles("belkins_card", "belkins_card_edge", None)
        draw_glass_tile(pen, CARD_X, 2.0, W - 2 * CARD_X, 32.0, 9.0, fill, edge)
        b = 21.8
        symbol(pen, "memorychip", X0 - 3.0, b - 4.0, 11.0, "belkins_cmm_icon", "semibold")
        pen.circle(X0 + 11.0, b - 6.6, 5.0, dot_role)
        pw = _pill_w(pen, pill_s)
        pen.pill(pill_s, X1 + 2.0 - pw, b - 0.5, F["tag"][0], role=pill_role, bg=pill_bg, weight="semibold")
        max_w = max(60.0, (X1 + 2.0 - pw - 5.0) - (X0 + 19.5))
        shown = label_txt
        if not alert_beside and text_w(pen, shown, "caption_med") > max_w:
            shown = head_txt  # drop the holder whole rather than cut its figure
        text(
            pen,
            shown,
            "caption_med",
            "label",
            X0 + 19.5,
            b,
            maxw=max_w,
        )

    # The menu stays open for the tab switch and closes for a Stop, whose sheet waits for it to
    # close: keep_open is set per click on the block itself, as the footer dock does.
    strip_ref: list[Block] = []

    def open_mac() -> None:
        for blk in strip_ref:
            blk.keep_open = True
        set_active_tab("mac")

    stop_click: Callable[[], None] | None = None
    if stop_act is not None:
        def stop_click(act: Callable[[], Any] = stop_act) -> None:
            for blk in strip_ref:
                blk.keep_open = False
            act()

    on_click_x: Callable[[float], None] | None = None
    if stop_click is not None:
        pill_x0 = X1 + 2.0 - _pill_w(_Measure(), pill_s)

        def on_click_x(click_x: float) -> None:
            # The pill, with the 4 pt of slack every Belkins pill row gives a finger.
            if pill_x0 - 4.0 <= float(click_x) <= X1 + 6.0:
                stop_click()
            else:
                open_mac()

    if stop_says:
        ax = f"{label_txt}. {pill_s} button: {stop_says}. A click elsewhere opens the Mac tab."
    else:
        ax = f"{label_txt}. {pill_s}. Opens the Mac tab."
    block = Block(
        36.0,
        paint_strip,
        key=f"{key_prefix}-cap-strip",
        ax=ax,
        tooltip=tip,
        # Return and VoiceOver press the button the label names; a click goes by where it lands.
        action=stop_click or open_mac,
        on_click_x=on_click_x,
        keep_open=stop_click is None,
        no_hover_bg=True,
    )
    strip_ref.append(block)
    return block


# ------------------------------------------------- Mac tab (SPEC-CAPACITY 13.5) ---
#
# The control room's tab. Every word of a session row, the start-another sentence, the
# helpers line and the fold line come from ``control`` (one spelling for the tab, the native
# menus and the CLI); the machine's figures and the leftover rows come from
# ``themes.capacity_view`` exactly as the Hub strip and section 12 draw them. Nothing here reads
# a clock: a duration is taken at the room's own ``built_at``, so the same room draws the same
# text whenever the menu is rebuilt.

MAC_BUDGET_PT = 760.0
"""The whole menu's height budget (SPEC-CAPACITY 13.5)."""
MAC_ALWAYS_PT = 143.0
"""What every tab shows in the worst case: the full hero 68, the tab bar 35 and the dock 40
(.research/probes/mac-tab-budget.txt). The tab folds as if the full hero were always drawn."""
MAC_ROW_PT = 24.0
MAC_LINE_PT = 20.0
MAC_CAPTION_PT = 14.0
MAC_SENTENCE_LINE_PT = 15.0
MAC_ATTENTION_SHOWN = 4
"""Leftovers that ask for attention drawn one by one before the rest fold behind Stop all."""
_MAC_NEEDS_YOU = ("credits", "limit", "waiting")
_MAC_QUIET = ("idle", "shell")
# A session row's columns, right to left from X1. Measured with _Measure on 4 Dec 2026 at the
# widest texts the cells can give: "background 30m+" 92.0 pt (caption), "1023 MB" 46.1 pt,
# "$99.99+" and "$1,235+" 43.4 pt, "#12" 20.1 pt (num_small). The name gets what is left:
# 75 pt (about 13 characters in secondary_med), 126 pt when the memory column is dropped.
_MAC_COL_STATE = 93.0
_MAC_COL_MEM = 47.0
_MAC_COL_SPEND = 44.0
_MAC_COL_ACCT = 21.0
_MAC_COL_GAP = 4.0
_MAC_NAME_X = X0 + 12.0
_MAC_STATE_DOT = {"credits": "belkins_crit_fill", "limit": "belkins_crit_fill",
                  "waiting": "belkins_warn_fill", "working": "belkins_good_fill"}
_MAC_STATE_TEXT = {"credits": "crit_text", "limit": "crit_text", "waiting": "warn_text"}
_MAC_PLAIN_PILL = ("belkins_plan_text", "belkins_plan_pill")


@dataclass(frozen=True)
class MacFold:
    """How far the Mac tab has folded to fit (SPEC-CAPACITY 13.5's order)."""

    caption: bool = True
    """The column caption over the session rows."""
    hidden: tuple[Any, ...] = ()
    """Session lines folded into ``control.more_line``: idle and shell first, then working."""
    listed: bool = True
    """Listed leftovers drawn one by one (False: one ``+N listed`` line)."""
    attention_all: bool = True
    """Every attention leftover drawn (False: the ones past four fold behind Stop all)."""
    holders: bool = True
    """The holders line drawn (False: its text moves into the machine line's tooltip)."""


def _mac_wrap(text_s: str, fk: str, width: float) -> list[str]:
    """*text_s* in lines no wider than *width*, broken at spaces, measured. Nothing is cut."""
    m = _Measure()
    lines: list[str] = []
    cur = ""
    for word in text_s.split():
        trial = f"{cur} {word}" if cur else word
        if cur and text_w(m, trial, fk) > width:
            lines.append(cur)
            cur = word
        else:
            cur = trial
    if cur:
        lines.append(cur)
    return lines


def _mac_line(text_s: str, role: str = "belkins_cmm_sub", *, fk: str = "caption_med", chevron: bool = False,
              icon: str = "") -> Callable[[Any, float], float]:
    """One 20 pt line of Card A or a fold line."""
    def draw(pen: Any, y0: float) -> float:
        b = y0 + 14.0
        x = X0
        if icon:
            symbol(pen, icon, X0, b - 3.6, 9.5, role, "semibold")
            x = X0 + 14.0
        right = X1 - (12.0 if chevron else 0.0)
        text(pen, text_s, fk, role, x, b, maxw=right - x)
        if chevron:
            symbol(pen, "chevron.right", X1 - 7.0, b - 3.4, 8.0, "belkins_cmm_sub", "semibold")
        return y0 + MAC_LINE_PT

    return draw


def _mac_card_l(actions: ThemeActions, view: Any, fold: MacFold) -> _Card | None:
    """Card L: the leftover rows with their Stop and evidence line exactly as section 12
    built them, a Stop all in the head when several are proven. None without leftovers."""
    from .. import capacity as C
    from . import _card_leftover_row, capacity_row_action, leftover_action

    if view is None or not view.ok:
        return None  # no reading, nothing offered
    lefts = view.group("leftovers")
    if not lefts:
        return None
    card = _Card("belkins_card", "belkins_card_edge", rule="belkins_attn_rule")
    proven = tuple(r.leftover for r in lefts
                   if str(r.leftover.klass) == C.LEFTOVER_PROVEN and leftover_action(r.leftover) == "stop")
    attention = [r for r in lefts if str(r.leftover.klass) in C.LEFTOVER_ATTENTION]
    listed = [r for r in lefts if str(r.leftover.klass) not in C.LEFTOVER_ATTENTION]
    hidden_att = [] if fold.attention_all else attention[MAC_ATTENTION_SHOWN:]
    hidden = {id(r) for r in hidden_att} | (set() if fold.listed else {id(r) for r in listed})
    heading = f"Left behind · {len(lefts)}"
    all_s = f"Stop all {len(proven)}" if len(proven) > 1 else ""
    stop_all = getattr(actions, "capacity_stop", None)

    def draw_head(pen: Any, y0: float) -> float:
        base = y0 + HEAD_BASE
        # The warning mark is for a leftover that asks for attention. Processes that are merely
        # detached get a plain mark: three of them wore the triangle on a real evening.
        if attention:
            symbol(pen, "exclamationmark.triangle.fill", X0, base - 4.0, 11.0, "belkins_attn_rule", "semibold")
        else:
            symbol(pen, "hourglass", X0, base - 4.0, 11.0, "belkins_cmm_sub", "semibold")
        text(pen, heading, "title", "label", X0 + 18.0, base)
        if all_s:
            pw = _pill_w(pen, all_s)
            pen.pill(all_s, X1 - pw, base - 0.5, F["tag"][0], role="warn_text", bg="belkins_warn_pill",
                     weight="semibold")
        return base + HEAD_AFTER

    head_kw: dict[str, Any] = {}
    if all_s and callable(stop_all):
        pill_x0 = X1 - _pill_w(_Measure(), all_s)

        def act_all(targets: tuple[Any, ...] = proven) -> None:
            stop_all(targets)

        def on_head_x(click_x: float) -> None:
            if pill_x0 - 4.0 <= float(click_x) <= X1 + 6.0:
                act_all()

        head_kw = {"action": act_all, "on_click_x": on_head_x, "keep_open": False}
    card.add(draw_head, key="belkins-mac-left-head",
             ax=heading + (f". {all_s} button: stops all {len(proven)} proven after asking." if all_s else ""),
             tooltip=heading + (f"\n{all_s}: stops every proven leftover after asking." if all_s else ""),
             **head_kw)
    card.add(_hair(), key="belkins-mac-left-rule")

    for i, row in enumerate(lefts):
        if id(row) in hidden:
            continue
        act = leftover_action(row.leftover)
        pill_s = {"stop": "Stop", "force": "Force stop"}.get(act, "")
        tip = _card_leftover_row(row, C).tip

        # Evidence decides the pill's tone: orange for a leftover that asks for attention, plain for
        # one that is only detached (the panel cannot tell whether anything still needs it).
        pill_role, pill_bg = (("warn_text", "belkins_warn_pill") if str(row.leftover.klass) in C.LEFTOVER_ATTENTION
                              else _MAC_PLAIN_PILL)

        def draw_left(pen: Any, y0: float, row: Any = row, pill_s: str = pill_s, pill_role: str = pill_role,
                      pill_bg: str = pill_bg) -> float:
            b = y0 + 16.5
            right = X1
            if pill_s:
                pw = _pill_w(pen, pill_s)
                pen.pill(pill_s, X1 - pw, b - 0.5, F["tag"][0], role=pill_role, bg=pill_bg,
                         weight="semibold")
                right = X1 - pw - 6.0
            rw = text(pen, row.right, "caption_med", SEV_TEXT.get(row.tone, "secondary") if row.tone else
                      "belkins_cmm_sub", right, b, right=True, maxw=150.0)
            text(pen, row.left, "secondary_med", "label", X0, b, maxw=max(40.0, right - rw - 6.0 - X0))
            if row.note:
                text(pen, row.note, "caption", "belkins_cmm_sub", X0, b + 14.0, maxw=W_INNER)
                return y0 + MAC_ROW_PT + 14.0
            return y0 + MAC_ROW_PT

        click = capacity_row_action(row, actions)
        card.add(draw_left, key=f"belkins-mac-left-{i}", tooltip=tip,
                 ax=f"{row.left}: {row.right}" + (f", {row.note}" if row.note else "")
                    + (f". {pill_s} button: you are asked first." if pill_s else ""),
                 action=click, keep_open=False, **(ROW_HL if click is not None else {}))

    def fold_tip(rows: list[Any]) -> str:
        return "\n".join(f"{r.left}: {r.right}" + (f", {r.note}" if r.note else "") for r in rows)

    if hidden_att:
        covered = all(r.leftover in proven for r in hidden_att) and bool(all_s)
        more_s = (f"+{len(hidden_att)} more · covered by Stop all" if covered
                  else f"+{len(hidden_att)} more left behind · listed in this line's tooltip")
        card.add(_mac_line(more_s, "warn_text"), key="belkins-mac-left-more", tooltip=fold_tip(hidden_att),
                 ax=more_s)
    if listed and not fold.listed:
        listed_s = f"+{len(listed)} listed · bswap capacity orphans"
        card.add(_mac_line(listed_s), key="belkins-mac-left-listed", ax=listed_s,
                 tooltip=fold_tip(listed) + "\nA detached one is stopped with bswap capacity stop <token> "
                                            "(bswap capacity orphans lists the tokens).")
    card.add(_gap(6.0), key="belkins-mac-l-foot")
    return card


def _mac_off(snapshot: Any) -> bool:
    settings = getattr(snapshot, "settings", None) or {}
    return not bool(settings.get("capacity_enabled", True))


def _card_h(card: _Card | None) -> float:
    return 0.0 if card is None else sum(h for h, _, _ in card.parts)


# ------------------------------------------------ Mac tab: the widget (SPEC-CAPACITY 15.8) ---
#
# The tab opens on an overview (the answer, the memory a person can get back, the disk a person
# can get back, the pages row) and every page starts with a back row and the compact answer.
# Every page is built at each rebuild and shown by the page state (``set_mac_page``), the way
# the AGY tab's sides are: a click that changes the page keeps the menu open and draws no
# stale figure, since every figure comes from the snapshot the blocks were built from.
# Buttons call actions by name with ``getattr`` and a no-op default; a destructive label ends
# with an ellipsis and opens a sheet the app builds from the very rows that drew the button.

MAC_PAGES: tuple[str, ...] = ("overview", "sessions", "worktrees", "wt:safe", "wt:yours", "wt:local",
                              "wt:work", "wt:stay", "memory")
MAC_TAB_PT = MAC_BUDGET_PT - MAC_ALWAYS_PT
"""What the tab's own blocks may take on any page: 760 less the 143 every tab shows."""
MAC_GROUP_ROWS = 12
"""Rows an open worktree group draws at most before ``Show N more``; fewer when they do not fit."""
MAC_HOLDERS_SHOWN = 4
_BTN_H = 24.0
_PILL_H = 20.0
_MAC_MOVES = {"safe": "Move {n} to the Trash…", "yours": "Move {n} made by you or Codex…",
              "local": "Move {n} with their local files…"}
"""The group moves' labels: the effect in the label, an ellipsis because a sheet comes first."""

register_role("mac_on_aqua", (255, 255, 255), (15, 18, 27), hover=(255, 255, 255))
register_role("mac_btn", (8, 114, 90, 0.09), (74, 242, 198, 0.13), hover=(255, 255, 255, 0.22))
register_role("mac_btn_edge", (8, 114, 90, 0.38), (74, 242, 198, 0.42))
register_role("mac_seg_apps", (100, 110, 132, 0.80), (168, 178, 206, 0.82))
register_role("mac_seg_rest", (100, 110, 132, 0.40), (176, 186, 210, 0.56))

def _mac_batch(snap: Any) -> tuple[tuple[int, int] | None, str]:
    """The batch moving now and the group it belongs to, read from the snapshot the blocks are
    built from and never from a click: a click opens a sheet the person may decline, and a batch
    the native menu started was never clicked here. The worker publishes the tier it was asked
    for (``moving_tier``); a batch that names none is the safe group's, the only move a bare
    ask can make (SPEC-CAPACITY 15.4)."""
    moving = getattr(snap, "moving", None)
    if moving is None:
        return None, ""
    return moving, str(getattr(snap, "moving_tier", "") or "") or "safe"


def get_mac_page() -> str:
    return _MAC_PAGE


_CONTAINERS_ASK: Callable[[], Any] | None = None
"""``ThemeActions.containers_read`` of the Memory page of the Mac tab built from the newest
snapshot, when that page has a container row, else ``None``: what an opening of the Memory page
asks (SPEC-CAPACITY 19.3). :func:`build` clears it, so an older build's actions never ask."""

_MAC_BUILT: bool = False
"""Whether the Mac tab was built from the newest snapshot (:func:`build` clears it)."""

_CONTAINERS_PENDING: bool = False
"""An opening seen before the Mac tab was built from the newest snapshot (a click on the Mac tab
builds it a moment later): served once by the tab's builder, while the page is still shown."""


def _containers_page_shown() -> bool:
    return _ACTIVE_TAB == "mac" and _MAC_PAGE == "memory"


def _ask_containers(ask: Callable[[], Any]) -> None:
    try:
        ask()
    except Exception:  # an ask that fails changes no page and draws nothing
        pass


def _containers_opened() -> None:
    """One opening of the Memory page: ask the worker for one read of the containers.

    Called when the Mac page becomes Memory from another page, when the shown tab becomes the
    Mac tab with the Memory page on it, and when the menu opens on both (:func:`menu_opened`).
    A rebuild is never an opening (the menu rebuilds every few seconds; the worker's own bound
    is once a minute) and a click on the page already shown is none. Only while the page is
    shown and has a container row: with no row there is nothing to show the read in. Before the
    Mac tab is built from the newest snapshot the opening is remembered for its builder."""
    global _CONTAINERS_PENDING
    if not _containers_page_shown():
        _CONTAINERS_PENDING = False
        return
    ask = _CONTAINERS_ASK
    if ask is None:
        _CONTAINERS_PENDING = not _MAC_BUILT
        return
    _CONTAINERS_PENDING = False
    _ask_containers(ask)


def _mac_tab_built() -> None:
    """The Mac tab's builder has run from the newest snapshot: serve an opening that came first."""
    global _MAC_BUILT, _CONTAINERS_PENDING
    _MAC_BUILT = True
    pending, _CONTAINERS_PENDING = _CONTAINERS_PENDING, False
    ask = _CONTAINERS_ASK
    if pending and ask is not None and _containers_page_shown():
        _ask_containers(ask)


def menu_opened() -> None:
    """The menu opened (``app``'s menu delegate): an opening of the Memory page when it and the
    Mac tab are the ones shown, since the page stays chosen between openings."""
    _containers_opened()


def set_mac_page(page: str) -> None:
    """Show *page* of the Mac tab; an unknown page is ignored. The Memory page shown from
    another page is an opening of it (:func:`_containers_opened`)."""
    global _MAC_PAGE
    if page in MAC_PAGES:
        was, _MAC_PAGE = _MAC_PAGE, page
        if page == "memory" and was != "memory":
            _containers_opened()


def _mac_page_shown(built: frozenset[str]) -> str:
    """The page drawn now: the chosen one when it was built, else its parent (a group that has
    no row any more opens Worktrees; anything else the overview)."""
    page = _MAC_PAGE
    if page in built:
        return page
    if page.startswith("wt:") and "worktrees" in built:
        return "worktrees"
    return "overview"


def _go(page: str) -> Callable[[], None]:
    return lambda: set_mac_page(page)


def _act(actions: Any, name: str) -> Callable[..., Any]:
    """The action *name*, or a no-op when this build of the app does not have it yet."""
    fn = getattr(actions, name, None)
    return fn if callable(fn) else (lambda *_a, **_k: None)


# ---- the pen: buttons, pills, names ---------------------------------------------------------

class _SubmenuRef(list):
    """A ``block_ref`` that hands its block a native submenu (``submenu_rows``) as the card
    builds it: the app attaches those rows to the block's menu item."""

    def __init__(self, rows: Any, live_rows: Callable[[Any], Any] | None = None) -> None:
        super().__init__()
        self.rows = rows
        self.live_rows = live_rows

    def append(self, blk: Any) -> None:
        blk.submenu_rows = self.rows
        if self.live_rows is not None:
            # The rows made again from a newer snapshot while the menu is open (the app's
            # live fill): a read that ends after the menu opened reaches the open submenu.
            blk.live_rows = self.live_rows
        super().append(blk)


_BTN_ROLES = {
    "filled": ("belkins_cmm_aqua", None, "mac_on_aqua"),
    "quiet": ("mac_btn", "mac_btn_edge", "belkins_cmm_aqua"),
    "plain": ("belkins_plan_pill", "belkins_inner_edge", "belkins_plan_text"),
    "dim": ("belkins_track", None, "belkins_cmm_sub"),
}
"""A button's fill, edge and text: ``filled`` is the one accent action of a screen, ``quiet`` an
outlined action, ``plain`` a neutral one, ``dim`` one that does nothing while a batch runs."""


def _mac_button(pen: Any, label: str, x: float, top: float, kind: str, *, icon: str = "",
                w: float | None = None, h: float = _BTN_H, fk: str = "secondary_med") -> float:
    """A fully round button; returns its width."""
    fill, edge, role = _BTN_ROLES[kind]
    bw = w if w is not None else text_w(pen, label, fk) + 24.0 + (14.0 if icon else 0.0)
    if edge:
        pen.rrect(x, top, bw, h, h / 2.0, fill, stroke=edge, stroke_width=0.8)
    else:
        pen.rrect(x, top, bw, h, h / 2.0, fill)
    tw = text_w(pen, label, fk) + (14.0 if icon else 0.0)
    tx = x + max(10.0, (bw - tw) / 2.0)
    if icon:
        symbol(pen, icon, tx, top + h / 2.0, 10.0, role, "semibold")
        tx += 14.0
    text(pen, label, fk, role, tx, top + h / 2.0 + 4.0, maxw=bw - 20.0 - (14.0 if icon else 0.0))
    return bw


def _pill_btn_w(label: str) -> float:
    return text_w(_Measure(), label, "caption_med") + 20.0


def _row_pill(pen: Any, label: str, mid: float, kind: str = "quiet", x1: float = X1) -> float:
    """A small round button at the right of a row, its middle at *mid*; returns its width."""
    return _mac_button(pen, label, x1 - _pill_btn_w(label), mid - _PILL_H / 2.0, kind, h=_PILL_H, fk="caption_med",
                       w=_pill_btn_w(label))


def _pill_click(label: str, hit: Callable[[], Any], miss: Callable[[], Any] | None = None,
                x1: float = X1) -> Callable[[float], None]:
    """A click on the pill that ends at *x1* runs *hit*; anywhere else *miss* (or nothing)."""
    x0 = x1 - _pill_btn_w(label)

    def on_x(click_x: float) -> None:
        if x0 - 4.0 <= float(click_x) <= x1 + 6.0:
            hit()
        elif miss is not None:
            miss()

    return on_x


def _fit_names(names: list[str], fk: str, width: float | list[float]) -> list[str]:
    """Each name cut to *width* (one for all, or one per name); when two cut names would read the
    same, both keep their ends (``atlas-work-…b6``), so no two rows are ever drawn with the same
    name."""
    m = _Measure()
    widths = list(width) if isinstance(width, list) else [float(width)] * len(names)

    def cut(s: str, tail: int, width: float) -> str:
        if text_w(m, s, fk) <= width:
            return s
        end = s[-tail:] if tail else ""

        def fits(head: int) -> bool:
            return text_w(m, s[:head].rstrip() + "…" + end, fk) <= width

        # The longest head that fits, at least one character. A longer head is never narrower,
        # so a binary search measures about log2(len) prefixes where a step down measured every
        # one (and filled the shared width cache with them).
        lo, hi = 1, max(1, len(s) - tail)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if fits(mid):
                lo = mid
            else:
                hi = mid - 1
        return s[:lo].rstrip() + "…" + end

    out = [cut(n, 0, w) for n, w in zip(names, widths)]
    for tail in (2, 3, 4, 6):
        seen: dict[str, list[int]] = {}
        for i, s in enumerate(out):
            seen.setdefault(s, []).append(i)
        dupes = [i for idx in seen.values() if len(idx) > 1 for i in idx if names[i] != out[i]]
        if not dupes:
            break
        for i in dupes:
            out[i] = cut(names[i], tail, widths[i])
    return out


def _big(pen: Any, s: str, x: float, base: float, size: float, role: str) -> float:
    return pen.text(s, x, base, size, "bold", role, mono=True, rounded=True)


def _mac_head(title: str, icon: str, pill: str = "", pill_tone: str = "", right: str = "") -> Callable[[Any, float], float]:
    def draw(pen: Any, y0: float) -> float:
        base = y0 + HEAD_BASE
        symbol(pen, icon, X0, base - 4.2, 11.5, "belkins_cmm_aqua", "semibold")
        rw = 0.0
        if pill:
            rw = _pill_w(pen, pill)
            role, bg = ({"warn": ("warn_text", "belkins_warn_pill"), "crit": ("crit_text", "belkins_crit_pill"),
                         "good": ("good_text", "belkins_good_pill")}.get(pill_tone, _MAC_PLAIN_PILL))
            pen.pill(pill, X1 - rw, base - 0.5, F["tag"][0] + 1.0, role=role, bg=bg, weight="semibold")
        elif right:
            rw = text(pen, right, "caption_med", "belkins_cmm_sub", X1, base, right=True)
        text(pen, title, "title", "label", X0 + 18.0, base, maxw=X1 - rw - 8.0 - X0 - 18.0)
        return base + HEAD_AFTER

    return draw


def _mac_text_lines(text_s: str, role: str, fk: str = "caption", *, top: float = 13.0, icon: str = "",
                    chevron: bool = False, step: float = MAC_SENTENCE_LINE_PT) -> Callable[[Any, float], float]:
    """*text_s* wrapped at spaces on as many lines as it needs: nothing is cut."""
    x = X0 + (16.0 if icon else 0.0)
    width = X1 - x - (14.0 if chevron else 0.0)
    lines = _glued_wrap(text_s, fk, width) or [text_s]

    def draw(pen: Any, y0: float) -> float:
        if icon:
            symbol(pen, icon, X0, y0 + top - 3.8, 10.0, role, "semibold")
        for i, line in enumerate(lines):
            text(pen, line, fk, role, x, y0 + top + i * step, maxw=width)
        if chevron:
            symbol(pen, "chevron.right", X1 - 7.0, y0 + top - 3.6, 8.5, "belkins_cmm_sub", "semibold")
        return y0 + top + 7.0 + step * (len(lines) - 1)

    return draw


_UNIT_WORDS = frozenset({"GB", "MB", "KB", "TB", "B"})


def _glued_wrap(text_s: str, fk: str, width: float) -> list[str]:
    """:func:`_wt_wrap`, except that a size's unit stays on its figure's line: a break in
    "48.0 / GB" read as two facts. Nothing is cut."""
    chunks: list[str] = []
    for word in text_s.split():
        bare = word.rstrip(".,;:")
        if chunks and bare in _UNIT_WORDS and chunks[-1][-1:].isdigit():
            chunks[-1] += " " + word
        else:
            chunks.append(word)
    m = _Measure()
    lines: list[str] = []
    cur = ""
    for chunk in chunks:
        trial = f"{cur} {chunk}" if cur else chunk
        if cur and text_w(m, trial, fk) > width:
            lines.append(cur)
            cur = chunk
        else:
            cur = trial
    if cur:
        lines.append(cur)
    return lines


def _mac_section(label: str, right: str = "") -> Callable[[Any, float], float]:
    def draw(pen: Any, y0: float) -> float:
        b = y0 + 17.0
        text(pen, label, "caption_med", "belkins_cmm_sub", X0, b, maxw=W_INNER - 80.0)
        if right:
            text(pen, right, "caption_med", "belkins_cmm_sub", X1, b, right=True, maxw=110.0)
        return y0 + 24.0

    return draw


def _mac_back(title: str, back_to: str) -> Callable[[Any, float], float]:
    """A page's back row: a round ``‹ Mac`` (or ``‹ Worktrees``) pill and the page's title.

    A title too wide for the row (the Sessions heading of SPEC-CAPACITY 18.1, ``Sessions · 12 ·
    average 610 MB · largest 1.9 GB``) is never cut: its leading ``·`` parts that fit stay in the
    title and the rest go on one caption line under it, as given."""
    m = _Measure()
    bw0 = text_w(m, back_to, "secondary_med") + 24.0 + 14.0
    avail = X1 - (X0 - 2.0 + bw0 + 10.0)
    head, rest = title, ""
    if text_w(m, title, "title") > avail and title.count(" · ") >= 2:
        # The name and its count stay the title; the figures after them share the line below.
        parts = title.split(" · ")
        head, rest = " · ".join(parts[:2]), " · ".join(parts[2:])

    def draw(pen: Any, y0: float) -> float:
        bw = _mac_button(pen, back_to, X0 - 2.0, y0 + 9.0, "quiet", icon="chevron.left")
        tw = text_w(pen, head, "title")
        left = max(X0 + bw + 10.0, (W - tw) / 2.0)
        text(pen, head, "title", "label", left, y0 + 26.0, maxw=X1 - left)
        if not rest:
            return y0 + 42.0
        rw = text_w(pen, rest, "caption")
        r_left = max(X0 + bw + 10.0, (W - rw) / 2.0)
        text(pen, rest, "caption", "belkins_cmm_sub", r_left, y0 + 41.0, maxw=X1 - r_left)
        return y0 + 50.0

    return draw


def _mac_answer_line(ans: Any) -> Callable[[Any, float], float]:
    """The compact answer under every page's back row, in the state's colour."""
    role = SEV_TEXT.get(ans.tone, "label")

    def draw(pen: Any, y0: float) -> float:
        text(pen, ans.line, "caption_med", role, X0, y0 + 14.0, maxw=W_INNER)
        return y0 + 20.0

    return draw


def _page_card(title: str, back_to: str, back_page: str, ans: Any, page: str) -> _Card:
    """A page's head: its back row, the one-line answer and a rule. Every page is built on every
    rebuild, so the keys carry the page (``mac-back@sessions``): a block key is unique across the
    whole panel."""
    card = _Card("belkins_card", "belkins_card_edge", rule="belkins_cmm_aqua")
    card.add(_mac_back(title, back_to), key=f"mac-back@{page}", action=_go(back_page), keep_open=True,
             ax=f"Back to {back_to}. {title}", tooltip=f"Back to {back_to}", **ROW_HL)
    card.add(_mac_answer_line(ans), key=f"mac-answer-line@{page}", tooltip=ans.tip, ax=ans.tip)
    card.add(_hair(), key=f"mac-back-rule@{page}")
    return card


# ---- the memory bar and its key ---------------------------------------------------------------

def _mac_bar(parts: Any) -> Callable[[Any, float], float]:
    """Sessions, other apps, everything else, then the free part as the empty track, scaled to the
    larger of claimed plus free and the RAM; a tick marks the RAM and says so. When more is
    claimed than the RAM holds the parts run past the tick (the swap figure says the rest)."""
    from . import MEMORY_KEY

    roles = {"sessions": "belkins_cmm_aqua", "other_apps": "mac_seg_apps", "rest": "mac_seg_rest"}

    def draw(pen: Any, y0: float) -> float:
        y = y0 + 6.0
        bh = 12.0
        pen.rrect(X0, y, W_INNER, bh, bh / 2.0, "belkins_track", stroke="belkins_track_edge", stroke_width=0.5)
        if parts.claimed is None or parts.ram is None:
            return y + bh + 8.0
        scale = float(max(parts.claimed + (parts.free or 0), parts.ram))
        if not isinstance(pen, _Measure):
            from AppKit import NSBezierPath, NSGraphicsContext
            from Foundation import NSMakeRect

            NSGraphicsContext.saveGraphicsState()
            try:
                NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
                    NSMakeRect(X0, y, W_INNER, bh), bh / 2.0, bh / 2.0).addClip()
                x = X0
                for key, _label in MEMORY_KEY:
                    n = getattr(parts, key)
                    if key not in roles or not n:
                        continue
                    w = W_INNER * n / scale
                    pen.rrect(x, y, max(w, 1.5), bh, 0.0, roles[key])
                    x += w
            finally:
                NSGraphicsContext.restoreGraphicsState()
        tx = X0 + W_INNER * parts.ram / scale
        pen.rrect(tx - 0.75, y - 3.0, 1.5, bh + 6.0, 0.75, "label")
        text(pen, "RAM", "caption_med", "belkins_cmm_sub", min(X1, tx + 12.0), y + bh + 13.0, right=True)
        return y + bh + 18.0

    return draw


def _mac_key(parts: Any, *, folded: bool = False) -> Callable[[Any, float], float]:
    """The bar's key in two columns, each part's size; a part not read says ``unknown``. Folded
    (overview only), the second column goes into the bar's tooltip and the first sits on one row."""
    from .. import capacity as C
    from . import MEMORY_KEY

    roles = {"sessions": "belkins_cmm_aqua", "other_apps": "mac_seg_apps", "rest": "mac_seg_rest",
             "free": "belkins_track"}
    keys = [MEMORY_KEY[0], MEMORY_KEY[2]] if folded else list(MEMORY_KEY)

    def draw(pen: Any, y0: float) -> float:
        col_w = (W_INNER - 16.0) / 2.0
        for i, (k, name) in enumerate(keys):
            col, row = i % 2, i // 2
            x = X0 + col * (col_w + 16.0)
            b = y0 + 15.0 + row * 20.0
            pen.rrect(x, b - 8.5, 9.0, 9.0, 2.5, roles[k], stroke="belkins_track_edge", stroke_width=0.5)
            v = getattr(parts, k)
            vw = text(pen, C.fmt_size(v) if v is not None else "unknown", "num_small",
                      "label" if v is not None else "belkins_cmm_sub", x + col_w, b, right=True)
            text(pen, name, "caption_med", "label", x + 15.0, b, maxw=col_w - 15.0 - vw - 6.0)
        return y0 + 8.0 + 20.0 * ((len(keys) + 1) // 2)

    return draw


def _mac_key_tip(parts: Any) -> str:
    from .. import capacity as C
    from . import MEMORY_KEY

    lines = [f"{name}: {C.fmt_size(getattr(parts, k)) if getattr(parts, k) is not None else 'unknown'}"
             for k, name in MEMORY_KEY]
    if parts.ram is not None:
        lines.append(f"RAM: {C.fmt_size(parts.ram)}")
    if parts.swap is not None:
        lines.append(f"Swap: {C.fmt_size(parts.swap)}")
    return "\n".join(lines)


def _wall_tone(share: float | None) -> str:
    from .. import capacity as C

    if share is None:
        return ""
    return "crit" if share >= C.WALL_AT else ("warn" if share >= C.WALL_NEAR else "")


# ---- the overview ---------------------------------------------------------------------------

@dataclass(frozen=True)
class MacOverviewFold:
    """The overview's folds, in the order SPEC-CAPACITY 15.8 gives, then (wave 5) the holder line:
    with the needs line under the answer card a running batch of another group (which keeps the
    disk card whole) ran 17 pt past 760, and the biggest holder is also on the Memory page. The
    needs line itself never folds."""

    key_full: bool = True
    idle_two: bool = True
    disk_full: bool = True
    holder: bool = True


def _mac_overview_folds() -> Any:
    fold = MacOverviewFold()
    yield fold
    fold = replace(fold, key_full=False)
    yield fold
    fold = replace(fold, idle_two=False)
    yield fold
    fold = replace(fold, disk_full=False)
    yield fold
    yield replace(fold, holder=False)


def _mac_state_pill(snapshot: Any, room: Any, view: Any) -> tuple[str, str]:
    """The machine's state word for the answer card's head, and its tone."""
    from .. import capacity as C
    from .. import control as CTL

    cap = getattr(snapshot, "capacity", None)
    if view is None:
        return ("off" if _mac_off(snapshot) else "not read"), ""
    if not view.ok:
        return "no reading", ""
    if room is not None and not CTL.machine_current(room) or bool(getattr(cap, "stale", False)):
        return "not current", ""
    return C.STATE_WORDS.get(cap.state, str(cap.state)), {"ok": "good"}.get(view.tone, view.tone)


def _mac_answer_card(snapshot: Any, room: Any, view: Any, parts: Any, ans: Any, fold: MacOverviewFold) -> _Card:
    pill, pill_tone = _mac_state_pill(snapshot, room, view)
    card = _Card("belkins_card", "belkins_card_edge", rule="belkins_cmm_aqua")
    card.add(_mac_head("Start another agent", "memorychip", pill, pill_tone), key="mac-answer-head",
             tooltip=ans.tip, ax=f"Start another agent: {pill}")
    role = SEV_TEXT.get(ans.tone, "label")

    def draw_answer(pen: Any, y0: float) -> float:
        fw = _big(pen, ans.figure, X0, y0 + 38.0, 34.0, role)
        x = X0 + fw + 14.0
        text(pen, ans.words, "primary_med", role, x, y0 + 15.0, maxw=X1 - x)
        for i, reason in enumerate(ans.reasons):
            text(pen, reason[:1].upper() + reason[1:], "secondary", "belkins_cmm_sub", x, y0 + 31.0 + i * 15.0,
                 maxw=X1 - x)
        return y0 + 54.0

    card.add(draw_answer, key="mac-answer", tooltip=ans.tip,
             ax=f"{ans.figure} {ans.words}. " + ". ".join(ans.reasons))
    tip = _mac_key_tip(parts)
    card.add(_mac_bar(parts), key="mac-bar", tooltip=tip, ax=tip.replace("\n", ", "))
    card.add(_mac_key(parts, folded=not fold.key_full), key="mac-key", tooltip=tip)
    tone = _wall_tone(parts.wall)
    if tone:
        from .. import capacity as C

        wall_s = f"{C.wall_pct(parts.wall)}% of the way to where macOS ends processes"
        card.add(_mac_text_lines(wall_s, SEV_TEXT[tone], "caption_med", icon="exclamationmark.triangle.fill"),
                 key="mac-wall", ax=wall_s,
                 tooltip=f"Compressed memory is at {C.wall_pct(parts.wall)}% of what macOS allows; at the limit "
                         "macOS starts ending processes.")
    if view is not None and view.ok:
        # A runaway is an alarm the person must see on the first screen; one that is also a
        # leftover is drawn once, as the leftover line that can stop it.
        cap = getattr(snapshot, "capacity", None)
        lefts = {(int(lf.pid), int(lf.start_us)) for lf in tuple(getattr(cap, "leftovers", ()) or ())}
        for i, (row, run) in enumerate(zip(view.group("runaways"), tuple(getattr(cap, "runaways", ()) or ()))):
            if (int(run.pid), int(run.start_us)) in lefts:
                continue
            run_s = f"Runaway: {row.left} · {row.right}"
            card.add(_mac_text_lines(run_s, "warn_text", "caption_med", icon="exclamationmark.triangle.fill"),
                     key=f"mac-runaway-{i}", tooltip=row.tip, ax=run_s)
    if view is not None:
        for i, row in enumerate(view.group("note")):
            card.add(_mac_text_lines(row.left, "warn_text", "caption_med", icon="exclamationmark.triangle.fill"),
                     key=f"mac-note-{i}", tooltip=row.left, ax=row.left)
    card.add(_gap(6.0), key="mac-answer-foot")
    return card


def _mac_needs_card(snapshot: Any) -> _Card | None:
    """The needs-you sentence under the answer card (SPEC-CAPACITY 17.4), in the model's own
    words: the warning colour while something needs the person now, quiet when only blocked
    sessions are left, absent when the sentence is empty. A click opens Sessions, where each row
    says what it needs. It never folds: it is the answer to "which session needs me"."""
    from . import mac_needs, needs_count, needs_sentence

    needs = mac_needs(snapshot)
    sentence = needs_sentence(needs)
    if not sentence:
        return None
    role = "warn_text" if needs_count(needs) > 0 else "belkins_cmm_sub"
    card = _Card("belkins_card", "belkins_card_edge", rule="belkins_cmm_aqua")
    card.add(_mac_text_lines(sentence, role, "caption_med", top=17.0, icon="hand.raised.fill", chevron=True),
             key="mac-needs", action=_go("sessions"), keep_open=True, ax=sentence + ". Opens Sessions.",
             tooltip=sentence + "\nOpens Sessions: each row says what it needs.", **ROW_HL)
    card.add(_gap(4.0), key="mac-needs-foot")
    return card


def _mac_gain(savers: dict[str, Any]) -> tuple[str, str]:
    """The figure the person gets back and what it comes from, from the savers alone."""
    from .. import capacity as C

    shown = [s for k, s in savers.items() if k in ("idle_sessions", "leftovers")]
    known = [int(s.bytes) for s in shown if s.bytes is not None]
    floor = len(known) < len(shown) or any(str(s.figure).startswith("at least") for s in shown)
    figure = (("at least " if floor else "") + C.fmt_size(sum(known))) if known else "size unknown"
    what = []
    if "idle_sessions" in savers:
        what.append(savers["idle_sessions"].title)
    if "leftovers" in savers:
        n = savers["leftovers"].title.split(" ", 1)[0]
        what.append(f"{n} left behind")
    return figure, " and ".join(what)


def _mac_gain_card(snapshot: Any, actions: Any, room: Any, view: Any, parts: Any, fold: MacOverviewFold,
                   current: bool) -> _Card:
    """Memory you can get back: idle sessions that can be ended, what was left behind, the gain;
    one line naming the biggest holder when there is nothing."""
    from .. import capacity as C
    from .. import control as CTL
    from . import app_offer_for, holder_tip, leftover_action, mac_ends, mac_savers, memory_holders

    cap = getattr(snapshot, "capacity", None)
    savers = {str(s.key): s for s in mac_savers(room)}
    holders = memory_holders(cap, 1) if current else ()
    card = _Card("belkins_card", "belkins_card_edge", rule="belkins_cmm_aqua")
    if not savers:
        if view is None or not view.ok or not current:
            line_s, tip = "Memory not read yet", "The Mac's memory has not been read, or the reading is old."
        elif holders:
            h = holders[0]
            line_s = f"Nothing to end now · holding most: {h.title} {C.fmt_size(h.bytes)}"
            tip = holder_tip(h, app_offer_for(h, getattr(snapshot, "apps", ()) or ()))
        else:
            line_s, tip = "Nothing to end now", "No idle session can be ended and nothing was left behind."
        card.add(_mac_text_lines(line_s, "belkins_cmm_sub", "caption_med", top=17.0, icon="memorychip"),
                 key="mac-gain-none", tooltip=tip, ax=line_s)
        card.add(_gap(4.0), key="mac-gain-foot")
        return card
    card.add(_mac_head("Memory you can get back", "memorychip"), key="mac-gain-head")
    figure, what = _mac_gain(savers)

    def draw_gain(pen: Any, y0: float) -> float:
        w = text(pen, figure, "hero_big", "belkins_cmm_aqua", X0, y0 + 22.0)
        text(pen, "from " + what, "secondary", "belkins_cmm_sub", X0 + w + 8.0, y0 + 21.0, maxw=W_INNER - w - 8.0)
        return y0 + 30.0

    gain_tip = f"{figure} from {what}"
    if holders and not fold.holder:
        gain_tip += f"\nHolding most: {holders[0].title} {C.fmt_size(holders[0].bytes)}"
    card.add(draw_gain, key="mac-gain", ax=f"{figure} from {what}", tooltip=gain_tip)
    end = _act(actions, "session_end")
    ends = mac_ends(room) if "idle_sessions" in savers else ()
    shown = ends[: (2 if fold.idle_two and len(ends) <= 2 else 1)] if ends else ()
    at = float(room.built_at) if room is not None else 0.0
    names = _fit_names([CTL.row_cells(ln, at=at)[0] for ln in shown], "secondary_med", W_INNER - 150.0)
    for i, (line, name) in enumerate(zip(shown, names)):
        word = CTL.row_cells(line, at=at)[4]
        mem = CTL.row_cells(line, at=at)[3]

        def draw_idle(pen: Any, y0: float, name: str = name, word: str = word, mem: str = mem) -> float:
            mid = y0 + 14.0
            pw = _row_pill(pen, "End…", mid, "quiet")
            r = X1 - pw - 8.0
            ww = text(pen, word, "caption", "belkins_cmm_sub", r, mid + 4.0, right=True, maxw=80.0)
            mw = text(pen, mem, "num_small", "label", r - ww - 8.0, mid + 4.0, right=True, maxw=56.0)
            text(pen, name, "secondary_med", "label", X0, mid + 4.0, maxw=r - ww - mw - 16.0 - X0)
            return y0 + 28.0

        hit = (lambda ln=line: end(ln))
        card.add(draw_idle, key=f"mac-gain-idle-{i}", action=hit, on_click_x=_pill_click("End…", hit),
                 keep_open=False, ax=f"{name}, {word}, {mem}. End button: you are asked first.",
                 tooltip=f"{CTL.row_tip(line, at=at)}\nEnd: you are asked first. Its conversation is saved.")
    more = len(ends) - len(shown)
    if more > 0:
        more_s = f"+{more} more idle can be ended"
        card.add(_mac_text_lines(more_s, "belkins_cmm_aqua", "caption_med", chevron=True), key="mac-gain-more",
                 action=_go("sessions"), keep_open=True, ax=more_s + ". Opens Sessions.",
                 tooltip=more_s + ": open Sessions to choose", **ROW_HL)
    left = savers.get("leftovers")
    if left is not None:
        lefts = tuple(getattr(cap, "leftovers", ()) or ())
        stoppable = tuple(lf for lf in lefts if leftover_action(lf) == "stop")
        left_s = f"{len(lefts)} left behind" + (f" · {left.figure}" if left.figure else "")
        stop = _act(actions, "capacity_stop")

        def draw_left(pen: Any, y0: float, left_s: str = left_s, can: bool = bool(stoppable)) -> float:
            mid = y0 + 14.0
            r = X1
            if can:
                r -= _row_pill(pen, "Stop…", mid, "quiet") + 8.0
            text(pen, left_s, "secondary_med", "label", X0, mid + 4.0, maxw=r - X0)
            return y0 + 28.0

        kw: dict[str, Any] = {}
        if stoppable:
            hit_l = (lambda t=stoppable: stop(t))
            kw = {"action": hit_l, "on_click_x": _pill_click("Stop…", hit_l), "keep_open": False}
        card.add(draw_left, key="mac-gain-left", ax=left_s + (". Stop button: you are asked first." if stoppable else ""),
                 tooltip="Processes left behind by sessions that ended.\n" + "\n".join(
                     f"{lf.label}: {C.fmt_size(lf.footprint)}" for lf in lefts), **kw)
    if parts.over is not None:
        far = f"about {C.fmt_size(parts.over)} more is claimed than the Mac holds; this gives back {figure}"
        card.add(_mac_text_lines(far[:1].upper() + far[1:], "belkins_cmm_sub", "caption"), key="mac-gain-far", ax=far,
                 tooltip=far)
    if holders and fold.holder:
        h = holders[0]
        hold_s = f"Holding most: {h.title} {C.fmt_size(h.bytes)}"
        card.add(_mac_text_lines(hold_s, "belkins_cmm_sub", "caption_med"), key="mac-gain-holder",
                 tooltip=holder_tip(h, app_offer_for(h, getattr(snapshot, "apps", ()) or ())), ax=hold_s)
    card.add(_gap(6.0), key="mac-gain-foot")
    return card


def _mac_moving_parts(card: _Card, actions: Any, moving: tuple[int, int], key: str) -> None:
    """``Moving 4 of 32``, a bar and a Stop pill; Stop ends the batch after the folder in hand."""
    done, total = int(moving[0]), max(1, int(moving[1]))
    stop = _act(actions, "worktree_trash_stop")
    run_s = f"Moving {done} of {total}"

    def draw_run(pen: Any, y0: float) -> float:
        mid = y0 + 15.0
        _row_pill(pen, "Stop", mid, "plain")
        text(pen, run_s, "primary_med", "label", X0, mid + 4.5, maxw=W_INNER - 70.0)
        pen.bar(X0, y0 + 32.0, W_INNER, 6.0, 100.0 * min(done, total) / total, "belkins_cmm_aqua", "belkins_track")
        text(pen, "Stop ends it after the folder in hand", "caption", "belkins_cmm_sub", X0, y0 + 54.0, maxw=W_INNER)
        return y0 + 62.0

    hit = (lambda: stop())
    card.add(draw_run, key=key, action=hit, on_click_x=_pill_click("Stop", hit), keep_open=True,
             ax=f"{run_s}. Stop button: ends it after the folder in hand.",
             tooltip=f"{run_s}\nStop ends it after the folder in hand; each folder is checked again before it moves.")


def _mac_move_button(card: _Card, actions: Any, tier: str, rows: tuple[Any, ...], kind: str, key: str,
                     moving: Any) -> None:
    """One group's move: a full-width button that asks first, with exactly the rows that drew it.
    While a batch runs it is dimmed and does nothing."""
    label = _MAC_MOVES[tier].format(n=len(rows))
    if moving is not None:
        kind = "dim"
    trash = _act(actions, "worktree_trash_tier")

    def draw(pen: Any, y0: float) -> float:
        _mac_button(pen, label, X0, y0 + 6.0, kind, icon="trash", w=W_INNER if kind == "filled" else None)
        return y0 + 6.0 + _BTN_H + 6.0

    kw: dict[str, Any] = {}
    if moving is None:
        # Nothing is remembered here: the app asks first, and which group moves is published by
        # the worker with the batch (``_mac_batch``), so a declined sheet changes nothing drawn.
        def hit(t: str = tier, r: tuple[Any, ...] = rows) -> None:
            trash(t, r)

        kw = {"action": hit, "keep_open": False, **ROW_HL}
    card.add(draw, key=key, ax=label + (" (waits while a batch runs)" if moving is not None else
                                        ". You are asked first."),
             tooltip=(label + "\nYou are asked first; each folder is checked again before it moves.") if moving is None
             else "A batch is moving now: this waits until it ends.", **kw)


def _mac_disk_card(snapshot: Any, actions: Any, room: Any, fold: MacOverviewFold, ans: Any) -> _Card | None:
    """Disk you can get back: the safe group's size and its one filled button, the rest behind a
    chevron. While the machine half is ``no`` it folds to one line, so a disk clean-up is never
    the loudest control while memory is the problem."""
    from .. import capacity as C
    from . import worktree_tiers, wt_size_of, wt_size_text, wt_why_none_line

    snap = getattr(snapshot, "worktrees", None)
    if snap is None:
        return None
    card = _Card("belkins_card", "belkins_card_edge", rule="belkins_cmm_aqua")
    tiers = worktree_tiers(snap)
    if tiers is None:
        line_s = "Worktrees not read yet"
        card.add(_mac_text_lines(line_s, "belkins_cmm_sub", "caption_med", top=17.0, icon="internaldrive",
                                 chevron=True), key="mac-disk-line", action=_go("worktrees"), keep_open=True,
                 ax=line_s, tooltip=line_s, **ROW_HL)
        card.add(_gap(4.0), key="mac-disk-foot")
        return card
    by = {g.tier: g for g in tiers}
    safe = by.get("safe")
    moving, moving_tier = _mac_batch(snap)
    if not tiers:
        card.add(_mac_text_lines("Disk: no worktree found", "belkins_cmm_sub", "caption_med", top=17.0,
                                 icon="internaldrive"), key="mac-disk-line", ax="Disk: no worktree found")
        card.add(_gap(4.0), key="mac-disk-foot")
        return card
    machine_no = room is not None and str(room.start.machine) == "no"
    # SPEC-CAPACITY 18.2: when no group may go (nothing in Can go, Made by you or Codex, or Hold
    # local files), the card says why from the engine's own counts instead of a bare "no".
    why_s, why_tip = ("", "") if any(t in by for t in _MAC_MOVES) else wt_why_none_line(snap)
    if moving is None and (machine_no or not fold.disk_full):
        line_s = (f"Disk: {safe.count} worktree{'' if safe.count == 1 else 's'} can go, {safe.size_text}" if safe
                  else why_s or "Disk: no worktree can go without a look")
        card.add(_mac_text_lines(line_s, "label", "caption_med", top=17.0, icon="internaldrive", chevron=True),
                 key="mac-disk-line", action=_go("worktrees"), keep_open=True, ax=line_s + ". Opens Worktrees.",
                 tooltip=line_s + (f"\n{why_tip}" if why_s and not safe else "") + "\nOpens Worktrees.", **ROW_HL)
        card.add(_gap(4.0), key="mac-disk-foot")
        return card
    m = getattr(getattr(snapshot, "capacity", None), "machine", None)
    free_s = f"{C.fmt_size(m.disk_free)} free" if m is not None and m.disk_total else ""
    card.add(_mac_head("Disk you can get back", "internaldrive", right=free_s), key="mac-disk-head")
    if safe is not None:
        size_s = safe.size_text
        fig = size_s[len("at least "):] if size_s.startswith("at least ") else size_s
        n_s = f"in {safe.count} worktree{'' if safe.count == 1 else 's'}"

        def draw_fig(pen: Any, y0: float) -> float:
            x = X0
            if size_s.startswith("at least "):
                x += text(pen, "at least", "secondary", "belkins_cmm_sub", x, y0 + 21.0) + 5.0
            x += text(pen, fig, "hero_big", "belkins_cmm_aqua", x, y0 + 22.0) + 6.0
            text(pen, n_s, "secondary", "belkins_cmm_sub", x, y0 + 21.0, maxw=X1 - x)
            return y0 + 30.0

        card.add(draw_fig, key="mac-disk-figure", ax=f"{size_s} {n_s}", tooltip=f"{size_s} {n_s}")
        card.add(_mac_text_lines(safe.line, "belkins_cmm_sub", "caption"), key="mac-disk-why", tooltip=safe.line,
                 ax=safe.line)
        if moving is not None and moving_tier == "safe":
            _mac_moving_parts(card, actions, moving, "mac-disk-moving")
        else:
            _mac_move_button(card, actions, "safe", safe.rows, "filled", "mac-disk-move", moving)
    elif moving is not None and moving_tier == "safe":
        _mac_moving_parts(card, actions, moving, "mac-disk-moving")
    elif why_s:
        card.add(_mac_text_lines(why_s, "label", "caption_med", top=16.0), key="mac-disk-none", ax=why_s,
                 tooltip=f"{why_s}\n{why_tip}")
    else:
        card.add(_mac_text_lines("No worktree can go without a look", "label", "secondary_med", top=16.0),
                 key="mac-disk-none", ax="No worktree can go without a look")
    after = [by[t] for t in ("yours", "local") if t in by]
    if after:
        rows = tuple(r for g in after for r in g.rows)
        size, floor = wt_size_of(rows)
        more_s = f"{len(rows)} more after a look · {wt_size_text(size, floor)}"
        card.add(_mac_text_lines(more_s, "belkins_cmm_sub", "caption_med", chevron=True), key="mac-disk-more",
                 action=_go("worktrees"), keep_open=True, ax=more_s + ". Opens Worktrees.",
                 tooltip=more_s + "\nMade by you or Codex, or holding local files: each group asks on its own page.",
                 **ROW_HL)
    if moving is not None and moving_tier != "safe":
        # Another group's batch: the safe button above is dimmed, and its progress and Stop sit
        # under the line that leads to that group, never in the safe group's place.
        _mac_moving_parts(card, actions, moving, "mac-disk-moving")
    card.add(_gap(6.0), key="mac-disk-foot")
    return card


def _mac_pages_card(room: Any, snapshot: Any) -> _Card:
    """Three equal pills that open the pages; it stays at the bottom of the overview."""
    snap = getattr(snapshot, "worktrees", None)
    n_s = "" if room is None else f" {len(tuple(room.sessions or ()))}"
    items = getattr(snap, "items", None) if snap is not None and bool(getattr(snap, "ok", False)) else None
    w_s = "" if items is None else f" {len(tuple(items))}"
    labels = (f"Sessions{n_s}", f"Worktrees{w_s}", "Memory")
    pages = ("sessions", "worktrees", "memory")
    gap = 6.0
    pw = (W_INNER - 2 * gap) / 3.0
    card = _Card("belkins_card", "belkins_card_edge", rule="belkins_cmm_aqua")

    def draw(pen: Any, y0: float) -> float:
        for i, label in enumerate(labels):
            x = X0 + i * (pw + gap)
            pen.rrect(x, y0 + 8.0, pw, 26.0, 13.0, "belkins_plan_pill", stroke="belkins_inner_edge", stroke_width=0.6)
            # The largest face that fits with its chevron; a count too wide for that keeps every
            # digit and gives up the chevron (the pill's shape still reads as a button): a cut
            # count would mislead.
            fk = next((f for f in ("secondary_med", "caption_med") if text_w(pen, label, f) <= pw - 24.0), "")
            chevron = bool(fk)
            fk = fk or "caption_med"
            tw = text_w(pen, label, fk)
            tx = x + max(6.0, (pw - tw - (11.0 if chevron else 0.0)) / 2.0)
            text(pen, label, fk, "label", tx, y0 + 25.0, maxw=pw - 12.0)
            if chevron:
                symbol(pen, "chevron.right", tx + tw + 3.0, y0 + 21.0, 7.5, "belkins_cmm_sub", "semibold")
        return y0 + 42.0

    def on_x(click_x: float) -> None:
        i = int(max(0.0, min(2.999, (float(click_x) - X0 + gap / 2.0) / (pw + gap))))
        set_mac_page(pages[i])

    card.add(draw, key="mac-pages", action=_go("sessions"), on_click_x=on_x, keep_open=True,
             ax="Open " + ", ".join(labels), tooltip="Sessions, Worktrees and Memory, each on its own page")
    return card


def _stack(cards: list[_Card | None]) -> list[Block]:
    cards = [c for c in cards if c is not None]
    out: list[Block] = []
    for i, card in enumerate(cards):
        out += card.blocks(4.0, TAIL_GAP if i == len(cards) - 1 else 0.0)
    return out


def _stack_h(cards: list[_Card | None]) -> float:
    cards = [c for c in cards if c is not None]
    return sum(_card_h(c) for c in cards) + 4.0 * len(cards) + (TAIL_GAP if cards else 0.0)


def _mac_overview(snapshot: Any, actions: Any, room: Any, view: Any, parts: Any, ans: Any,
                  current: bool) -> list[_Card | None]:
    chosen: list[_Card | None] = []
    needs = _mac_needs_card(snapshot)
    for fold in _mac_overview_folds():
        chosen = [_mac_answer_card(snapshot, room, view, parts, ans, fold),
                  needs,
                  _mac_gain_card(snapshot, actions, room, view, parts, fold, current),
                  _mac_disk_card(snapshot, actions, room, fold, ans),
                  _mac_pages_card(room, snapshot)]
        if _stack_h(chosen) <= MAC_TAB_PT:
            break
    return chosen


# ---- Sessions -----------------------------------------------------------------------------------

_SES_GROUPS: tuple[tuple[str, str], ...] = (
    ("end", "Idle 15 min or more, can be ended"),
    ("wait", "Waiting for you"),
    ("work", "Working"),
    ("back", "In the background"),
    ("quiet", "Idle or in a shell"),
)
_SES_COL_RIGHT = 54.0


def _ses_right_cell(state: str, word: str) -> str:
    """The right cell of a session row. The group's title names the state, so most rows keep only
    the time (``waiting 15m+`` -> ``15m+``); a stop at a limit or on credits sits in the
    "Waiting for you" group, whose title does not say why, so it keeps a one-word reason
    (``at a limit 5m+`` -> ``limit 5m+``; out of credits -> ``no credits``, whose time would not fit
    and stays in the tooltip). Splitting on the first space gave ``a limit 5m+``, which the 54 pt
    cell cut to ``a limit 5…`` (live, 5 Dec 2026)."""
    if state == "credits":
        return "no credits"
    if state == "limit":
        parts = str(word or "").split()
        when = parts[-1] if parts and any(ch.isdigit() for ch in parts[-1]) else ""
        return " ".join(x for x in ("limit", when) if x)
    return word.split(" ", 1)[1] if " " in word else word
_SES_COL_MEM = 50.0
_SES_COL_SPEND = 48.0
_SES_COL_ACCT = 22.0
_SES_COL_GAP = 6.0


_NEED_TEXT = {"asking": "warn_text", "waiting": "warn_text", "open": "good_text", "credits": "crit_text",
              "blocked": "crit_text"}
"""An item's words take its kind's colour: what the person can do now warns, what can go on is
good, a stop the person cannot lift yet is critical."""
_NEED_DOT = {"asking": "belkins_warn_fill", "waiting": "belkins_warn_fill", "open": "belkins_good_fill",
             "credits": "belkins_crit_fill", "blocked": "belkins_crit_fill"}
_NEED_FOLD_ORDER = ("blocked", "credits", "open", "waiting", "asking")
"""The order rows that wait for the person fold in, past every quiet, background and working row:
the reverse of ``needs.KINDS`` (SPEC-CAPACITY 17.1), so a session that asks for an account, which
wins over every other kind, is the last to fold."""


def _need_words_fit(words: str) -> bool:
    """Whether an item's words fit the 54 pt right cell whole at the caption size. The model makes
    them to fit (SPEC-CAPACITY 17.1); a row whose words do not is drawn with its own state cell and
    the words in its tooltip, so they are never cut and never run into the memory column."""
    return bool(words) and text_w(_Measure(), words, "caption") <= _SES_COL_RIGHT


def _ses_group(line: Any, item: Any = None) -> str:
    """The group a row is drawn in. A session the needs-you answer lists waits for the person
    whatever its process looks like (one asking which account to use can read as idle), so it is
    drawn under "Waiting for you" and folds with those rows, never with the quiet ones."""
    if bool(getattr(line, "can_end", False)):
        return "end"
    if line.state in _MAC_NEEDS_YOU or item is not None:
        return "wait"
    if line.state == "working":
        return "work"
    if line.state == "background":
        return "back"
    return "quiet"


def _ses_folds(sessions: tuple[Any, ...], items: dict[int, Any] | None = None) -> Any:
    """Rows folded into ``+N more``: the quiet group first, then the background, then working,
    the smallest first in each. A row that can be ended or waits for the person does not fold
    here; :func:`_ses_folds_more` takes those, only once all of these are folded."""
    items = items or {}
    yield frozenset()
    order = {id(ln): i for i, ln in enumerate(sessions)}
    hidden: list[Any] = []
    for g in ("quiet", "back", "work"):
        rows = sorted((ln for ln in sessions if _ses_group(ln, items.get(id(ln))) == g),
                      key=lambda ln: (-1 if ln.footprint is None else int(ln.footprint), -order[id(ln)]))
        for ln in rows:
            hidden.append(ln)
            yield frozenset(id(x) for x in hidden)


def _ses_wait_since(line: Any, item: Any) -> float | None:
    """When the row began to wait: the item's own ``since``, else the row's state stamp."""
    since = getattr(item, "since", None) if item is not None else None
    if since is None:
        since = getattr(line, "state_since", None)
    try:
        return None if since is None else float(since)
    except (TypeError, ValueError):
        return None


def _ses_folds_more(sessions: tuple[Any, ...], start: frozenset[int], items: dict[int, Any] | None = None) -> Any:
    """The folds past :func:`_ses_folds` (SPEC-CAPACITY 17.4 as built, 17.10), each one row more
    than *start*: first the rows that can be ended, the smallest first (ending one is
    housekeeping, and each keeps its End in the ``+N more`` submenu), then the rows that wait
    for the person (blocked first and an ask last, :data:`_NEED_FOLD_ORDER`; within a kind the
    shortest wait first, a wait whose start was not read before any known one). So on a fleet
    too big for the page the rows still drawn are the longest waits: they answer "which
    terminal next". Every row folded here is still one click away in the submenu."""
    items = items or {}
    order = {id(ln): i for i, ln in enumerate(sessions)}
    waiting = _NEED_FOLD_ORDER.index("waiting")

    def wait_key(ln: Any) -> tuple[Any, ...]:
        item = items.get(id(ln))
        kind = str(getattr(item, "kind", "") or "") if item is not None else ""
        rank = _NEED_FOLD_ORDER.index(kind) if kind in _NEED_FOLD_ORDER else waiting
        since = _ses_wait_since(ln, item)
        return (rank, since is not None, -(since or 0.0), -order[id(ln)])

    hidden = set(start)
    waits = sorted((ln for ln in sessions if id(ln) not in hidden and _ses_group(ln, items.get(id(ln))) == "wait"),
                   key=wait_key)
    ends = sorted((ln for ln in sessions if id(ln) not in hidden and _ses_group(ln, items.get(id(ln))) == "end"),
                  key=lambda ln: (-1 if ln.footprint is None else int(ln.footprint), -order[id(ln)]))
    for ln in ends + waits:
        hidden.add(id(ln))
        yield frozenset(hidden)


@dataclass(frozen=True)
class _SesRows:
    """What every session row needs that does not depend on the fold: its cells, its name cut
    to the column (two cut names kept apart), its index, its needs-you item and the columns'
    edges. Worked out once per build, so trying a fold costs arithmetic, not a measure of every
    name again."""

    sessions: tuple[Any, ...]
    cells: dict[int, tuple[str, str, str, str, str]]
    names: dict[int, str]
    index: dict[int, int]
    off: bool
    one_acct: bool
    accts: frozenset[str]
    mem_r: float
    spend_r: float
    acct_r: float
    name_r: float
    items: dict[int, Any] = field(default_factory=dict)
    """``id(line)`` -> the needs-you item of that session (matched on pid and process start)."""


def _ses_items(snapshot: Any, sessions: tuple[Any, ...]) -> dict[int, Any]:
    """Each session row's needs-you item, matched on its pid and its process start, never on a
    name or a pid alone: a pid the system reused carries no other session's words."""
    from . import mac_needs, need_items_by_row

    by_row = need_items_by_row(mac_needs(snapshot))
    out: dict[int, Any] = {}
    if not by_row:
        return out
    for ln in sessions:
        try:
            key = (int(ln.pid), int(ln.start_us))
        except (TypeError, ValueError):
            continue
        if key in by_row:
            out[id(ln)] = by_row[key]
    return out


def _ses_rows(snapshot: Any, room: Any) -> _SesRows:
    from .. import control as CTL

    off = _mac_off(snapshot)
    sessions = tuple(room.sessions or ())
    at = float(room.built_at)
    cells = {id(ln): CTL.row_cells(ln, at=at) for ln in sessions}
    accts = frozenset(cells[id(ln)][1] for ln in sessions)
    one_acct = len(accts) == 1 and bool(next(iter(accts)))
    mem_r = X1 - _SES_COL_RIGHT - _SES_COL_GAP
    spend_r = mem_r - (0.0 if off else _SES_COL_MEM + _SES_COL_GAP)
    acct_r = spend_r - _SES_COL_SPEND - _SES_COL_GAP
    name_r = acct_r if one_acct else acct_r - _SES_COL_ACCT - _SES_COL_GAP
    names = dict(zip((id(ln) for ln in sessions),
                     _fit_names([cells[id(ln)][0] for ln in sessions], "secondary_med", name_r - (X0 + 13.0) - 4.0)))
    return _SesRows(sessions, cells, names, {id(ln): i for i, ln in enumerate(sessions)}, off, one_acct, accts,
                    mem_r, spend_r, acct_r, name_r, _ses_items(snapshot, sessions))


def _ses_more_draw(more: str) -> Callable[[Any, float], float]:
    """The ``+N more`` line: a row with a chevron, since it is the parent of a native submenu."""
    return _mac_text_lines(more, "belkins_cmm_aqua", "caption_med", chevron=True)


_END_TIP = "\nEnd: you are asked first. Its conversation is saved."


def _ses_submenu(folded: tuple[Any, ...], p: _SesRows, at: float, actions: Any) -> tuple[tuple[str, str, str, Any], ...]:
    """Every folded row as a native submenu entry ``(name, words, tooltip, action)``: its name as
    the rows draw it, its item's words (else its state cell), and for a row that can be ended the
    same End the drawn row runs with exactly that row's line (the app asks first). The app fits
    each title, cutting the name first."""
    from .. import control as CTL

    end = _act(actions, "session_end")
    out: list[tuple[str, str, str, Any]] = []
    for ln in folded:
        name, _acct, _spend, _mem, word = p.cells[id(ln)]
        item = p.items.get(id(ln))
        words = str(getattr(item, "words", "") or "") if item is not None else ""
        right = words or _ses_right_cell(ln.state, word)
        tip = CTL.row_tip(ln, at=at)
        if item is not None and str(getattr(item, "tip", "") or ""):
            tip = f"{item.tip}\n{tip}"
        act = None
        if bool(getattr(ln, "can_end", False)):
            act = (lambda line=ln: end(line))
            right = f"{right} · End…" if right else "End…"
            tip += _END_TIP
        out.append((name, right, tip, act))
    return tuple(out)


_OPEN_FOLDER_TIP = "Shows this session's folder in Finder. Its folder is read again at the click."
_PIN_TIP = ("Pins this session's folder to the account: the next session started there runs on it. "
            "A running session keeps its account until it starts again.")


def _ses_facts(line: Any) -> tuple[tuple[str, str], ...]:
    """The row's ``facts`` (SPEC-CAPACITY 18.1) exactly as the model made them: ``(label, value)``
    text pairs, in its order, only the ones it read. Nothing is composed, added or reworded here;
    a pair that is not two strings' worth of text is skipped rather than guessed at."""
    out: list[tuple[str, str]] = []
    for pair in tuple(getattr(line, "facts", ()) or ()):
        try:
            label, value = pair
        except (TypeError, ValueError):
            continue
        label_s, value_s = " ".join(str(label or "").split()), " ".join(str(value or "").split())
        if label_s:
            out.append((label_s, value_s))
    return tuple(out)


def _ses_registry_row(snapshot: Any, line: Any) -> Any | None:
    """The fleet's own record of *line* (matched on pid and session id, as the Classic layout
    joins them), whose folder the pin choices act on; ``None`` when the fleet does not hold it."""
    for row in tuple(getattr(snapshot, "sessions", ()) or ()):
        try:
            if int(row.pid) == int(line.pid) and str(getattr(row, "session_id", "") or "") == str(line.session_id or ""):
                return row
        except (TypeError, ValueError, AttributeError):
            continue
    return None


def _ses_pin_entries(snapshot: Any, line: Any, actions: Any) -> list[tuple[str, str, str, Any]]:
    """The pin choices the Classic layout offers under a session (SPEC-CAPACITY 18.5), as flat
    submenu entries: one ``Pin folder to`` per switchable Claude account and ``Unpin folder``
    while the folder is pinned. Offered only where the fleet reported the session's folder; the
    folder travels to the action and is never drawn (its name is the row's own)."""
    row = _ses_registry_row(snapshot, line)
    cwd = str(getattr(row, "cwd", "") or "") if row is not None else ""
    if not cwd:
        return []
    pin = getattr(actions, "pin_session_dir", None)
    unpin = getattr(actions, "unpin_session_dir", None)
    out: list[tuple[str, str, str, Any]] = []
    if callable(pin):
        for acct in tuple(getattr(snapshot, "accounts", ()) or ()):
            if str(getattr(acct, "vendor", "")) != "claude" or not bool(getattr(acct, "switchable", True)):
                continue
            try:
                slot = int(acct.slot)
            except (TypeError, ValueError, AttributeError):
                continue
            if slot < 0:
                continue
            who = " ".join(str(getattr(acct, "alias", "") or "").split()) or f"account {slot}"
            tip = _PIN_TIP + (" This is the default login: a session there launches unpinned until the login "
                              "moves." if bool(getattr(acct, "is_active", False)) else "")
            out.append(("Pin folder to", f"{slot} {who}", tip, (lambda c=cwd, s=slot: pin(c, s))))
    if callable(unpin) and bool(getattr(row, "pinned_here", False)):
        out.append(("Unpin folder", "", "Removes this folder's pin.", (lambda c=cwd: unpin(c))))
    return out


def _ses_row_submenu(snapshot: Any, line: Any, actions: Any) -> tuple[tuple[str, str, str, Any], ...]:
    """A drawn session row's native submenu (SPEC-CAPACITY 18.5): its facts as the model gave
    them, then ``Open folder`` when this build has the action, then the pin choices, then
    ``End…`` when the row may be ended, sending exactly this row's line (the app asks first).
    Empty when there is nothing to list: such a row gets no submenu."""
    out: list[tuple[str, str, str, Any]] = [(label, value, "", None) for label, value in _ses_facts(line)]
    open_folder = getattr(actions, "session_open_folder", None)
    if callable(open_folder):
        out.append(("Open folder", "", _OPEN_FOLDER_TIP, (lambda ln=line: open_folder(ln))))
    out += _ses_pin_entries(snapshot, line, actions)
    if bool(getattr(line, "can_end", False)):
        end = _act(actions, "session_end")
        out.append(("End…", "", _END_TIP.strip(), (lambda ln=line: end(ln))))
    return tuple(out)


def _ses_parent_tip(line: Any, tip: str) -> str:
    """*tip* with the name of the session this one was copied from (SPEC-CAPACITY 18.1), once:
    the model's own tip (``control.row_tip``) already says ``copied from <parent>``, and then the
    view adds nothing, whatever the case of the words."""
    parent = " ".join(str(getattr(line, "parent", "") or "").split())
    said = f"Copied from {parent}"
    return f"{tip}\n{said}" if parent and said.casefold() not in " ".join(tip.split()).casefold() else tip


def _mac_sessions_card(snapshot: Any, actions: Any, room: Any, ans: Any, hidden: frozenset[int],
                       prep: _SesRows | None = None) -> _Card:
    from .. import capacity as C
    from .. import control as CTL

    card = _page_card(CTL.sessions_heading(room) if room is not None else "Sessions", "Mac", "overview", ans, "sessions")
    if room is None:
        none_s = "Sessions could not be read: this is not a count of zero"
        card.add(_mac_text_lines(none_s, "warn_text", "caption_med"), key="mac-ses-unread", tooltip=none_s, ax=none_s)
        _ses_vendor_lines(card, snapshot)
        card.add(_gap(6.0), key="mac-ses-foot")
        return card
    p = prep if prep is not None else _ses_rows(snapshot, room)
    off, sessions, cells, names, one_acct, accts = p.off, p.sessions, p.cells, p.names, p.one_acct, p.accts
    mem_r, spend_r, acct_r, name_r = p.mem_r, p.spend_r, p.acct_r, p.name_r
    at = float(room.built_at)
    name_x = X0 + 13.0
    if sessions:
        def draw_caption(pen: Any, y0: float) -> float:
            b = y0 + 13.0
            if one_acct:
                text(pen, f"all on account {next(iter(accts))}", "caption", "belkins_cmm_sub", X0, b, maxw=120.0)
            else:
                text(pen, "acct", "tag", "belkins_cmm_sub", acct_r, b, right=True)
            text(pen, "today", "tag", "belkins_cmm_sub", spend_r, b, right=True)
            if not off:
                text(pen, "memory", "tag", "belkins_cmm_sub", mem_r, b, right=True)
            text(pen, "for", "tag", "belkins_cmm_sub", X1, b, right=True)
            return y0 + 18.0

        card.add(draw_caption, key="mac-ses-caption")
    else:
        none_s = "No Claude Code session is running"
        card.add(_mac_text_lines(none_s, "belkins_cmm_sub", "caption_med"), key="mac-ses-none", ax=none_s)
    end = _act(actions, "session_end")
    for gkey, gtitle in _SES_GROUPS:
        rows = [ln for ln in sessions if _ses_group(ln, p.items.get(id(ln))) == gkey]
        shown = [ln for ln in rows if id(ln) not in hidden]
        if not shown:
            continue
        known = [int(ln.footprint) for ln in rows if ln.footprint is not None]
        mem_s = "" if off or not known else (("at least " if len(known) < len(rows) else "") + C.fmt_size(sum(known)))
        card.add(_mac_section(f"{gtitle} · {len(rows)}", mem_s), key=f"mac-ses-group-{gkey}",
                 ax=f"{gtitle}: {len(rows)}" + (f", {mem_s}" if mem_s else ""))
        for line in shown:
            name, acct, spend, mem, word = cells[id(line)]
            i = p.index[id(line)]
            can = bool(getattr(line, "can_end", False))
            item = p.items.get(id(line))
            kind = str(getattr(item, "kind", "") or "") if item is not None else ""
            words = str(getattr(item, "words", "") or "") if item is not None else ""
            fits = _need_words_fit(words)
            dur = words if fits else _ses_right_cell(line.state, word)
            dur_role = _NEED_TEXT.get(kind, "belkins_cmm_sub") if fits else _MAC_STATE_TEXT.get(line.state, "belkins_cmm_sub")
            dot = _NEED_DOT.get(kind) or _MAC_STATE_DOT.get(line.state, "belkins_cmm_icon")

            def draw_row(pen: Any, y0: float, name: str = names[id(line)], acct: str = acct, spend: str = spend,
                         mem: str = mem, dur: str = dur, dur_role: str = dur_role, dot: str = dot,
                         can: bool = can) -> float:
                b = y0 + 16.5
                pen.circle(X0 + 1.0, b - 7.6, 6.0, dot)
                text(pen, name, "secondary_med", "label", name_x, b, maxw=name_r - name_x - 4.0)
                if not one_acct:
                    text(pen, acct, "num_small", "belkins_cmm_sub", acct_r, b, right=True, maxw=_SES_COL_ACCT)
                text(pen, spend, "num_small", "label", spend_r, b, right=True, maxw=_SES_COL_SPEND)
                if not off:
                    text(pen, mem, "num_small", "label", mem_r, b, right=True, maxw=_SES_COL_MEM)
                if can:
                    _row_pill(pen, "End…", y0 + 12.0, "quiet")
                else:
                    text(pen, dur, "caption", dur_role, X1, b, right=True, maxw=_SES_COL_RIGHT)
                return y0 + MAC_ROW_PT

            tip = _ses_parent_tip(line, CTL.row_tip(line, at=at))
            item_tip = str(getattr(item, "tip", "") or "") if item is not None else ""
            if item_tip:
                tip = f"{item_tip}\n{tip}"
            if words and not fits:
                tip = f"{words}\n{tip}"
            kw: dict[str, Any] = {}
            if can:
                hit = (lambda ln=line: end(ln))
                kw = {"action": hit, "on_click_x": _pill_click("End…", hit), "keep_open": False}
                tip += _END_TIP
            elif str(getattr(line, "end_note", "") or ""):
                tip += f"\nNot offered to end: {line.end_note}"
            sub = _ses_row_submenu(snapshot, line, actions)
            if sub:
                # The row's own click and End pill keep their action; a row with none gets a
                # no-op so AppKit keeps the item enabled and its submenu opens on hover.
                kw.setdefault("action", _noop)
                kw.setdefault("keep_open", True)
                kw["block_ref"] = _SubmenuRef(sub)
                kw.update(ROW_HL)
            card.add(draw_row, key=f"belkins-mac-session-{i}", tooltip=tip,
                     ax=f"{name}: account {acct}, today {spend}" + ("" if off else f", memory {mem}")
                        + f", {words or word}" + (". End button: you are asked first." if can else "")
                        + (". Its facts and actions are in its submenu." if sub else ""), **kw)
    folded = tuple(ln for ln in sessions if id(ln) in hidden)
    more = CTL.more_line(folded)
    if more:
        tip = "Every row folded here is in this line's submenu.\n" + "\n".join(
            cells[id(ln)][0] + " · " + (str(getattr(p.items.get(id(ln)), "words", "") or "") or cells[id(ln)][4])
            for ln in folded)
        card.add(_ses_more_draw(more), key="belkins-mac-sessions-more", action=_noop, keep_open=True,
                 tooltip=tip, ax=more + ". Opens a list of every folded session.",
                 block_ref=_SubmenuRef(_ses_submenu(folded, p, at, actions)), **ROW_HL)
    helpers = CTL.helpers_line(room)
    if helpers:
        card.add(_mac_text_lines(helpers, "belkins_cmm_sub", "caption"), key="belkins-mac-helpers", ax=helpers,
                 tooltip="Sessions another tool started through Claude Code (sdk-cli). They write no "
                         "transcript the panel reads, so their spend is not recorded.")
    _ses_vendor_lines(card, snapshot)
    card.add(_gap(6.0), key="mac-ses-foot")
    return card


def _ses_vendor_lines(card: _Card, snapshot: Any) -> None:
    """One line per other AI tool in the room (SPEC-CAPACITY 17.2), under the helpers line, in the
    model's own words, with its tip; nothing for a tool that is not in use.

    A line with proven sessions (``VendorLine.rows``, SPEC-CAPACITY 19.4) is the parent of a
    native submenu that lists each row's words with its tip, and draws a chevron to say so; no
    action is offered on a row. A line with none draws exactly as it did before wave 7."""
    from . import mac_vendors, vendor_session_rows

    for i, v in enumerate(mac_vendors(snapshot)):
        line_s = " ".join(str(v.text).split())
        tip = str(getattr(v, "tip", "") or "") or line_s
        rows = vendor_session_rows(v)
        if not rows:
            card.add(_mac_text_lines(line_s, "belkins_cmm_sub", "caption"), key=f"belkins-mac-vendor-{i}",
                     tooltip=tip, ax=line_s)
            continue
        card.add(_mac_text_lines(line_s, "belkins_cmm_sub", "caption", chevron=True), key=f"belkins-mac-vendor-{i}",
                 tooltip=tip + "\nEach proven session is in this line's submenu.",
                 ax=line_s + ". Its proven sessions are in its submenu.", action=_noop, keep_open=True,
                 block_ref=_SubmenuRef(tuple((names, figure, row_tip, None) for names, figure, row_tip in rows)),
                 **ROW_HL)


def _ses_fold_h(whole: _Card, prep: _SesRows, hidden: frozenset[int]) -> float:
    """The sessions card's height with *hidden* folded, from the whole card's own part heights:
    each folded row's height and the head of a group left with no row come off, the ``+N more``
    line goes on. Rows are fixed height, so this is the height the card has when built."""
    from .. import control as CTL

    h = _card_h(whole)
    parts = {str(kw.get("key")): ph for ph, _d, kw in whole.parts}
    for ln in prep.sessions:
        if id(ln) in hidden:
            h -= parts.get(f"belkins-mac-session-{prep.index[id(ln)]}", 0.0)
    for gkey, _t in _SES_GROUPS:
        rows = [ln for ln in prep.sessions if _ses_group(ln, prep.items.get(id(ln))) == gkey]
        if rows and all(id(ln) in hidden for ln in rows):
            h -= parts.get(f"mac-ses-group-{gkey}", 0.0)
    more = CTL.more_line(tuple(ln for ln in prep.sessions if id(ln) in hidden))
    if more:
        h += float(round(_ses_more_draw(more)(_Measure(), 0.0)))
    return h


def _mac_sessions_page(snapshot: Any, actions: Any, room: Any, view: Any, ans: Any) -> list[_Card | None]:
    """The Sessions page folded to fit: the whole card is built once and each fold is tried by
    its height, then the fold that fits is built; Card L is built once, and again only for its
    own folds. Before, every candidate fold rebuilt and re-measured every row, which grew with
    the square of the session count on the AppKit thread (review of wave 3, SHOULD 7).

    The order (SPEC-CAPACITY 17.4): quiet, background and working rows fold first, exactly as
    before wave 5; then Card L folds its listed and attention rows; only when the page is still
    over 760 pt do the rows that wait for the person fold, then the rows that can be ended. Each
    folded row stays one click away in the ``+N more`` line's submenu, so no session is ever in
    neither place."""
    left = _mac_card_l(actions, view, MacFold())
    if room is None:
        return [_mac_sessions_card(snapshot, actions, room, ans, frozenset()), left]
    prep = _ses_rows(snapshot, room)
    whole = _mac_sessions_card(snapshot, actions, room, ans, frozenset(), prep)

    def room_for(l_card: _Card | None) -> float:
        return MAC_TAB_PT - (_stack_h([whole, l_card]) - _card_h(whole))

    chosen: frozenset[int] = frozenset()
    if _card_h(whole) > room_for(left):
        for hidden in _ses_folds(prep.sessions, prep.items):
            chosen = hidden
            if _ses_fold_h(whole, prep, hidden) <= room_for(left):
                break
    for lf in (MacFold(listed=False), MacFold(listed=False, attention_all=False)):
        if _ses_fold_h(whole, prep, chosen) <= room_for(left):
            break
        left = _mac_card_l(actions, view, lf)
    if _ses_fold_h(whole, prep, chosen) > room_for(left):
        for hidden in _ses_folds_more(prep.sessions, chosen, prep.items):
            chosen = hidden
            if _ses_fold_h(whole, prep, hidden) <= room_for(left):
                break
    card = whole if not chosen else _mac_sessions_card(snapshot, actions, room, ans, chosen, prep)
    return [card, left]


# ---- Worktrees ----------------------------------------------------------------------------------

def _mac_group_head(g: Any, *, chevron: bool = True, line: bool = True) -> Callable[[Any, float], float]:
    lines = _wt_wrap(g.line, "caption", W_INNER - 16.0) if line and g.line else []

    def draw(pen: Any, y0: float) -> float:
        b = y0 + 19.0
        tw = text(pen, g.title, "primary_med", "label", X0, b, maxw=170.0)
        text(pen, str(g.count), "num", "belkins_cmm_sub", X0 + tw + 7.0, b)
        r = X1 - (16.0 if chevron else 0.0)
        text(pen, g.size_text, "num", "label", r, b, right=True, maxw=120.0)
        if chevron:
            symbol(pen, "chevron.right", X1 - 7.0, b - 4.0, 9.0, "belkins_cmm_sub", "semibold")
        for i, ln in enumerate(lines):
            text(pen, ln, "caption", "belkins_cmm_sub", X0, b + 16.0 + i * 15.0, maxw=W_INNER - 16.0)
        return b + 8.0 + 15.0 * len(lines)

    return draw


def _mac_wt_moved_line(snap: Any) -> str:
    """``Moved 32 from Can go`` once the last batch has ended: the tokens of the batch the worker
    ran (``last_batch``, whoever started it) that the Trash now holds, so a folder refused or
    already put back is not counted. No size: a moved folder has left the list its size was
    measured in, and a size that is not in the snapshot is not drawn."""
    from . import WT_TIER_TITLES

    if getattr(snap, "moving", None) is not None:
        return ""
    batch = dict.fromkeys(str(t) for t in tuple(getattr(snap, "last_batch", ()) or ()))
    held = {str(t.token) for t in tuple(getattr(snap, "trashed", ()) or ())}
    n = sum(1 for tok in batch if tok in held)
    if not n:
        return ""
    tier = str(getattr(snap, "last_batch_tier", "") or "")
    title = WT_TIER_TITLES.get(tier, "") if tier else ""
    return f"Moved {n}" + (f" from {title}" if title else "")


def _mac_trash_card(actions: Any, snap: Any, shown: int) -> _Card | None:
    """``In the Trash, can be put back``: section 14's card with a ``Put back`` pill on each row,
    under the ``Moved N`` line of the batch that just ended."""
    from . import worktrees_view

    view = worktrees_view(snap)
    if view is None or not view.ok or not view.trashed:
        return None
    card, _subs = _wt_card_trashed(actions, view, WtFold(trashed=shown))
    moved = _mac_wt_moved_line(snap)
    if moved:
        line = _mac_text_lines(moved, "good_text", "secondary_med", icon="checkmark.circle", top=15.0)
        h = float(round(line(_Measure(), 0.0)))
        card.parts.insert(1, (h, line, {"key": "mac-wt-moved", "ax": moved, "tooltip": moved, "no_hover_bg": True}))
    return card


def _mac_worktrees_card(actions: Any, snap: Any, ans: Any) -> _Card:
    from . import worktree_tiers, wt_aside_line, wt_clock, wt_total_line

    card = _page_card("Worktrees", "Mac", "overview", ans, "worktrees")
    tiers = worktree_tiers(snap)
    head_s = wt_total_line(snap)
    read_s = (f"read {wt_clock(getattr(snap, 'read_at', 0.0))}" if tiers is not None else "")
    if tiers is not None and int(getattr(snap, "sizes_left", 0) or 0):
        read_s += f" · measuring sizes: {int(snap.sizes_left)} to go"

    def draw_head(pen: Any, y0: float) -> float:
        b = y0 + 18.0
        text(pen, head_s, "secondary_med", "label" if tiers is not None else "warn_text", X0, b, maxw=W_INNER - 4.0)
        if read_s:
            text(pen, read_s, "caption", "belkins_cmm_sub", X0, b + 15.0, maxw=W_INNER)
        return y0 + (40.0 if read_s else 26.0)

    card.add(draw_head, key="mac-wt-head", ax=head_s, tooltip="\n".join(p for p in (head_s, read_s) if p))
    aside_s = wt_aside_line(snap) if tiers is not None else ""
    if aside_s:
        # SPEC-CAPACITY 18.2: what an earlier tool moved aside, counted and sized, never named,
        # and with no action: nothing here offers to delete them.
        card.add(_mac_text_lines(aside_s, "belkins_cmm_sub", "caption", icon="archivebox"), key="mac-wt-aside",
                 ax=aside_s, tooltip=aside_s + "\nFolders an earlier tool moved aside into .ccd-trash beside "
                                              "their repositories. The panel only counts them.")
    for i, note in enumerate(" ".join(str(n).split()) for n in tuple(getattr(snap, "notes", ()) or ())):
        if note:
            card.add(_mac_text_lines(note, "warn_text", "caption", icon="exclamationmark.triangle.fill"),
                     key=f"mac-wt-note-{i}", tooltip=note, ax=note)
    moving, moving_tier = _mac_batch(snap)
    placed = False
    for g in tiers or ():
        card.add(_hair(), key=f"mac-wt-rule-{g.page}")
        card.add(_mac_group_head(g), key=f"mac-wt-group-{g.page}", action=_go(g.page), keep_open=True,
                 ax=f"{g.title}: {g.count}, {g.size_text}. {g.line}. Opens its page.",
                 tooltip=f"{g.title}: {g.count}, {g.size_text}\n{g.line}\nClick to see them.", **ROW_HL)
        if moving is not None and g.tier == moving_tier:
            _mac_moving_parts(card, actions, moving, "mac-wt-moving")
            placed = True
        elif g.tier == "safe":
            _mac_move_button(card, actions, "safe", g.rows, "filled", "mac-wt-move-safe", moving)
    if moving is not None and not placed:
        # The batch's group has no row left to list (its last folder is in hand): its Stop stays.
        _mac_moving_parts(card, actions, moving, "mac-wt-moving")
    card.add(_gap(6.0), key="mac-wt-foot")
    return card


def _mac_worktrees_page(actions: Any, snap: Any, ans: Any) -> list[_Card | None]:
    from . import WORKTREES_TRASHED_SHOWN

    main = _mac_worktrees_card(actions, snap, ans)
    n = WORKTREES_TRASHED_SHOWN
    cards: list[_Card | None] = [main, _mac_trash_card(actions, snap, n)]
    while n > 1 and _stack_h(cards) > MAC_TAB_PT:
        n -= 1
        cards = [main, _mac_trash_card(actions, snap, n)]
    return cards


def _mac_wt_row(row: Any, g: Any, actions: Any, moving: Any, label: str) -> tuple[Callable[[Any, float], float], dict]:
    """One row of an open group: repository and folder, size, what it keeps; a ``Hold work`` row
    has its own quiet ``Move…``; a click elsewhere shows its folder in Finder."""
    from . import wt_age, wt_can_reveal, wt_keeps, wt_size_text

    size_s = wt_size_text(getattr(row, "size_min", None), bool(getattr(row, "size_partial", False)))
    keeps = wt_keeps(row)
    if g.tier == "":
        keeps = " ".join(str(getattr(row, "evidence", "") or "").split()).split(":")[0] or "kept"
    age = getattr(row, "age_seconds", None)
    second = keeps or ("changed " + wt_age(age) + " ago" if age is not None else "")
    per_row = g.tier == "work"
    pill_kind = "dim" if moving is not None else "quiet"
    repo = " ".join(str(getattr(row, "repo", "") or "").split()) or "?"
    folder = " ".join(str(getattr(row, "name", "") or "").split()) or "?"

    def draw(pen: Any, y0: float) -> float:
        b = y0 + 16.0
        r = X1 - 14.0
        if per_row:
            r = X1 - _row_pill(pen, "Move…", y0 + 19.0, pill_kind) - 8.0
        else:
            symbol(pen, "chevron.right", X1 - 7.0, b + 3.0, 9.0, "belkins_cmm_sub", "semibold")
        sw = text(pen, size_s, "num_small", "label", r, b, right=True, maxw=110.0)
        room = r - sw - 10.0 - X0
        rw = text(pen, repo, "secondary_med", "label", X0, b, maxw=min(room, 120.0))
        text(pen, label, "caption", "belkins_cmm_sub", X0 + rw + 7.0, b, maxw=room - rw - 7.0)
        text(pen, second, "caption", "belkins_cmm_sub", X0, b + 15.0, maxw=r - X0)
        return y0 + 38.0

    reveal = getattr(actions, "worktree_reveal", None)
    show = (lambda r=row: reveal(r)) if callable(reveal) and wt_can_reveal(row) else None
    tip = f"{repo} · {folder}: {size_s}" + (f"\n{second}" if second else "")
    kw: dict[str, Any] = {}
    if per_row and moving is None:
        one = _act(actions, "worktree_trash_one")
        hit = (lambda r=row: one(r))
        kw = {"action": hit, "on_click_x": _pill_click("Move…", hit, show), "keep_open": False, **ROW_HL}
        tip += "\nMove…: you are asked first. A click elsewhere on the row shows its folder in Finder."
    elif show is not None:
        kw = {"action": show, "keep_open": False, **ROW_HL}
        tip += "\nClick to show its folder in Finder."
    kw["tooltip"] = tip
    kw["ax"] = f"{repo}, {folder}: {size_s}. {second}" + (". Move button: you are asked first." if per_row else "")
    return draw, kw


def _mac_wt_label_w(row: Any, g: Any) -> float:
    """The width a group row leaves its folder's name, measured as :func:`_mac_wt_row` lays it
    out, so the name is cut once, here, where two cut names are kept apart."""
    from . import wt_size_text

    m = _Measure()
    r = X1 - (_pill_btn_w("Move…") + 8.0 if g.tier == "work" else 14.0)
    size_s = wt_size_text(getattr(row, "size_min", None), bool(getattr(row, "size_partial", False)))
    room = r - min(110.0, text_w(m, size_s, "num_small")) - 10.0 - X0
    repo = " ".join(str(getattr(row, "repo", "") or "").split()) or "?"
    return max(20.0, room - min(room, 120.0, text_w(m, repo, "secondary_med")) - 7.0)


def _mac_group_card(actions: Any, snap: Any, g: Any, ans: Any, n_rows: int) -> _Card:
    from . import wt_name

    card = _page_card(g.title, "Worktrees", "worktrees", ans, "wt:" + str(g.tier))
    moving, moving_tier = _mac_batch(snap)

    def draw_sum(pen: Any, y0: float) -> float:
        b = y0 + 22.0
        fw = _big(pen, str(g.count), X0, b + 2.0, 20.0, "label")
        text(pen, "folder" if g.count == 1 else "folders", "secondary_med", "belkins_cmm_sub", X0 + fw + 6.0, b)
        text(pen, g.size_text, "num", "label", X1, b, right=True)
        return y0 + 30.0

    card.add(draw_sum, key="mac-group-sum", ax=f"{g.count} folders, {g.size_text}")
    card.add(_mac_text_lines(g.line, "belkins_cmm_sub", "caption"), key="mac-group-line", tooltip=g.line, ax=g.line)
    card.add(_mac_section("The largest first", "size"), key="mac-group-section")
    shown = g.rows[:n_rows]
    labels = _fit_names([" ".join(str(getattr(r, "name", "") or "").split()) or "?" for r in shown], "caption",
                        [_mac_wt_label_w(r, g) for r in shown])
    for i, (row, label) in enumerate(zip(shown, labels)):
        draw, kw = _mac_wt_row(row, g, actions, moving, label)
        card.add(draw, key=f"mac-group-row-{i}", **kw)
    rest = g.rows[n_rows:]
    if rest:
        more_s = f"Show {len(rest)} more"
        move_rest = g.tier == "work" and moving is None
        card.add(_mac_text_lines(more_s, "belkins_cmm_aqua", "secondary_med", chevron=True, top=16.0),
                 key="mac-group-more", action=_noop, keep_open=True,
                 ax=more_s + (". Each folder in its list has its own Move…, asked first." if move_rest else ""),
                 tooltip="\n".join(wt_name(r) for r in rest[:20]) + ("\n…" if len(rest) > 20 else "")
                         + ("\nEach folder in the list has its own Move…, asked first." if move_rest else ""),
                 block_ref=_SubmenuRef(_wt_submenu(rest, actions, move=move_rest)), **ROW_HL)
    if moving is not None and g.tier == moving_tier:
        _mac_moving_parts(card, actions, moving, "mac-group-moving")
    elif g.tier in _MAC_MOVES:
        _mac_move_button(card, actions, g.tier, g.rows, "filled" if g.tier == "safe" else "quiet",
                         f"mac-group-move-{g.tier}", moving)
    card.add(_gap(6.0), key="mac-group-foot")
    return card


def _mac_group_page(actions: Any, snap: Any, g: Any, ans: Any) -> list[_Card | None]:
    n = min(MAC_GROUP_ROWS, g.count)
    card = _mac_group_card(actions, snap, g, ans, n)
    while n > 1 and _stack_h([card]) > MAC_TAB_PT:
        n -= 1
        card = _mac_group_card(actions, snap, g, ans, n)
    return [card]


# ---- Memory -------------------------------------------------------------------------------------

def _mac_name_row(title: str, note: str, figure: str, pill: str = "", kind: str = "quiet") -> Callable[[Any, float], float]:
    def draw(pen: Any, y0: float) -> float:
        b = y0 + 17.0
        r = X1
        if pill:
            r -= _row_pill(pen, pill, y0 + 12.5, kind) + 8.0
        # The figure may use the room a short title leaves ("3 running, 0 waiting" was cut at 110 pt on the
        # real screen, 5 Dec 2026); never less than 110 pt.
        room_for_figure = max(110.0, r - X0 - text_w(pen, title, "secondary_med") - 12.0)
        fw = text(pen, figure, "num", "label", r, b, right=True, maxw=room_for_figure)
        tw = text(pen, title, "secondary_med", "label", X0, b, maxw=r - fw - 12.0 - X0)
        if note:
            text(pen, note, "caption", "belkins_cmm_sub", X0 + tw + 7.0, b, maxw=r - fw - 12.0 - X0 - tw - 7.0)
        return y0 + 25.0

    return draw


MAC_TREND_PT = 18.0
"""A holder's six-hour line under its row: the first thing the Memory page folds."""
_MAC_PILL_GAP = 6.0


def _pill_spans(pills: tuple[str, ...], x1: float = X1) -> list[tuple[str, float, float]]:
    """Each pill's label and its left and right edge, laid left to right so the last ends at *x1*."""
    out: list[tuple[str, float, float]] = []
    right = x1
    for label in reversed(pills):
        left = right - _pill_btn_w(label)
        out.append((label, left, right))
        right = left - _MAC_PILL_GAP
    return out[::-1]


def _pills_click(hits: dict[str, Callable[[], Any]], pills: tuple[str, ...]) -> Callable[[float], None]:
    """A click on one of a row's pills runs that pill's hit; a click anywhere else does nothing.
    The two ranges never overlap: the slack around a pill stops at half the gap between them."""
    spans = _pill_spans(pills)
    slack = _MAC_PILL_GAP / 2.0

    def on_x(click_x: float) -> None:
        cx = float(click_x)
        for i, (label, x0, x1) in enumerate(spans):
            lo = x0 - (slack if i else 4.0)
            hi = x1 + (slack if i < len(spans) - 1 else 6.0)
            if lo <= cx <= hi:
                hits[label]()
                return

    return on_x


def _mac_holder_row(title: str, note: str, figure: str, pills: tuple[str, ...], reserve: float = 0.0,
                    reason: str = "") -> Callable[[Any, float], float]:
    """A ``Holding most`` row: the name, its kind, its memory, and the quiet pills its offer allows.
    *reserve* is the width the widest row's pills or words of why take (:func:`_mac_pill_reserve`):
    every row keeps its figure left of it, so
    the figures stay one column (seen on the live page, 5 Dec 2026: a row with no buttons pushed
    its figure to the edge), and a row with no pills draws *reason* there instead."""
    def draw(pen: Any, y0: float) -> float:
        b = y0 + 17.0
        r = X1
        spans = _pill_spans(pills)
        for label, x0, x1 in spans:
            _row_pill(pen, label, y0 + 12.5, "quiet", x1=x1)
        if reserve > 0.0:
            r = X1 - reserve - 8.0
            if reason and not spans:
                text(pen, reason, "caption", "belkins_cmm_sub", X1, b, right=True, maxw=reserve)
        elif spans:
            r = spans[0][1] - 8.0
        fw = text(pen, figure, "num", "label", r, b, right=True, maxw=110.0)
        tw = text(pen, title, "secondary_med", "label", X0, b, maxw=r - fw - 12.0 - X0)
        if note and not pills:
            text(pen, note, "caption", "belkins_cmm_sub", X0 + tw + 7.0, b, maxw=r - fw - 12.0 - X0 - tw - 7.0)
        return y0 + 25.0

    return draw


def _trend_xy(trend: Any, x0: float, x1: float, top: float, h: float) -> list[list[tuple[float, float]]]:
    """The trend's measured points placed in a six-hour window (the newest at *x1*), one run per
    segment, exactly one placed point per measured point. The height spans the run's low to high,
    and never less than a quarter of the high, so a few megabytes of noise do not draw a cliff."""
    from . import APP_TREND_WINDOW_MIN

    span = max(float(trend.high - trend.low), 0.25 * float(trend.high), 1.0)
    floor = float(trend.high) - span
    width = x1 - x0
    out: list[list[tuple[float, float]]] = []
    for seg in trend.segments:
        out.append([(x1 - width * (age / APP_TREND_WINDOW_MIN), top + h - h * ((float(v) - floor) / span))
                    for age, v in seg])
    return out


def _polyline(pen: Any, pts: list[tuple[float, float]], role: str, width: float = 1.3) -> None:
    """A line through *pts*; one point is a dot. A pen that records lines draws through its own
    ``polyline``; the measuring pen draws nothing."""
    if isinstance(pen, _Measure) or not pts:
        return
    own = getattr(pen, "polyline", None)
    if callable(own):
        own(pts, role, width)
        return
    if len(pts) == 1:
        pen.circle(pts[0][0] - width, pts[0][1] - width, 2.0 * width, role)
        return
    try:
        from AppKit import NSBezierPath, NSMakePoint
    except Exception:  # noqa: BLE001 - no AppKit: nothing to draw on
        return
    path = NSBezierPath.bezierPath()
    path.moveToPoint_(NSMakePoint(*pts[0]))
    for x, y in pts[1:]:
        path.lineToPoint_(NSMakePoint(x, y))
    path.setLineWidth_(width)
    path.setLineJoinStyle_(1)  # round
    pen.color(role).setStroke()
    path.stroke()


def _mac_trend_row(trend: Any) -> Callable[[Any, float], float]:
    """A holder's memory over the last six hours, the row's full width (the section head says
    ``last 6 h``): the line only where points were measured, in the bar's colour for other apps
    so it never reads as a button. A rule under it was tried and read as a double underline."""
    def draw(pen: Any, y0: float) -> float:
        for run in _trend_xy(trend, X0, X1, y0 + 2.0, 10.0):
            _polyline(pen, run, "mac_seg_apps", 1.4)
        return y0 + MAC_TREND_PT

    return draw

    return draw


def _mac_holder_apps(snapshot: Any, holders: tuple[Any, ...]) -> list[tuple[Any, tuple[str, ...], str, Any]]:
    """For each holder: its offer, its pills, the line that says why a move is not offered, and
    its trend (``None`` when there is no line to draw). Offers are read from this snapshot."""
    from . import app_offer_for, app_trend, holder_app_note, holder_app_pills

    apps = tuple(getattr(snapshot, "apps", ()) or ())
    out = []
    for h in holders:
        offer = app_offer_for(h, apps)
        out.append((offer, holder_app_pills(h, offer), holder_app_note(h, offer), app_trend(offer)))
    return out


def _mac_pill_reserve(apps_of: list[tuple[Any, tuple[str, ...], str, Any]], reasons: tuple[str, ...] = ()) -> float:
    """The width of the column right of the figures: the widest row's pills, or the widest
    few words of why a row has none, or 0 when no row has either. The words count too: on a
    page where no row has a button (sessions not read, every big app a session host or a
    terminal) a reserve of pills alone was 0, and no row said why (review w4, CONSIDER 2)."""
    widths = [X1 - _pill_spans(pills)[0][1] for _o, pills, _w, _t in apps_of if pills]
    widths += [text_w(_Measure(), reason, "caption") for reason in reasons if reason]
    return max(widths) if widths else 0.0


def _holder_moves(offer: Any, pills: tuple[str, ...], actions: Any,
                  reach: str = "") -> tuple[dict[str, Callable[[], Any]], str]:
    """A holder row's click map and the tooltip words for its pills, keyed on the labels
    :func:`holder_app_pills` returns (``APP_QUIT_LABEL``, ``APP_RESTART_LABEL``), never on
    literals: reworded labels with a literal map would leave a pill with no click, or raise
    while the Memory page is built. The offer is bound here, from the snapshot that drew the
    row: a click sends exactly it, and nothing about it is kept anywhere else. *reach* is what a
    quit frees where that is less than the row's figure (``4.6 GB``): the Quit pill's words name it."""
    from . import APP_QUIT_LABEL, APP_RESTART_LABEL

    quit_fn, restart_fn = _act(actions, "app_quit"), _act(actions, "app_restart")
    frees = f", which frees about {reach}" if reach else ""
    moves: dict[str, tuple[Callable[[], Any], str]] = {
        APP_QUIT_LABEL: ((lambda o=offer: quit_fn(o)),
                         f"{APP_QUIT_LABEL} asks first, then asks the app to quit{frees}; it may ask to save."),
        APP_RESTART_LABEL: ((lambda o=offer: restart_fn(o)),
                            f"{APP_RESTART_LABEL} asks first, then quits it and opens it again."),
    }
    return {p: moves[p][0] for p in pills}, " ".join(moves[p][1] for p in pills)


def _mac_queue_line(snapshot: Any) -> str:
    """The heavy-check queue in :func:`heavy_queue.queue_words`'s words, the one line the native
    menus print too, so two surfaces never disagree. ``None`` (Capacity off, or before its first
    pass) is ``not read``: nothing says ``hq`` is missing. The queue's own words (its
    ``unavailable`` reason) are never drawn: they can name a path."""
    from ..heavy_queue import queue_words

    return queue_words(getattr(snapshot, "queue", None))


_CONTAINER_KEY = "container_vm"
"""The Capacity group's key of the container VM (``apps._KEEPS_GROUP_FIGURE``): the holder row
with this key carries the containers' submenu (SPEC-CAPACITY 19.3)."""


def _mac_container_submenu(snapshot: Any, offer: Any, actions: Any) -> tuple[tuple[str, str, str, Any], ...]:
    """The container row's native submenu: :func:`container_lines` from ``UiSnapshot.containers``
    (nothing to click on them), then ``Open <app>`` sending exactly this row's offer through
    ``app_open`` when the row has an offer and this build has the action."""
    from . import container_lines

    out: list[tuple[str, str, str, Any]] = [(left, right, tip, None) for left, right, tip in
                                            container_lines(getattr(snapshot, "containers", None))]
    app_open = getattr(actions, "app_open", None)
    if offer is not None and callable(app_open):
        title = " ".join(str(getattr(offer, "title", "") or "").split()) or "the app"
        out.append((f"Open {title}", "", f"Opens {title}. Its memory limit is set in its own settings.",
                    (lambda o=offer: app_open(o))))
    return tuple(out)


def _mac_mcp_line(card: _Card, snapshot: Any) -> None:
    """The MCP sentence as one line whose submenu lists each kind's words with its tip
    (SPEC-CAPACITY 19.1, 19.7); nothing when the sentence is empty (no server runs)."""
    from . import mcp_idle_words, mcp_line

    sentence, kinds = mcp_line(snapshot)
    if not sentence:
        return
    kw: dict[str, Any] = {}
    idle = mcp_idle_words(snapshot)
    tip = sentence + (f"\n{idle}" if idle else "")
    if kinds:
        # Names, then the figure: a row too wide for the submenu loses part of its names and
        # keeps its figure (SPEC-CAPACITY 19.1 as joined).
        tip += "\nEach kind, with its memory and its calls since yesterday, is in this line's submenu."
        kw = {"action": _noop, "keep_open": True,
              "block_ref": _SubmenuRef(tuple((names, figure, k_tip, None) for names, figure, k_tip in kinds)),
              **ROW_HL}
    card.add(_mac_text_lines(sentence, "label", "caption_med", top=15.0, chevron=bool(kinds)), key="mac-mem-mcp",
             tooltip=tip, ax=sentence + (". Its kinds are in its submenu." if kinds else ""), **kw)


def _mac_memory_card(snapshot: Any, actions: Any, room: Any, parts: Any, ans: Any, holders_n: int,
                     lines_n: int = MAC_HOLDERS_SHOWN, tuning_n: int | None = None) -> _Card:
    """The Memory page. *holders_n* holders are drawn, and the six-hour lines of the first
    *lines_n* of them that have one; the first *tuning_n* tuning findings (all when ``None``)."""
    global _CONTAINERS_ASK
    from .. import capacity as C
    from . import app_trend_tip, mac_savers, memory_holders, tuning_lines

    cap = getattr(snapshot, "capacity", None)
    card = _page_card("Memory", "Mac", "overview", ans, "memory")
    tip = _mac_key_tip(parts)
    card.add(_mac_bar(parts), key="mac-mem-bar", tooltip=tip, ax=tip.replace("\n", ", "))
    card.add(_mac_key(parts), key="mac-mem-key", tooltip=tip)
    swap_s = f"Swap {C.fmt_size(parts.swap)}" if parts.swap is not None else "Swap unknown"
    card.add(_mac_text_lines(swap_s, "belkins_cmm_sub", "caption"), key="mac-mem-swap", ax=swap_s)
    share = parts.wall
    tone = _wall_tone(share)
    card.add(_hair(), key="mac-mem-r1")
    if share is not None:
        pct_s = f"{C.wall_pct(share)}% of what macOS allows"

        def draw_wall(pen: Any, y0: float) -> float:
            b = y0 + 18.0
            text(pen, "Compressed memory", "secondary_med", "label", X0, b)
            text(pen, pct_s, "num", SEV_TEXT.get(tone, "label") if tone else "belkins_cmm_sub", X1, b, right=True)
            y = b + 9.0
            pen.bar(X0, y, W_INNER, 7.0, 100.0 * share, {"crit": "belkins_crit_fill", "warn": "belkins_warn_fill"}.get(
                tone, "belkins_cmm_icon"), "belkins_track")
            for mark in (C.WALL_NEAR, C.WALL_AT):
                tx = X0 + W_INNER * mark
                pen.rrect(tx - 0.5, y - 2.0, 1.0, 11.0, 0.5, "label" if tone else "belkins_cmm_sub")
            words = ("At the limit macOS starts ending processes" if tone
                     else "Marks at 80% and 90%. macOS ends processes at the limit")
            text(pen, words, "caption", SEV_TEXT.get(tone, "belkins_cmm_sub") if tone else "belkins_cmm_sub", X0,
                 y + 22.0, maxw=W_INNER)
            return y + 29.0

        card.add(draw_wall, key="mac-mem-wall", ax=f"Compressed memory {pct_s}",
                 tooltip=f"Compressed memory is at {pct_s}; macOS ends processes at the limit.")
    else:
        card.add(_mac_text_lines("Compressed memory: unknown", "belkins_cmm_sub", "caption_med"), key="mac-mem-wall",
                 ax="Compressed memory: unknown")
    if parts.claimed is not None and parts.ram is not None:
        if parts.claimed > parts.ram:
            claim_s = (f"Processes have claimed {C.fmt_size(parts.claimed)}. What does not fit in "
                       f"{C.fmt_size(parts.ram)} macOS keeps compressed or in swap.")
        else:
            claim_s = f"Processes have claimed {C.fmt_size(parts.claimed)} of {C.fmt_size(parts.ram)}."
        card.add(_mac_text_lines(claim_s, "belkins_cmm_sub", "caption"), key="mac-mem-claimed", ax=claim_s,
                 tooltip=claim_s)
    holders = memory_holders(cap, holders_n)
    container_row = False
    if holders:
        apps_of = _mac_holder_apps(snapshot, holders)
        n_lines = min(lines_n, sum(1 for _o, _p, _w, t in apps_of if t is not None))
        card.add(_hair(), key="mac-mem-r2")
        card.add(_mac_section("Holding most", "memory, last 6 h" if n_lines else "memory"), key="mac-mem-holding")
        lines_left = n_lines
        from . import holder_app_reason, holder_quit_reach, holder_quit_words, holder_tip

        reasons = tuple(holder_app_reason(h, offer) for h, (offer, _p, _w, _t) in zip(holders, apps_of))
        reserve = _mac_pill_reserve(apps_of, reasons)
        for i, (h, (offer, pills, why_not, trend), reason) in enumerate(zip(holders, apps_of, reasons)):
            size_s = C.fmt_size(h.bytes)
            # SPEC-CAPACITY 17.7: a figure that leaves a VM out says so where the figure is read.
            fig_note = str(getattr(offer, "figure_note", "") or "") if offer is not None else ""
            # The row is the whole group; a quit may reach less (17.7): promise only that.
            reach = holder_quit_reach(h, offer)
            tip = holder_tip(h, offer) + (f"\n{why_not}" if why_not else "") + (f"\n{fig_note}" if fig_note else "")
            ax = f"{h.title}: {size_s}"
            if reach is not None:
                ax += f". {holder_quit_words(h, offer)}"
            if reason:
                ax += f". Quit and Restart not offered: {reason}"
            kw: dict[str, Any] = {}
            if pills:
                hits, says = _holder_moves(offer, pills, actions, C.fmt_size(reach) if reach is not None else "")
                tip += "\n" + says
                ax += ". " + ", ".join(f"{p} button" for p in pills) + ": you are asked first."
                kw = {"action": hits[pills[0]], "on_click_x": _pills_click(hits, pills), "keep_open": False}
            if h.key == _CONTAINER_KEY and not h.system:
                # SPEC-CAPACITY 19.3: the containers in this row's submenu, read when the page
                # opens. The pills keep their action; a row with none gets a no-op so AppKit
                # keeps the item enabled and its submenu opens on hover.
                container_row = True
                kw.setdefault("action", _noop)
                kw.setdefault("keep_open", True)
                kw["block_ref"] = _SubmenuRef(_mac_container_submenu(snapshot, offer, actions),
                                              live_rows=lambda newest, o=offer, a=actions: _mac_container_submenu(
                                                  newest, o, a))
                tip += "\nIts containers are in this row's submenu."
                ax = ax.rstrip(".") + ". Its containers are in its submenu."
            card.add(_mac_holder_row(h.title, "" if h.system else "app", size_s, pills, reserve, reason),
                     key=f"mac-mem-holder-{i}",
                     tooltip=tip, ax=ax, **kw)
            if trend is not None and lines_left > 0:
                lines_left -= 1
                trend_tip = app_trend_tip(h.title, trend)
                card.add(_mac_trend_row(trend), key=f"mac-mem-trend-{i}", tooltip=trend_tip, ax=trend_tip)
    ask = getattr(actions, "containers_read", None)
    _CONTAINERS_ASK = ask if container_row and callable(ask) else None
    _mac_mcp_line(card, snapshot)
    savers = mac_savers(room)
    tuning = tuning_lines(snapshot)
    tuning = tuning if tuning_n is None else tuning[:max(0, tuning_n)]
    if savers or tuning:
        card.add(_hair(), key="mac-mem-r3")
        card.add(_mac_section("Ways to free memory here"), key="mac-mem-ways")
        lefts = tuple(getattr(cap, "leftovers", ()) or ())
        for i, s in enumerate(savers):
            if s.action == "sessions":
                pill, hit = "Show", _go("sessions")
                kw: dict[str, Any] = {"action": hit, "on_click_x": _pill_click("Show", hit), "keep_open": True}
            else:
                from . import leftover_action

                targets = tuple(lf for lf in lefts if leftover_action(lf) == "stop")
                stop = _act(actions, "capacity_stop")
                pill = "Stop…" if targets else ""
                kw = {}
                if targets:
                    hit_s = (lambda t=targets: stop(t))
                    kw = {"action": hit_s, "on_click_x": _pill_click("Stop…", hit_s), "keep_open": False}
            card.add(_mac_name_row(s.title, "", s.figure or "size unknown", pill), key=f"mac-mem-saver-{i}",
                     ax=f"{s.title}: {s.figure or 'size unknown'}" + (f". {pill} button." if pill else ""),
                     tooltip=f"{s.title}: {s.figure or 'size unknown'}", **kw)
        # SPEC-CAPACITY 19.2, 19.7: each tuning finding as one line in the report's own words,
        # after the savers that act now (a finding is a habit over days, and offers no click).
        for i, (text_s, tip) in enumerate(tuning):
            card.add(_mac_text_lines(text_s, "belkins_cmm_sub", "caption", top=15.0), key=f"mac-mem-tuning-{i}",
                     tooltip=tip or text_s, ax=text_s)
    q_s = _mac_queue_line(snapshot)
    card.add(_hair(), key="mac-mem-r4")
    card.add(_mac_name_row("Heavy checks", "", q_s), key="mac-mem-queue", ax=f"Heavy checks: {q_s}",
             tooltip=f"Heavy checks: {q_s}")
    settings = getattr(snapshot, "settings", None) or {}
    on = bool(settings.get("capacity_notifications_enabled", True))
    set_setting = _act(actions, "set_setting")

    def draw_switch(pen: Any, y0: float) -> float:
        b = y0 + 19.0
        symbol(pen, "bell.fill" if on else "bell.slash", X0, b - 4.0, 10.5, "belkins_cmm_aqua", "semibold")
        text(pen, "Notify me when memory runs low", "secondary_med", "label", X0 + 18.0, b, maxw=W_INNER - 60.0)
        sw, sh = 34.0, 20.0
        x, y = X1 - sw, y0 + 5.0
        pen.rrect(x, y, sw, sh, sh / 2.0, "belkins_cmm_aqua" if on else "belkins_track")
        pen.circle(x + (sw - sh + 2.0 if on else 2.0), y + 2.0, sh - 4.0, "belkins_card")
        return y0 + 30.0

    card.add(draw_switch, key="mac-mem-notify", action=lambda: set_setting("capacity_notifications_enabled", not on),
             keep_open=True, ax=f"Notify me when memory runs low: {'on' if on else 'off'}",
             tooltip="Notify me when memory runs low: " + ("on (click to turn off)" if on else "off (click to turn on)"),
             **ROW_HL)
    opener = _act(actions, "open_activity_monitor")
    card.add(_mac_text_lines("Open Activity Monitor", "label", "secondary_med", icon="gauge.with.dots.needle.33percent",
                             chevron=True, top=17.0), key="mac-mem-am", action=lambda: opener(), keep_open=False,
             ax="Open Activity Monitor", tooltip="Open Activity Monitor", **ROW_HL)
    card.add(_gap(4.0), key="mac-mem-foot")
    return card


def _mac_memory_page(snapshot: Any, actions: Any, room: Any, parts: Any, ans: Any) -> list[_Card | None]:
    """The Memory page folded to fit: the six-hour lines go first, from the bottom up (each is
    :data:`MAC_TREND_PT` tall, so how many go is arithmetic), then holders, from the bottom up.
    No row and no type is ever made smaller.

    Wave 7 (SPEC-CAPACITY 19.7): after the six-hour lines and before any holder, the tuning
    findings fold, from the bottom up (a habit measured over days, which ``bswap capacity
    tuning`` prints whole; a holder is what holds memory now). The MCP line and the container
    row's submenu never fold: the one is a single line, the other adds no height."""
    n = MAC_HOLDERS_SHOWN
    lines = n
    card = _mac_memory_card(snapshot, actions, room, parts, ans, n, lines)
    over = _stack_h([card]) - MAC_TAB_PT
    if over > 0:
        drawn = sum(1 for _h, _d, kw in card.parts if str(kw.get("key", "")).startswith("mac-mem-trend-"))
        lines = max(0, drawn - math.ceil(over / MAC_TREND_PT))
        card = _mac_memory_card(snapshot, actions, room, parts, ans, n, lines)
    while lines > 0 and _stack_h([card]) > MAC_TAB_PT:
        lines -= 1
        card = _mac_memory_card(snapshot, actions, room, parts, ans, n, lines)
    tuning = sum(1 for _h, _d, kw in card.parts if str(kw.get("key", "")).startswith("mac-mem-tuning-"))
    while tuning > 0 and _stack_h([card]) > MAC_TAB_PT:
        tuning -= 1
        card = _mac_memory_card(snapshot, actions, room, parts, ans, n, lines, tuning)
    while n > 1 and _stack_h([card]) > MAC_TAB_PT:
        n -= 1
        card = _mac_memory_card(snapshot, actions, room, parts, ans, n, 0, tuning)
    return [card]


# ---- the tab ------------------------------------------------------------------------------------

def mac_page_cards(snapshot: Any, actions: Any) -> dict[str, list[_Card | None]]:
    """Every page of the Mac tab as its cards, keyed by page, each folded to fit
    :data:`MAC_TAB_PT`. A group page exists only while its group has a row."""
    from .. import control as CTL
    from . import capacity_view, mac_answer, memory_parts, worktree_tiers

    room = getattr(snapshot, "control", None)
    if not isinstance(room, CTL.ControlRoom):
        room = None
    cap = getattr(snapshot, "capacity", None)
    view = capacity_view(cap)
    current = view is not None and view.ok and not bool(getattr(cap, "stale", False)) and (
        room is None or CTL.machine_current(room))
    parts = memory_parts(cap) if current else memory_parts(None)
    ans = mac_answer(room, cap)
    snap = getattr(snapshot, "worktrees", None)
    pages: dict[str, list[_Card | None]] = {
        "overview": _mac_overview(snapshot, actions, room, view, parts, ans, current),
        "sessions": _mac_sessions_page(snapshot, actions, room, view, ans),
        "memory": _mac_memory_page(snapshot, actions, room, parts, ans),
    }
    pages["worktrees"] = _mac_worktrees_page(actions, snap, ans)
    for g in worktree_tiers(snap) or ():
        pages[g.page] = _mac_group_page(actions, snap, g, ans)
    return pages


def _mac_tab_blocks(snapshot: Any, actions: ThemeActions) -> list[Block]:
    """The Mac tab: every page built from this snapshot, one shown at a time by the page state."""
    pages = mac_page_cards(snapshot, actions)
    built = frozenset(pages)
    out: list[Block] = []
    for page, cards in pages.items():
        blocks = _stack(cards)
        for blk in blocks:
            blk.is_visible = lambda p=page: _mac_page_shown(built) == p
            blk.mac_page = page  # type: ignore[attr-defined]
        out += blocks
    return out


def set_mac_subtab(sub: str) -> None:
    """Older callers' name: ``sessions`` and ``worktrees`` open those pages."""
    if sub in ("sessions", "worktrees"):
        set_mac_page(sub)


def get_mac_subtab() -> str:
    return "worktrees" if _MAC_PAGE == "worktrees" or _MAC_PAGE.startswith("wt:") else "sessions"


# ------------------------------------------- Mac tab: worktrees (SPEC-CAPACITY 14.8) ---
#
# Every word comes from ``themes.worktrees_view``, the model the native menus draw too. The view
# leads with what could be lost (red team K4): on this Mac 220 worktrees held work and none could
# go. A row is its repository's folder name, its own folder name and its evidence phrase; a
# click on a row reveals its folder through the worker by its token, never by a path.

_WT_PILL_PAD = 6.0


def _wt_submenu(rows: Any, actions: ThemeActions, *, move: bool = False) -> tuple[tuple[str, str, str, Any], ...]:
    """A group's rows as a native submenu: ``(names, figure, tooltip, action)`` per row (the
    repository and folder, then the evidence and age); the action reveals the folder through the
    worker, or is ``None`` for a row with no folder to show. ``app`` attaches it to the block's
    menu item and fits each title, cutting the names first.

    With *move* (the ``Hold work`` group's overflow while no batch runs, SPEC-CAPACITY 18.2) a
    row whose own tier is ``work`` carries the drawn row's ``Move…`` instead: one folder, exactly
    that row, asked first, its verdict read again at the move. A row of any other tier keeps the
    reveal: a kept folder is never offered a move here."""
    from . import wt_can_reveal, wt_row_line, wt_row_parts, wt_tier

    reveal = getattr(actions, "worktree_reveal", None)
    one = _act(actions, "worktree_trash_one")
    out: list[tuple[str, str, str, Any]] = []
    for row in rows:
        line = wt_row_line(row)
        names, figure = wt_row_parts(row)
        if move and wt_tier(row) == "work":
            out.append((names, f"{figure} · Move…" if figure else "Move…",
                        line + "\nMove…: you are asked first; the folder is checked again before it moves.",
                        (lambda r=row: one(r))))
            continue
        act = (lambda r=row: reveal(r)) if callable(reveal) and wt_can_reveal(row) else None
        out.append((names, figure, line + ("\nClick to show its folder in Finder." if act else ""), act))
    return tuple(out)


def _with_submenu(blocks: list[Block], key: str, rows: tuple[tuple[str, str, str, Any], ...]) -> None:
    for blk in blocks:
        if blk.key == key:
            blk.submenu_rows = rows  # type: ignore[attr-defined]


@dataclass(frozen=True)
class WtFold:
    """How far the Worktrees side has folded to fit: offered rows drawn one by one, whether each
    carries its evidence as a second line, and trashed rows drawn one by one."""

    offered: int = 6
    notes: bool = True
    trashed: int = 4


def _wt_wrap(text_s: str, fk: str, width: float) -> list[str]:
    """:func:`_mac_wrap`, except that a count keeps the word after it on its line: a break in
    "· 8 / could not be read" read as two facts. Nothing is cut."""
    words = text_s.split()
    chunks: list[str] = []
    i = 0
    while i < len(words):
        if words[i].isdigit() and i + 1 < len(words):
            chunks.append(f"{words[i]} {words[i + 1]}")
            i += 2
        else:
            chunks.append(words[i])
            i += 1
    m = _Measure()
    lines: list[str] = []
    cur = ""
    for chunk in chunks:
        trial = f"{cur} {chunk}" if cur else chunk
        if cur and text_w(m, trial, fk) > width:
            lines.append(cur)
            cur = chunk
        else:
            cur = trial
    if cur:
        lines.append(cur)
    return lines


def _wt_lines(text_s: str, role: str, key: str, fk: str = "caption", *, tooltip: str = "",
              chevron: bool = False) -> tuple[Callable[[Any, float], float], str]:
    """*text_s* wrapped at spaces onto as many 15 pt lines as it needs (nothing is cut)."""
    width = W_INNER - (12.0 if chevron else 0.0)
    lines = _wt_wrap(text_s, fk, width) or [text_s]

    def draw(pen: Any, y0: float) -> float:
        for i, line in enumerate(lines):
            text(pen, line, fk, role, X0, y0 + 13.0 + i * MAC_SENTENCE_LINE_PT, maxw=width)
        if chevron:
            symbol(pen, "chevron.right", X1 - 7.0, y0 + 9.6, 8.0, "belkins_cmm_sub", "semibold")
        return y0 + 5.0 + MAC_SENTENCE_LINE_PT * len(lines)

    return draw, key


def _noop() -> None:
    """A group row's click: the row is a submenu's parent, so the click itself does nothing and
    keeps the menu open (an action makes the row highlight under the pointer)."""
    return None


def _wt_pill_row(left_s: str, right_s: str, pill_s: str, note: str) -> Callable[[Any, float], float]:
    def draw(pen: Any, y0: float) -> float:
        b = y0 + 16.5
        pw = _row_pill(pen, pill_s, y0 + 12.0, "quiet")
        right = X1 - pw - _WT_PILL_PAD
        rw = text(pen, right_s, "caption_med", "belkins_cmm_sub", right, b, right=True, maxw=130.0)
        text(pen, left_s, "secondary_med", "label", X0, b, maxw=max(40.0, right - rw - 6.0 - X0))
        if note:
            text(pen, note, "caption", "belkins_cmm_sub", X0, b + 14.0, maxw=W_INNER)
            return y0 + MAC_ROW_PT + 14.0
        return y0 + MAC_ROW_PT

    return draw


def _on_pill(pill_s: str, hit: Callable[[], Any], miss: Callable[[], Any] | None) -> Callable[[float], None]:
    """A click on the pill at the row's right runs *hit*; anywhere else *miss* (or nothing)."""
    x0 = X1 - _pill_w(_Measure(), pill_s)

    def on_x(click_x: float) -> None:
        if x0 - 4.0 <= float(click_x) <= X1 + 6.0:
            hit()
        elif miss is not None:
            miss()

    return on_x


def _wt_card_trashed(actions: ThemeActions, view: Any, fold: WtFold) -> tuple[_Card, list[tuple[str, Any]]]:
    """``In the Trash, can be put back``: each row with Put back (asked first); the rows past
    the fold in one line whose submenu puts each back."""
    from . import wt_clock, wt_name

    card = _Card("belkins_card", "belkins_card_edge", rule="belkins_cmm_aqua")
    subs: list[tuple[str, Any]] = []
    put_back = getattr(actions, "worktree_put_back", None)

    def draw_head(pen: Any, y0: float) -> float:
        base = y0 + HEAD_BASE
        symbol(pen, "arrow.uturn.backward", X0, base - 4.0, 11.0, "belkins_cmm_aqua", "semibold")
        text(pen, view.trashed_title, "title", "label", X0 + 18.0, base, maxw=W_INNER - 18.0)
        return base + HEAD_AFTER

    card.add(draw_head, key="belkins-wt-trash-head", ax=view.trashed_title,
             tooltip=view.trashed_title + "\nPut back works while this panel keeps running and nothing prunes "
                                          "git's record of the folder.")
    card.add(_hair(), key="belkins-wt-trash-rule")
    items = tuple(view.trashed)
    for i, item in enumerate(items[: fold.trashed]):
        moved = f"moved {wt_clock(item.moved_at)}"
        kw: dict[str, Any] = {}
        if callable(put_back):
            def back(t: Any = item) -> None:
                put_back(t)

            kw = {"action": back, "keep_open": False, **ROW_HL}
        card.add(_wt_pill_row(wt_name(item), moved, "Put back", ""), key=f"belkins-wt-trash-{i}",
                 tooltip=f"{wt_name(item)}: {moved}\nPut back: you are asked first.",
                 ax=f"{wt_name(item)}, {moved}. Put back button: you are asked first.", **kw)
    hidden = items[fold.trashed:]
    if hidden:
        more_s = f"+{len(hidden)} more in the Trash"
        card.add(_mac_line(more_s, chevron=True), key="belkins-wt-trash-more", ax=more_s, action=_noop,
                 keep_open=True, tooltip="\n".join(wt_name(t) for t in hidden), **ROW_HL)
        rows = tuple((f"Put back {wt_name(t)}", f"moved {wt_clock(t.moved_at)}",
                      f"{wt_name(t)}: moved {wt_clock(t.moved_at)}\nYou are asked first.",
                      (lambda t=t: put_back(t)) if callable(put_back) else None) for t in hidden)
        subs.append(("belkins-wt-trash-more", rows))
    card.add(_gap(6.0), key="belkins-wt-trash-foot")
    return card, subs


def _render_antigravity_tab(
    snapshot: Any,
    now: float,
    actions: ThemeActions,
    subtab: str = "gemini",
) -> list[Block]:
    """Dedicated `AGY` tab: Header + Status & Activity + Quota Buckets + Models Matrix + Quick Actions."""
    blocks: list[Block] = []
    enabled = bool(snapshot.settings.get("antigravity_enabled", True))
    agy = getattr(snapshot, "antigravity", None)
    probe_mode = str(getattr(agy, "probe_mode", "") or "").lower() if agy is not None else ""
    cfg_plan = str(snapshot.settings.get("antigravity_plan", "auto") or "auto").lower()
    plan_tier = str(getattr(agy, "plan_tier", cfg_plan) or cfg_plan).lower() if agy is not None else cfg_plan
    plan_badge = _AGY_PLAN_LABELS.get(plan_tier, "Auto")

    def _do_refresh() -> None:
        global _LAST_AGY_NOTE
        _LAST_AGY_NOTE = "Refreshing Antigravity probes…"
        fn = getattr(actions, "refresh_antigravity", None)
        if callable(fn):
            fn()

    def _do_open_app() -> None:
        fn = getattr(actions, "open_antigravity_app", None)
        if callable(fn):
            fn()

    def _do_copy_key() -> None:
        global _LAST_AGY_NOTE
        _copy_text("bswap agy key set", actions)
        _LAST_AGY_NOTE = "Copied `bswap agy key set` ✓"

    def _do_copy_hook() -> None:
        global _LAST_AGY_NOTE
        _copy_text("bswap agy hook", actions)
        _LAST_AGY_NOTE = "Copied `bswap agy hook` ✓"

    # Disabled state
    if not enabled or probe_mode == "disabled":
        card = _Card("belkins_card", "belkins_card_edge", rule="belkins_agy_rule")

        def draw_disabled_head(pen: Any, y0: float) -> float:
            base = y0 + HEAD_BASE
            symbol(pen, "atom", X0, base - 4.0, 11.5, "belkins_agy_rule", "semibold")
            text(pen, "Antigravity · Gemini", "title", "label", X0 + 18.0, base)
            pw = _pill_w(pen, "Disabled")
            pen.pill("Disabled", X1 - pw, base - 0.5, F["tag"][0], role="belkins_cmm_sub", bg="belkins_plan_pill", weight="semibold")
            return base + HEAD_AFTER

        def draw_disabled_body(pen: Any, y0: float) -> float:
            b = y0 + 16.0
            pw = _pill_w(pen, "Enable AGY")
            pen.pill("Enable AGY", X1 - pw, b - 0.5, F["tag"][0], role="belkins_agy_text", bg="belkins_agy_pill", weight="semibold")
            text(pen, "Antigravity monitoring is turned off in Settings.", "caption", "belkins_cmm_sub", X0, b, maxw=W_INNER - pw - 8.0)
            return b + 12.0

        def _enable_agy() -> None:
            global _LAST_AGY_NOTE
            _LIVE_SETTINGS["antigravity_enabled"] = True
            if callable(getattr(actions, "set_setting", None)):
                actions.set_setting("antigravity_enabled", True)
            _do_refresh()

        card.add(draw_disabled_head, key=f"belkins-agy-head-{subtab}", ax="Antigravity Gemini Disabled")
        card.add(_hair(), key=f"belkins-agy-dis-rule-{subtab}")
        card.add(
            draw_disabled_body,
            key=f"belkins-agy-dis-body-{subtab}",
            ax="Enable Antigravity monitoring",
            tooltip="Click to enable Antigravity & Gemini Models monitoring",
            action=_enable_agy,
            keep_open=True,
            **ROW_HL,
        )
        card.add(_gap(6.0), key=f"belkins-agy-dis-foot-{subtab}")
        return card.blocks(4.0, TAIL_GAP)

    # Active / awaiting state
    health = getattr(agy, "service_health", None) if agy is not None else None
    h_status = str(getattr(health, "status", "unknown") or "unknown").lower()
    h_headline = _safe_agy_str(getattr(health, "headline", ""), max_len=92) if health is not None else ""
    act = getattr(agy, "activity", None) if agy is not None else None
    api_status = getattr(agy, "api_http_status", None) if agy is not None else None
    api_latency = getattr(agy, "api_latency_ms", None) if agy is not None else None
    api_err = _safe_agy_str(getattr(agy, "api_error", ""), max_len=64) if agy is not None else ""
    buckets = tuple(getattr(agy, "quota_buckets", ()) or ()) if agy is not None else ()
    raw_models = tuple(getattr(agy, "models", ()) or ()) if agy is not None else ()
    clean_models = [
        m
        for m in raw_models
        if _safe_agy_str(getattr(m, "display_name", "")) and _safe_agy_str(getattr(m, "model_id", ""))
    ]

    # Probe mode pill text & colours
    app_v = _short_ver(getattr(act, "app_version", "")) if act is not None else ""
    if agy is None:
        probe_lbl, probe_role, probe_bg = "Probing…", "belkins_cmm_sub", "belkins_plan_pill"
    elif h_status == "outage":
        probe_lbl, probe_role, probe_bg = "Outage", "crit_text", "belkins_crit_pill"
    elif h_status == "degraded" or api_status in (401, 403, 429):
        probe_lbl, probe_role, probe_bg = "Degraded", "warn_text", "belkins_warn_pill"
    elif probe_mode == "live_api+cli":
        probe_lbl, probe_role, probe_bg = "Live API+CLI", "good_text", "belkins_good_pill"
    elif probe_mode == "live_api":
        probe_lbl, probe_role, probe_bg = "Live API", "good_text", "belkins_good_pill"
    elif probe_mode == "cli_live":
        probe_lbl, probe_role, probe_bg = "CLI Live", "good_text", "belkins_good_pill"
    elif probe_mode == "statusline":
        probe_lbl, probe_role, probe_bg = "StatusLine", "belkins_agy_text", "belkins_agy_pill"
    else:
        probe_lbl = f"App v{app_v}" if app_v else "Catalog"
        probe_role, probe_bg = "belkins_agy_text", "belkins_agy_pill"

    # Card 1: Header + Status & Activity + Live Quota Buckets
    status_card = _Card("belkins_card", "belkins_card_edge", rule="belkins_agy_rule")

    def draw_agy_head(pen: Any, y0: float) -> float:
        base = y0 + HEAD_BASE
        symbol(pen, "atom", X0, base - 4.0, 11.5, "belkins_agy_rule", "semibold")
        cur_r = X1
        ref_lbl = "↻"
        rw = _pill_w(pen, ref_lbl)
        pen.pill(ref_lbl, cur_r - rw, base - 0.5, F["tag"][0], role="belkins_agy_text", bg="belkins_agy_pill", weight="semibold")
        cur_r -= rw + 4.5
        pw_mode = _pill_w(pen, probe_lbl)
        pen.pill(probe_lbl, cur_r - pw_mode, base - 0.5, F["tag"][0], role=probe_role, bg=probe_bg, weight="semibold")
        cur_r -= pw_mode + 4.5
        pw_plan = _pill_w(pen, plan_badge)
        if cur_r - pw_plan >= X0 + 120.0:
            pen.pill(plan_badge, cur_r - pw_plan, base - 0.5, F["tag"][0], role="belkins_plan_text", bg="belkins_plan_pill", weight="semibold")
            cur_r -= pw_plan + 4.5
        text(pen, "Antigravity · Gemini", "title", "label", X0 + 18.0, base, maxw=max(60.0, cur_r - (X0 + 18.0) - 4.0))
        return base + HEAD_AFTER - 2.0

    def on_head_click_x(click_x: float) -> None:
        m = _Measure()
        rw = _pill_w(m, "↻")
        if click_x >= (X1 - rw - 4.0):
            _do_refresh()

    status_card.add(
        draw_agy_head,
        key=f"belkins-agy-head-{subtab}",
        ax=f"Antigravity Gemini, Plan {plan_badge}, Mode {probe_lbl}. Click refresh to re-probe.",
        tooltip=f"Antigravity · Gemini\nPlan: {plan_badge} · Probe: {probe_lbl}\nClick ↻ to refresh live probes now.",
        action=_do_refresh,
        on_click_x=on_head_click_x,
        keep_open=True,
    )

    def _draw_status_inner(pen: Any, y0: float) -> float:
        px0 = X0 + 6.0
        px1 = X1 - 6.0
        inner_w = px1 - px0
        if agy is None:
            b = y0 + 17.5
            text(pen, "Probing local Antigravity surfaces & Gemini health…", "caption", "belkins_cmm_sub", px0, b, maxw=inner_w)
            return b + 11.0

        # Line 1: Local surfaces & zero-PII activity
        b1 = y0 + 16.5
        ide_v = _short_ver(getattr(act, "ide_version", "")) if act is not None else ""
        cli_ok = bool(getattr(act, "cli_installed", False)) if act is not None else False
        cli_v = _short_ver(getattr(act, "cli_version", "")) if act is not None else ""
        surf_parts = [
            f"App v{app_v}" if (act is not None and getattr(act, "app_installed", False) and app_v) else ("App ✓" if (act is not None and getattr(act, "app_installed", False)) else "App —"),
            f"IDE v{ide_v}" if (act is not None and getattr(act, "ide_installed", False) and ide_v) else ("IDE ✓" if (act is not None and getattr(act, "ide_installed", False)) else "IDE —"),
            (f"CLI v{cli_v}" if cli_v else "CLI ✓") if cli_ok else "CLI —",
        ]
        surf_s = " · ".join(surf_parts)
        act_24h = int(getattr(act, "active_24h", 0) or 0) if act is not None else 0
        running_c = int(getattr(act, "running_conversations", 0) or 0) if act is not None else 0
        act_s = f"{act_24h}/24h · {running_c} running" if (act_24h > 0 or running_c > 0) else "0/24h · idle"
        aw = text(pen, act_s, "num_small", "belkins_cmm_sub", px1, b1, right=True, maxw=112.0)
        text(pen, surf_s, "caption_med", "label", px0, b1, maxw=max(60.0, inner_w - aw - 8.0))

        # Line 2: GCP Gemini Service Health + optional API HTTP latency/error
        b2 = b1 + 16.0
        if h_status == "operational":
            h_dot, h_lbl, h_role = "belkins_good_fill", "Gemini Health: Operational", "good_text"
        elif h_status == "degraded":
            h_dot, h_lbl, h_role = "belkins_warn_fill", "Gemini Health: Degraded", "warn_text"
        elif h_status == "outage":
            h_dot, h_lbl, h_role = "belkins_crit_fill", "Gemini Health: Outage", "crit_text"
        else:
            h_dot, h_lbl, h_role = "dead_fill", "Gemini Health: Unchecked", "belkins_cmm_sub"
        pen.circle(px0, b2 - 6.6, 5.4, h_dot)
        api_right = ""
        api_right_role = "belkins_cmm_sub"
        if api_status == 200 and isinstance(api_latency, (int, float)):
            api_right = f"API {int(round(float(api_latency)))}ms"
            api_right_role = "good_text"
        elif api_err:
            api_right = api_err
            api_right_role = "warn_text"
        rw_api = text(pen, api_right, "num_small", api_right_role, px1, b2, right=True, maxw=105.0) if api_right else 0.0
        text(pen, h_lbl, "caption_med", h_role, px0 + 10.5, b2, maxw=max(60.0, inner_w - 10.5 - rw_api - 6.0))
        ink = b2 + 4.0

        # Active incident headline if degraded/outage
        if h_status in ("degraded", "outage") and h_headline:
            b_inc = ink + 13.0
            inc_role = "crit_text" if h_status == "outage" else "warn_text"
            text(pen, h_headline, "caption", inc_role, px0 + 10.5, b_inc, maxw=inner_w - 12.0)
            ink = b_inc + 4.0

        # Live Quota Bucket Gauge Bars (when statusLine quota buckets exist)
        for bkt in buckets[:4]:
            b_q = ink + 16.0
            b_lbl = _safe_agy_str(getattr(bkt, "label", "") or getattr(bkt, "bucket_id", ""), max_len=24) or "Quota"
            b_disabled = bool(getattr(bkt, "disabled", False))
            raw_u = getattr(bkt, "used_pct", None)
            u_pct = float(raw_u) if isinstance(raw_u, (int, float)) and not isinstance(raw_u, bool) else None
            if b_disabled or (u_pct is not None and u_pct >= 100.0):
                b_sev, b_fill, b_txt_role = "crit", "belkins_crit_fill", "crit_text"
            elif u_pct is not None and u_pct >= 85.0:
                b_sev, b_fill, b_txt_role = "warn", "belkins_warn_fill", "warn_text"
            else:
                b_sev, b_fill, b_txt_role = "ok", "belkins_agy_rule", "label"
            rst_s = _agy_reset_countdown(getattr(bkt, "resets_at_epoch", None), getattr(bkt, "reset_label", ""), now)
            pct_s = "Capped" if b_disabled else format_pct(u_pct)
            tw_rst = text(pen, rst_s, "num_small", "belkins_cmm_sub", px1, b_q, right=True, maxw=56.0) if rst_s else 0.0
            pct_r = px1 - (tw_rst + 6.0 if tw_rst else 0.0)
            tw_pct = text(pen, pct_s, "num_bar", b_txt_role, pct_r, b_q, right=True, maxw=46.0)
            lbl_w = 86.0
            text(pen, b_lbl, "caption_med", "belkins_cmm_sub", px0, b_q, maxw=lbl_w - 4.0)
            bar_x = px0 + lbl_w
            bar_w = max(36.0, (pct_r - tw_pct - 7.0) - bar_x)
            luxury_bar(
                pen,
                bar_x,
                b_q - 3.6,
                bar_w,
                100.0 if b_disabled else u_pct,
                b_sev,
                h=4.8,
                fill_override=b_fill,
            )
            ink = b_q + 4.0

        # Always reserve the 16.5pt status/hint strip across ALL probe modes so
        # setting _LAST_AGY_NOTE on click never clips below the fixed-height block.
        b_note = ink + 13.5
        if _LAST_AGY_NOTE:
            text(pen, _LAST_AGY_NOTE, "caption_med", "belkins_agy_text", px0, b_note, maxw=inner_w)
        elif probe_mode == "local_catalog":
            text(
                pen,
                "Run bswap agy key set or install agy CLI for live probes",
                "caption",
                "belkins_cmm_sub",
                px0,
                b_note,
                maxw=inner_w,
            )
        else:
            probed_ts = getattr(agy, "collected_at", None) or getattr(agy, "generated_at", None)
            if isinstance(probed_ts, (int, float)) and not isinstance(probed_ts, bool) and now >= float(probed_ts):
                age_s = max(0, int(round(now - float(probed_ts))))
                if age_s < 60:
                    age_lbl = f"{age_s}s ago"
                elif age_s < 3600:
                    age_lbl = f"{age_s // 60}m ago"
                else:
                    age_lbl = f"{age_s // 3600}h ago"
                calm_status = f"Last probed {age_lbl} · {probe_lbl}"
            else:
                calm_status = f"{probe_lbl} active · Click ↻ to re-probe"
            text(pen, calm_status, "caption", "belkins_cmm_sub", px0, b_note, maxw=inner_w)
        ink = b_note + 3.0

        return ink + 7.5

    def draw_status_panel(pen: Any, y0: float) -> float:
        end_y = _draw_status_inner(_Measure(), y0)
        if not isinstance(pen, _Measure):
            pen.rrect(
                X0 - 2.0,
                y0 + 1.5,
                W_INNER + 4.0,
                max(24.0, end_y - y0 - 4.5),
                9.0,
                "belkins_inner_panel",
                stroke="belkins_inner_edge",
                stroke_width=0.75,
            )
            _draw_status_inner(pen, y0)
        return end_y

    status_tip_parts = [f"Antigravity · Gemini ({probe_lbl}) · Plan {plan_badge}"]
    if h_headline:
        status_tip_parts.append(f"Health: {h_status} — {h_headline}")
    if agy is not None:
        for n in getattr(agy, "notes", ()) or ():
            sn = _safe_agy_str(n, max_len=120)
            if sn:
                status_tip_parts.append(sn)
    status_card.add(
        draw_status_panel,
        key=f"belkins-agy-status-{subtab}",
        ax=". ".join(status_tip_parts),
        tooltip="\n".join(status_tip_parts),
    )
    status_card.add(_gap(5.0), key=f"belkins-agy-status-foot-{subtab}")
    blocks += status_card.blocks(4.0, 4.0)

    # Card 2: Gemini & Antigravity Models Availability Matrix + Quick Actions
    matrix_card = _Card("belkins_card", "belkins_card_edge", rule="belkins_agy_rule")
    gemini_models = [
        m
        for m in clean_models
        if getattr(m, "family", "") in ("gemini-4", "gemini-3") or getattr(m, "provider", "") == "google"
    ]
    shown_models = gemini_models if subtab == "gemini" else clean_models

    def draw_agy_subtabs(pen: Any, y0: float) -> float:
        bar_y = y0 + 7.0
        bar_h = 25.0
        half_w = (W_INNER - 6.0) / 2.0
        pen.rrect(X0, bar_y, W_INNER, bar_h, 6.5, "belkins_subtab_bg", stroke="belkins_inner_edge", stroke_width=0.6)
        tabs_sub = (
            ("gemini", "atom", f"Gemini ({len(gemini_models)})"),
            ("all", "square.grid.2x2.fill", f"All + Partner ({len(clean_models)})"),
        )
        for idx, (sid, ic_name, slabel) in enumerate(tabs_sub):
            sx = X0 + 2.5 + idx * (half_w + 1.0)
            is_on = _AGY_SUBTAB == sid
            if is_on:
                pen.rrect(sx, bar_y + 2.0, half_w, bar_h - 4.0, 5.0, "belkins_agy_pill", stroke="belkins_agy_rule", stroke_width=0.8)
            txt_role = "belkins_agy_text" if is_on else "belkins_tab_inactive_text"
            tw_lbl = text_w(pen, slabel, "caption_med")
            ic_sz = 8.5
            tot_w = ic_sz + 4.5 + tw_lbl
            start_x = sx + max(4.0, (half_w - tot_w) / 2.0)
            symbol(pen, ic_name, start_x, bar_y + 12.5, ic_sz, txt_role, "semibold")
            text(
                pen,
                slabel,
                "caption_med",
                txt_role,
                start_x + ic_sz + 4.5,
                bar_y + 16.2,
                maxw=max(24.0, half_w - ic_sz - 10.0),
            )
        return bar_y + bar_h + 6.0

    def on_agy_subtab_click(click_x: float) -> None:
        set_agy_subtab("gemini" if click_x < W / 2.0 else "all")

    matrix_card.add(
        draw_agy_subtabs,
        key=f"belkins-agy-subtabs-{subtab}",
        ax=f"Filter models: Gemini ({len(gemini_models)}) or All + Partner ({len(clean_models)})",
        tooltip="Toggle between Gemini models and All + Partner models",
        action=lambda: set_agy_subtab("all" if _AGY_SUBTAB == "gemini" else "gemini"),
        on_click_x=on_agy_subtab_click,
        keep_open=True,
        no_hover_bg=True,
    )
    matrix_card.add(_hair(), key=f"belkins-agy-matrix-rule-{subtab}")

    if not shown_models:
        def draw_empty_models(pen: Any, y0: float) -> float:
            b = y0 + 16.0
            text(pen, "No model entries yet — click Refresh to probe.", "caption", "belkins_cmm_sub", X0 + 2.0, b, maxw=W_INNER - 4.0)
            return y0 + 24.0

        matrix_card.add(
            draw_empty_models,
            key=f"belkins-agy-empty-{subtab}",
            ax="No Antigravity models loaded yet.",
        )
    else:
        for idx, mrow in enumerate(shown_models):
            disp = _safe_agy_str(getattr(mrow, "display_name", ""), max_len=40)
            dot_role, pill_lbl, pill_role, pill_bg = _agy_status_visual(mrow, probe_mode, now=now)
            meta_txt, meta_role = _agy_model_meta(mrow, now=now)
            m_status = str(getattr(mrow, "status", "plan_ok") or "plan_ok").lower()
            name_role = "belkins_cmm_sub" if m_status in ("locked", "unavailable", "retired") else "label"

            def draw_model_row(
                pen: Any,
                y0: float,
                d_role: str = dot_role,
                nm: str = disp,
                nm_role: str = name_role,
                mt: str = meta_txt,
                mt_role: str = meta_role,
                pl: str = pill_lbl,
                pr: str = pill_role,
                pb: str = pill_bg,
            ) -> float:
                b = y0 + 16.0
                pen.circle(X0 + 3.0, y0 + 9.2, 5.4, d_role)
                pw = _pill_w(pen, pl)
                pen.pill(pl, X1 - pw, b - 0.5, F["tag"][0], role=pr, bg=pb, weight="semibold")
                right_lim = X1 - pw - 7.0
                nx = X0 + 14.0
                avail_total = max(48.0, right_lim - nx)
                nw = text(pen, nm, "caption_med", nm_role, nx, b, maxw=avail_total)
                if mt:
                    mx = nx + nw + 6.0
                    rem = right_lim - mx
                    if rem >= 34.0:
                        text(pen, mt, "tag", mt_role, mx, b - 0.3, maxw=rem)
                return y0 + 24.0

            mtip = _agy_model_tooltip(mrow, now=now)
            matrix_card.add(
                draw_model_row,
                key=f"belkins-agy-model-{subtab}-{idx}",
                ax=f"{disp}: {pill_lbl}" + (f", {meta_txt}" if meta_txt else ""),
                tooltip=mtip,
            )

    matrix_card.add(_hair(), key=f"belkins-agy-actions-rule-{subtab}")

    # Quick Actions Row: Open App · Refresh · Key Cmd · Hook Cmd (zero clip at W=360pt)
    qa_items: list[tuple[str, Callable[[], None], bool, str]] = [
        ("Open App", _do_open_app, False, "Launch /Applications/Antigravity.app"),
        ("Refresh", _do_refresh, True, "Force live Antigravity & Gemini health/model probe"),
        ("Key Cmd", _do_copy_key, True, "Copy `bswap agy key set` to configure Gemini API key"),
        ("Hook Cmd", _do_copy_hook, True, "Copy `bswap agy hook` to print CLI statusLine snippet"),
    ]
    qa_block_ref: list[Block] = []
    qa_gap = 4.0
    qa_w = (W_INNER - qa_gap * (len(qa_items) - 1)) / float(len(qa_items))

    def draw_quick_actions(pen: Any, y0: float) -> float:
        by = y0 + 4.0
        bh = 24.0
        bt = by + 15.8
        for idx, (lbl, _fn, _ko, _tip) in enumerate(qa_items):
            sx = X0 + idx * (qa_w + qa_gap)
            is_primary = idx == 0
            bg = "belkins_agy_pill" if is_primary else "belkins_badge_off"
            edge = "belkins_agy_rule" if is_primary else "belkins_badge_off_edge"
            txt_r = "belkins_agy_text" if is_primary else "label"
            pen.rrect(sx, by, qa_w, bh, 5.5, bg, stroke=edge, stroke_width=0.75)
            text(pen, lbl, "tag", txt_r, sx + qa_w / 2.0, bt, center=True, maxw=qa_w - 4.0)
        return by + bh + 6.0

    def on_qa_click(click_x: float) -> None:
        rel = max(0.0, min(W_INNER - 1.0, click_x - X0))
        idx = min(len(qa_items) - 1, max(0, int(rel // (qa_w + qa_gap))))
        _lbl, fn, keep_open_flag, _tip = qa_items[idx]
        for blk in qa_block_ref:
            blk.keep_open = keep_open_flag
        fn()

    matrix_card.add(
        draw_quick_actions,
        key=f"belkins-agy-actions-{subtab}",
        ax="Antigravity Quick Actions: Open App, Refresh, Copy Key Cmd, Copy Hook Cmd",
        tooltip="\n".join(f"{lbl}: {tip}" for lbl, _f, _ko, tip in qa_items),
        action=_do_open_app,
        on_click_x=on_qa_click,
        keep_open=True,
        no_hover_bg=True,
        block_ref=qa_block_ref,
    )
    matrix_card.add(_gap(4.0), key=f"belkins-agy-foot-{subtab}")
    blocks += matrix_card.blocks(4.0, TAIL_GAP)
    return blocks


_RPG_SEGMENTS: tuple[tuple[str, str], ...] = (("evo", "sparkles"), ("trophies", "trophy.fill"), ("vault", "shield.lefthalf.filled"))


def _rpg_seg_w() -> float:
    return (W_INNER - 5.0 - 2.0) / 3.0


def _draw_rpg_switch(pen: Any, y0: float, live: Any, active: str) -> float:
    """The 3-way ``Evo | Trophies | Vault`` segmented control (32 pt)."""
    bar_y = y0 + 4.0
    bar_h = 25.0
    seg_w = _rpg_seg_w()
    pen.rrect(X0, bar_y, W_INNER, bar_h, 6.5, "belkins_subtab_bg", stroke="belkins_inner_edge", stroke_width=0.6)
    try:
        labels = {
            "evo": f"Evo {live.highest_stage.stage}/8",
            "trophies": f"Trophies {live.unlocked_badges_count}/{len(live.badges)}",
            "vault": f"Vault ✦ {_fmt_compact_coins(live.coins_available)}",
        }
    except Exception:
        labels = {"evo": "Evo", "trophies": "Trophies", "vault": "Vault"}
    for idx, (sid, ic_name) in enumerate(_RPG_SEGMENTS):
        sx = X0 + 2.5 + idx * (seg_w + 1.0)
        is_on = active == sid
        if is_on:
            pen.rrect(sx, bar_y + 2.0, seg_w, bar_h - 4.0, 5.0, "belkins_tab_active_fill")
        txt_role = "belkins_tab_active_text" if is_on else "belkins_tab_inactive_text"
        slabel = labels[sid]
        if text_w(pen, slabel, "caption_med") > seg_w - 22.0:
            slabel = slabel.split(" ")[0]
        tw_lbl = text_w(pen, slabel, "caption_med")
        ic_sz = 9.0
        tot_w = ic_sz + 4.5 + tw_lbl
        start_x = sx + max(3.0, (seg_w - tot_w) / 2.0)
        symbol(pen, ic_name, start_x, bar_y + 12.5, ic_sz, txt_role, "semibold")
        text(pen, slabel, "caption_med", txt_role, start_x + ic_sz + 4.5, bar_y + 16.2,
             maxw=max(10.0, sx + seg_w - 2.0 - (start_x + ic_sz + 4.5)))
    return bar_y + bar_h + 3.0


def _rpg_switch_click(click_x: float) -> None:
    rel = max(0.0, min(W_INNER - 1.0, float(click_x) - X0))
    idx = min(2, int(rel // (_rpg_seg_w() + 1.0)))
    set_rpg_view(_RPG_SEGMENTS[idx][0])


def _rpg_cycle() -> None:
    ids = [s for s, _ in _RPG_SEGMENTS]
    cur = get_rpg_view()
    set_rpg_view(ids[(ids.index(cur) + 1) % len(ids)] if cur in ids else "evo")


def _dex_card(snapshot: Any, companion: CompanionState, subtab: str) -> _Card:
    """`✨ Evo` Tab: Interactive Boss Raid Arena + 8-Stage Cyber-Forms / 20-Trophy Bento Grid."""
    card = _Card("belkins_card", "belkins_card_edge", rule="belkins_flame_rule")

    # 1. Interactive Boss Raid Arena at the top of `✨ Evo` inside a recessed glass inner panel
    def _draw_boss_inner(pen: Any, y0: float) -> float:
        live = companion if isinstance(pen, _Measure) else companion_from_snapshot(snapshot)
        boss = live.boss
        px0 = X0 + 4.0
        px1 = X1 - 4.0
        base = y0 + 18.5
        symbol(pen, "flame.fill", px0, base - 4.0, 11.5, "belkins_crit_fill", "semibold")
        text(pen, "Boss Raid Arena", "title", "label", px0 + 16.5, base)
        right_hdr = f"{boss.bosses_slain} Slain  ·  {boss.player_atk} ATK ({boss.player_crit_pct}% Crit)"
        text(pen, right_hdr, "caption_med", "secondary", px1, base, right=True)

        box_top = base + 8.5
        sprite_sz = 40.0
        anim_on = bool(snapshot.settings.get("belkins_animations_enabled", True))
        draw_pixel_companion(pen, boss.spec, px0, box_top, sprite_sz, is_boss=True, animate=anim_on)

        rx = px0 + sprite_sz + 10.5
        rw = px1 - rx
        b1 = box_top + 12.5
        btn_txt = f"✦ STRIKE (-{boss.player_atk})"
        bw = _pill_w(pen, btn_txt)
        pen.pill(
            btn_txt,
            px1 - bw,
            b1 - 0.5,
            F["tag"][0],
            role="crit_text",
            bg="belkins_crit_pill",
            weight="semibold",
        )
        bname = boss.spec.name
        nw_boss = text(pen, bname, "primary_med", "label", rx, b1, maxw=rw - bw - 34.0)
        text(pen, f"Lv.{boss.level}", "caption_med", "crit_text", rx + nw_boss + 5.0, b1, maxw=max(0.0, rw - bw - nw_boss - 6.0))

        b2 = box_top + 27.5
        hp_txt = f"{boss.hp_current:,}/{boss.hp_max:,} HP"
        hw = text(pen, hp_txt, "num_small", "crit_text", px1, b2, right=True)
        luxury_bar(
            pen,
            rx,
            b2 - 3.8,
            max(60.0, rw - hw - 8.0),
            boss.hp_pct,
            "crit",
            h=5.6,
        )

        b3 = box_top + sprite_sz + 13.5
        note_s = _LAST_BOSS_NOTE or f"Bounty: +{boss.spec.coin_reward} ✦ CR & +{boss.spec.xp_reward // 1000}K XP · Click to strike"
        text(
            pen,
            note_s,
            "caption_med" if _LAST_BOSS_NOTE else "caption",
            "belkins_flame_text" if _LAST_BOSS_NOTE else "secondary",
            px0,
            b3,
            maxw=px1 - px0,
        )
        return b3 + 10.0

    def draw_boss_arena(pen: Any, y0: float) -> float:
        end_y = _draw_boss_inner(_Measure(), y0)
        if not isinstance(pen, _Measure):
            pen.rrect(
                X0 - 4.0,
                y0 + 3.5,
                W_INNER + 8.0,
                max(28.0, end_y - y0 - 7.5),
                8.5,
                "belkins_inner_panel",
                stroke="belkins_inner_edge",
                stroke_width=0.75,
            )
            _draw_boss_inner(pen, y0)
        return end_y

    def on_strike_boss() -> None:
        global _LAST_BOSS_NOTE
        live = companion_from_snapshot(snapshot)
        _ok, msg = strike_raid_boss(live)
        _LAST_BOSS_NOTE = msg

    card.add(
        draw_boss_arena,
        key=f"belkins-dex-boss-arena-{subtab}",
        ax=f"Boss Raid Arena: {companion.boss.spec.name} ({companion.boss.hp_current} of {companion.boss.hp_max} HP). Click to strike.",
        tooltip="Click to strike the Raid Boss with your Companion and equipped Vault Relics! Defeating bosses drops huge SparkCoins and Bonus XP.",
        action=on_strike_boss,
        keep_open=True,
        animated=True,
        **ROW_HL,
    )

    # 1b. Daily Streak & Supply Crate Row
    def draw_daily_crate(pen: Any, y0: float) -> float:
        live = companion if isinstance(pen, _Measure) else companion_from_snapshot(snapshot)
        b = y0 + 17.5
        avail = live.daily_crate_available
        ic_role = "belkins_gold_rule" if avail else "good_text"
        symbol(pen, "gift.fill" if avail else "checkmark.seal.fill", X0 + 4.0, b - 4.0, 10.5, ic_role, "semibold")
        pill_txt = "✦ CLAIM +150 CR" if avail else "✓ CLAIMED TODAY"
        pill_role = "belkins_gold_text" if avail else "good_text"
        pill_bg = "belkins_gold_pill" if avail else "belkins_good_pill"
        pw = _pill_w(pen, pill_txt)
        pen.pill(pill_txt, X1 - pw, b - 0.5, F["tag"][0], role=pill_role, bg=pill_bg, weight="semibold")
        lbl = f"Daily Supply Crate · Day {live.streak_days} Streak"
        text(
            pen,
            lbl,
            "caption_med",
            "label" if avail else "belkins_cmm_sub",
            X0 + 19.5,
            b,
            maxw=max(60.0, X1 - pw - (X0 + 19.5) - 8.0),
        )
        return b + 8.5

    def on_claim_crate() -> None:
        global _LAST_BOSS_NOTE
        _ok, msg = claim_daily_supply_drop()
        _LAST_BOSS_NOTE = msg

    card.add(
        draw_daily_crate,
        key=f"belkins-dex-daily-crate-{subtab}",
        ax="Daily Supply Crate. Click to claim daily SparkCoins and Bonus XP.",
        tooltip="Claim your daily Belkins Supply Crate (+150..300 CR & +15K..45K XP, scaling with your active daily streak)!",
        action=on_claim_crate,
        keep_open=True,
        **ROW_HL,
    )

    # 2. One `Evo | Trophies | Vault` switcher shared by the Evo and Vault views (both sit behind
    # the command header's pills now, so each must reach the other in one click).
    def draw_dex_subtabs(pen: Any, y0: float) -> float:
        live = companion if isinstance(pen, _Measure) else companion_from_snapshot(snapshot)
        return _draw_rpg_switch(pen, y0, live, "trophies" if subtab == "trophies" else "evo")

    card.add(
        draw_dex_subtabs,
        key=f"belkins-dex-subtabs-{subtab}",
        ax="Switch between Evo, Trophies and the Vault",
        tooltip="Evo: 8-stage Cyber-Forms · Trophies: Hall of Fame · Vault: Belkins Spark Vault",
        action=_rpg_cycle,
        on_click_x=_rpg_switch_click,
        keep_open=True,
        no_hover_bg=True,
    )

    if subtab == "pokedex":
        for st in EVOLUTION_LINE:
            def draw_stage(
                pen: Any,
                y0: float,
                stage: EvolutionStage = st,
            ) -> float:
                live = companion if isinstance(pen, _Measure) else companion_from_snapshot(snapshot)
                cur = stage.stage == live.stage.stage
                unl = live.level >= stage.min_level
                eq_live = set(live.equipped_items)

                box_y = y0 + 2.0
                box_h = 34.0
                if cur:
                    bg_r, edge_r = "belkins_badge_on", "belkins_badge_on_edge"
                elif unl:
                    bg_r, edge_r = "belkins_inner_panel", "belkins_inner_edge"
                else:
                    bg_r, edge_r = "belkins_badge_off", "belkins_badge_off_edge"
                pen.rrect(X0, box_y, W_INNER, box_h, 7.0, bg_r, stroke=edge_r)

                draw_pixel_companion(
                    pen,
                    stage,
                    X0 + 5.0,
                    box_y + 4.0,
                    26.0,
                    mood_key="overdrive" if cur else "locked_in",
                    equipped=eq_live if cur else (),
                )
                bx = X0 + 37.0
                b1 = box_y + 14.0
                b2 = box_y + 27.0
                if cur:
                    tag_txt = "ACTIVE ✓"
                    tag_role, tag_bg = "belkins_flame_text", "belkins_flame_pill"
                elif unl:
                    tag_txt = "MORPH"
                    tag_role, tag_bg = "good_text", "belkins_good_pill"
                else:
                    tag_txt = f"Lv.{stage.min_level}"
                    tag_role, tag_bg = "secondary", "belkins_badge_off"
                tw_pill = _pill_w(pen, tag_txt)
                pen.pill(tag_txt, X1 - 6.0 - tw_pill, b1 - 0.5, F["tag"][0], role=tag_role, bg=tag_bg, weight="semibold")
                name_w = text(pen, f"{stage.stage}. {stage.name}", "primary_med", "label" if unl else "belkins_cmm_sub", bx, b1)
                text(
                    pen,
                    f"·  {stage.title}",
                    "caption",
                    "belkins_cmm_sub" if unl else "secondary",
                    bx + name_w + 5.0,
                    b1,
                    maxw=max(20.0, X1 - 6.0 - tw_pill - bx - name_w - 10.0),
                )
                sub_role = "belkins_gold_text" if cur else ("belkins_cmm_aqua" if unl else "secondary")
                text(
                    pen,
                    f"{stage.passive}  ·  {stage.base_atk} ATK",
                    "tag",
                    sub_role,
                    bx,
                    b2,
                    maxw=W_INNER - 45.0,
                )
                return box_y + box_h + 4.0

            def on_morph(st_num: int = st.stage) -> None:
                global _LAST_BOSS_NOTE
                live = companion_from_snapshot(snapshot)
                _ok, msg = select_companion_stage(st_num, live.level)
                _LAST_BOSS_NOTE = msg

            card.add(
                draw_stage,
                key=f"belkins-dex-stage-{st.stage}",
                ax=f"Stage {st.stage} {st.name}: {st.title} ({st.passive}). {st.lore}",
                tooltip=f"#{st.stage} {st.name} (Lv.{st.min_level} · {st.title})\nPassive: {st.passive} · Base ATK: {st.base_atk}\n{st.lore}\nClick to morph your active Companion!",
                action=on_morph,
                keep_open=True,
                **ROW_HL,
            )
    else:
        badges = companion.badges
        col_gap = 8.0
        col_w = (W_INNER - col_gap) / 2.0
        for row_idx in range(0, len(badges), 2):
            pair = badges[row_idx : row_idx + 2]

            def draw_badge_pair(pen: Any, y0: float, r_idx: int = row_idx, default_pair: tuple = pair) -> float:
                live = companion if isinstance(pen, _Measure) else companion_from_snapshot(snapshot)
                items = live.badges[r_idx : r_idx + 2] if r_idx < len(live.badges) else default_pair
                box_y = y0 + 2.0
                box_h = 36.0
                b1 = box_y + 14.0
                b2 = box_y + 27.5
                for c_idx, b_item in enumerate(items):
                    cx = X0 + c_idx * (col_w + col_gap)
                    bg_role = "belkins_badge_on" if b_item.unlocked else "belkins_inner_panel"
                    edge_role = "belkins_badge_on_edge" if b_item.unlocked else "belkins_inner_edge"
                    pen.rrect(cx, box_y, col_w, box_h, 6.0, bg_role, stroke=edge_role)
                    mark_ic = "checkmark.seal.fill" if b_item.unlocked else "lock.fill"
                    mark_role = "good_text" if b_item.unlocked else "secondary"
                    symbol(pen, mark_ic, cx + col_w - 15.5, b1 - 4.0, 8.5, mark_role, "semibold")
                    text(
                        pen,
                        f"{b_item.icon} {b_item.name}",
                        "caption_med",
                        "label" if b_item.unlocked else "belkins_cmm_sub",
                        cx + 7.5,
                        b1,
                        maxw=col_w - 25.0,
                    )
                    short_prog = str(getattr(b_item, "short_progress", "") or b_item.progress_text)
                    sub_txt = f"✓ {short_prog}" if b_item.unlocked else short_prog
                    sub_role = "belkins_gold_text" if b_item.unlocked else "secondary"
                    text(
                        pen,
                        sub_txt,
                        "tag",
                        sub_role,
                        cx + 7.5,
                        b2,
                        maxw=col_w - 15.0,
                    )
                return box_y + box_h + 5.0

            tips = "\n\n".join(
                f"{b.icon} {b.name} ({'UNLOCKED ✓' if b.unlocked else b.progress_text})\n{b.description}"
                for b in pair
            )
            axs = " · ".join(f"{b.name}: {b.progress_text}" for b in pair)
            card.add(
                draw_badge_pair,
                key=f"belkins-dex-badge-row-{row_idx // 2}",
                ax=axs,
                tooltip=tips,
            )

    card.add(_gap(8.0), key=f"belkins-dex-foot-{subtab}")
    # The Evo | Trophies | Vault switcher heads the card, exactly where the Vault draws it.
    sw_idx = next((i for i, p in enumerate(card.parts) if p[2].get("key") == f"belkins-dex-subtabs-{subtab}"), None)
    if sw_idx:
        card.parts.insert(0, card.parts.pop(sw_idx))
    return card


def _shop_card(snapshot: Any, companion: CompanionState, subtab: str) -> _Card:
    """`🛡️ Vault` Tab Card: 12-Item Belkins Spark Vault with `Relics & Lab` and `Skins & Bots` sub-tabs."""
    card = _Card("belkins_card", "belkins_card_edge", rule="belkins_gold_rule")

    def draw_rpg_switch(pen: Any, y0: float) -> float:
        live = companion if isinstance(pen, _Measure) else companion_from_snapshot(snapshot)
        return _draw_rpg_switch(pen, y0, live, "vault")

    card.add(
        draw_rpg_switch,
        key=f"belkins-shop-rpg-switch-{subtab}",
        ax="Switch between Evo, Trophies and the Vault",
        tooltip="Evo: 8-stage Cyber-Forms · Trophies: Hall of Fame · Vault: Belkins Spark Vault",
        action=_rpg_cycle,
        on_click_x=_rpg_switch_click,
        keep_open=True,
        no_hover_bg=True,
    )

    def draw_shop_head(pen: Any, y0: float) -> float:
        live = companion if isinstance(pen, _Measure) else companion_from_snapshot(snapshot)
        coins_live = live.coins_available
        base = y0 + HEAD_BASE
        symbol(pen, "bolt.shield.fill", X0, base - 4.0, 11.5, "belkins_gold_rule", "semibold")
        tx = X0 + 18.0
        text(pen, "Belkins Spark Vault", "title", "label", tx, base)
        wallet = f"✦ {_fmt_compact_coins(coins_live)} CR"
        pw = _pill_w(pen, wallet)
        pen.pill(wallet, X1 - pw, base - 0.5, F["tag"][0], role="belkins_gold_text", bg="belkins_gold_pill", weight="semibold")
        b2 = base + 16.0
        sub = _LAST_SHOP_NOTE or "Relics & mods upgrade your Companion, Boss ATK, or UI:"
        text(pen, sub, "caption_med" if _LAST_SHOP_NOTE else "caption", "belkins_flame_text" if _LAST_SHOP_NOTE else "secondary", X0, b2, maxw=W_INNER)
        return b2 + 6.0

    card.add(
        draw_shop_head,
        key=f"belkins-shop-head-{subtab}",
        ax=f"Belkins Spark Vault. {companion.coins_available} Coins available.",
        tooltip="Earn SparkCoins from token burn, Trophies (+250/badge), and Boss Raids in the Evo tab!",
    )

    # Sub-Tab Switcher inside `🛡️ Vault`: `[ Relics & Lab (6) | Skins & Bots (6) ]` with vector SF Symbols
    def draw_shop_subtabs(pen: Any, y0: float) -> float:
        bar_y = y0 + 2.0
        bar_h = 25.0
        half_w = (W_INNER - 6.0) / 2.0
        pen.rrect(X0, bar_y, W_INNER, bar_h, 6.5, "belkins_subtab_bg", stroke="belkins_inner_edge", stroke_width=0.75)
        tabs_sub = (
            ("gear", "bolt.shield.fill", "Relics & Lab (6)"),
            ("style", "paintbrush.pointed.fill", "Skins & Bots (6)"),
        )
        for idx, (sid, ic_name, slabel) in enumerate(tabs_sub):
            sx = X0 + 2.5 + idx * (half_w + 1.0)
            is_on = _SHOP_SUBTAB == sid
            if is_on:
                pen.rrect(sx, bar_y + 2.0, half_w, bar_h - 4.0, 5.0, "belkins_tab_active_fill")
            txt_role = "belkins_tab_active_text" if is_on else "belkins_tab_inactive_text"
            tw_lbl = text_w(pen, slabel, "caption_med")
            ic_sz = 9.0
            tot_w = ic_sz + 4.5 + tw_lbl
            start_x = sx + (half_w - tot_w) / 2.0
            symbol(pen, ic_name, start_x, bar_y + 12.5, ic_sz, txt_role, "semibold")
            text(
                pen,
                slabel,
                "caption_med",
                txt_role,
                start_x + ic_sz + 4.5,
                bar_y + 16.2,
                maxw=half_w - ic_sz - 10.0,
            )
        return bar_y + bar_h + 5.0

    def on_shop_subtab_click(click_x: float) -> None:
        if click_x < W / 2.0:
            set_shop_subtab("gear")
        else:
            set_shop_subtab("style")

    card.add(
        draw_shop_subtabs,
        key=f"belkins-shop-subtabs-{subtab}",
        ax="Switch between Gear & Lab and Skins & Pets",
        tooltip="",
        action=lambda: set_shop_subtab("style" if _SHOP_SUBTAB == "gear" else "gear"),
        on_click_x=on_shop_subtab_click,
        keep_open=True,
        no_hover_bg=True,
    )
    card.add(_hair(), key=f"belkins-shop-rule-{subtab}")

    items_for_sub = [it for it in SHOP_CATALOG if it.tab == subtab]
    for spec in items_for_sub:
        def draw_item(pen: Any, y0: float, item_spec: Any = spec) -> float:
            live = companion if isinstance(pen, _Measure) else companion_from_snapshot(snapshot)
            coins_live = live.coins_available
            owned_live = {it.slug for it in live.shop_items if it.owned}
            eq_live = set(live.equipped_items)
            is_owned = item_spec.slug in owned_live
            is_eq = item_spec.slug in eq_live

            b1 = y0 + 16.0
            b2 = y0 + 30.0
            if item_spec.slug == "rare_candy":
                fed = live.candies_fed
                if coins_live >= item_spec.price:
                    btn_txt = f"INJECT · ✦ {item_spec.price} CR" + (f" (×{fed})" if fed else "")
                    btn_role, btn_bg = "belkins_gold_text", "belkins_gold_pill"
                else:
                    btn_txt = f"LOCKED · ✦ {item_spec.price} CR" + (f" (×{fed})" if fed else "")
                    btn_role, btn_bg = "secondary", "belkins_badge_off"
            elif is_eq:
                btn_txt, btn_role, btn_bg = "EQUIPPED ✓", "good_text", "belkins_good_pill"
            elif is_owned:
                btn_txt, btn_role, btn_bg = "EQUIP", "belkins_flame_text", "belkins_flame_pill"
            elif coins_live >= item_spec.price:
                btn_txt, btn_role, btn_bg = f"BUY · ✦ {item_spec.price} CR", "belkins_gold_text", "belkins_gold_pill"
            else:
                btn_txt, btn_role, btn_bg = f"LOCKED · ✦ {item_spec.price} CR", "secondary", "belkins_badge_off"

            bw = _pill_w(pen, btn_txt)
            pen.pill(btn_txt, X1 - bw, b1 - 0.5, F["tag"][0], role=btn_role, bg=btn_bg, weight="semibold")
            text(
                pen,
                f"{item_spec.icon}  {item_spec.name}",
                "primary_med",
                "label",
                X0,
                b1,
                maxw=X1 - X0 - bw - 8.0,
            )
            text(pen, item_spec.description, "caption", "secondary", X0 + 20.0, b2, maxw=W_INNER - 20.0)
            return b2 + 8.0

        def on_click_item(slug: str = spec.slug) -> None:
            global _LAST_SHOP_NOTE
            live = companion_from_snapshot(snapshot)
            _ok, msg = toggle_or_buy_shop_item(slug, live.coins_earned)
            _LAST_SHOP_NOTE = msg

        card.add(
            draw_item,
            key=f"belkins-shop-item-{spec.slug}",
            ax=f"{spec.name} ({spec.price} Coins): {spec.description}",
            tooltip=f"{spec.icon} {spec.name} ({spec.price} SparkCoins)\n{spec.description}\nClick to buy or toggle equip",
            action=on_click_item,
            keep_open=True,
            **ROW_HL,
        )

    card.add(_gap(8.0), key=f"belkins-shop-foot-{subtab}")
    return card


def _cfg_make_helpers(snapshot: Any, actions: ThemeActions) -> dict[str, Any]:
    """Shared live-settings helpers for the Settings sub-tabs and shared footer card."""
    def _get_s(k: str, default: Any = None) -> Any:
        if k in _LIVE_SETTINGS:
            return _LIVE_SETTINGS[k]
        return snapshot.settings.get(k, default)

    def _put_s(k: str, val: Any) -> None:
        _LIVE_SETTINGS[k] = val

    def _cur_view() -> str:
        v = str(_get_s("title_view", "standard") or "standard")
        if bool(_get_s("title_compact", False)) and v == "standard":
            return "compact"
        return v

    def _cur_icon() -> str:
        if not bool(_get_s("title_show_icon", True)):
            return "none"
        return str(_get_s("title_icon_style", "bolt") or "bolt")

    def _cur_theme() -> str:
        if bool(_get_s("menu_layout_classic", False)):
            return "classic"
        return str(_get_s("menu_theme", "belkins") or "belkins")

    def _set_hub_view(mode: str, label: str) -> None:
        global _LAST_CFG_NOTE
        _put_s("belkins_hub_view", mode)
        actions.set_setting("belkins_hub_view", mode)
        _LAST_CFG_NOTE = f"Hub → {label} ✓"

    def _set_theme(th: str, label: str) -> None:
        global _LAST_CFG_NOTE
        _put_s("menu_theme", th)
        _put_s("menu_layout_classic", th == "classic")
        _LAST_CFG_NOTE = f"Theme → {label} ✓"
        actions.set_setting("menu_theme", th)

    def _set_view(v: str, label: str) -> None:
        global _LAST_CFG_NOTE
        _put_s("title_view", v)
        _put_s("title_compact", v == "compact")
        if v == "full":
            for ck, cv in (
                ("title_show_alias", True),
                ("title_show_five_hour_pct", True),
                ("title_show_seven_day_pct", True),
                ("title_show_scoped_pct", True),
                ("title_show_codex_pct", True),
                ("title_show_cost", True),
                ("title_show_tokens", False),
                ("title_show_companion", False),
                ("title_show_coins", False),
                ("title_show_boss", False),
            ):
                _put_s(ck, cv)
        elif v == "companion":
            for ck, cv in (
                ("title_show_alias", False),
                ("title_show_five_hour_pct", True),
                ("title_show_seven_day_pct", False),
                ("title_show_scoped_pct", False),
                ("title_show_codex_pct", False),
                ("title_show_cost", False),
                ("title_show_tokens", False),
                ("title_show_companion", True),
                ("title_show_coins", True),
                ("title_show_boss", False),
            ):
                _put_s(ck, cv)
        actions.set_setting("title_view", v)
        _LAST_CFG_NOTE = f"Layout → {label} ✓"

    def _set_icon(st: str, label: str) -> None:
        global _LAST_CFG_NOTE
        _put_s("title_icon_style", st)
        _put_s("title_show_icon", st != "none")
        actions.set_setting("title_icon_style", st)
        _LAST_CFG_NOTE = f"Icon → {label} ✓"

    def _toggle_key(k: str, label: str, default: bool = True) -> None:
        global _LAST_CFG_NOTE, _LIVE_CODEX_AUTOSWITCH
        cur = bool(_get_s(k, default))
        new_val = not cur
        _put_s(k, new_val)
        if k == "codex_autoswitch_enabled":
            _LIVE_CODEX_AUTOSWITCH = new_val
        if k.startswith("title_show_"):
            _put_s("title_view", "standard")
            _put_s("title_compact", False)
        actions.set_setting(k, new_val)
        _LAST_CFG_NOTE = f"{label}: {'ON ✓' if new_val else 'OFF'}"

    def _set_val(k: str, val: Any, label: str) -> None:
        global _LAST_CFG_NOTE
        _put_s(k, val)
        actions.set_setting(k, val)
        _LAST_CFG_NOTE = label

    return {
        "get_s": _get_s,
        "put_s": _put_s,
        "cur_view": _cur_view,
        "cur_icon": _cur_icon,
        "cur_theme": _cur_theme,
        "set_hub_view": _set_hub_view,
        "set_theme": _set_theme,
        "set_view": _set_view,
        "set_icon": _set_icon,
        "toggle_key": _toggle_key,
        "set_val": _set_val,
    }


def _add_cfg_segmented_bar(
    card: _Card,
    row_key: str,
    sec_label: str,
    items: list[tuple[Any, str | None, Callable[[], bool], Callable[[], None], str]],
    *,
    keep_open: bool = True,
    close_on_indices: tuple[int, ...] = (),
    compact: bool = False,
) -> None:
    """Compact horizontal segmented bar with keyboard/VoiceOver cycling and safe structural close."""
    n = len(items)
    gap_s = 4.0
    seg_w = (W_INNER - gap_s * (n - 1)) / float(n)
    blk_ref: list[Block] = []

    def draw_seg(pen: Any, y0: float, seg_items: list = items) -> float:
        if sec_label:
            lbl_b = y0 + (10.0 if compact else 11.0)
            text(pen, sec_label, "tag", "belkins_cmm_sub", X0, lbl_b)
            bar_y = lbl_b + (2.5 if compact else 3.0)
        else:
            bar_y = y0 + (1.0 if compact else 1.5)
        bar_h = 20.5 if compact else 22.5
        b_txt = bar_y + (13.8 if compact else 15.0)
        for idx, (raw_lbl, sf_ic, is_on_fn, _act_fn, _tip) in enumerate(seg_items):
            lbl = str(raw_lbl() if callable(raw_lbl) else raw_lbl)
            sx = X0 + idx * (seg_w + gap_s)
            on = bool(is_on_fn())
            bg = "belkins_tab_active_fill" if on else "belkins_badge_off"
            edge = "belkins_flame_rule" if on else "belkins_badge_off_edge"
            pen.rrect(sx, bar_y, seg_w, bar_h, 5.5, bg, stroke=edge)
            txt_r = "belkins_tab_active_text" if on else "belkins_tab_inactive_text"
            if sf_ic:
                fk_seg = "tag" if len(seg_items) >= 4 else "caption_med"
                tw = text_w(pen, lbl, fk_seg)
                ic_s = 6.6 if len(seg_items) >= 6 else (7.2 if len(seg_items) == 5 else 7.8)
                ic_adv = 9.0 if len(seg_items) >= 6 else (10.0 if len(seg_items) == 5 else 11.0)
                tot = ic_adv + tw
                st_x = sx + max(1.5, (seg_w - tot) / 2.0)
                sw = symbol(pen, sf_ic, st_x, bar_y + bar_h / 2.0, ic_s, txt_r, "semibold")
                gap_ic = 1.2 if len(seg_items) >= 5 else 2.0
                txt_x = st_x + max(ic_adv - 1.0, (sw + gap_ic) if sw > 0 else ic_adv)
                text(pen, lbl, fk_seg, txt_r, txt_x, b_txt, maxw=max(12.0, (sx + seg_w - 1.2) - txt_x))
            else:
                fk_plain = "tag" if len(seg_items) >= 4 else "caption_med"
                text(pen, lbl, fk_plain, txt_r, sx + seg_w / 2.0, b_txt, center=True, maxw=seg_w - 4.0)
        return bar_y + bar_h + (1.5 if compact else 2.0)

    def _invoke_idx(idx: int, seg_items: list = items) -> None:
        if blk_ref and close_on_indices:
            for blk in blk_ref:
                blk.keep_open = False if idx in close_on_indices else keep_open
        seg_items[idx][3]()

    def on_seg_click(click_x: float, seg_items: list = items) -> None:
        rel = max(0.0, min(W_INNER - 1.0, click_x - X0))
        idx = min(len(seg_items) - 1, max(0, int(rel // (seg_w + gap_s))))
        _invoke_idx(idx, seg_items)

    def on_seg_cycle(seg_items: list = items) -> None:
        active_idx = next((i for i, it in enumerate(seg_items) if bool(it[2]())), -1)
        nxt_idx = (active_idx + 1) % len(seg_items) if seg_items else 0
        _invoke_idx(nxt_idx, seg_items)

    ax_labels = [str(i[0]() if callable(i[0]) else i[0]) for i in items]
    card.add(
        draw_seg,
        key=row_key,
        ax=f"{sec_label}: " + ", ".join(ax_labels),
        tooltip="\n".join(i[4] for i in items if i[4]),
        action=on_seg_cycle,
        on_click_x=on_seg_click,
        keep_open=keep_open,
        no_hover_bg=True,
        block_ref=blk_ref,
    )


def _worktree_root_name(value: Any) -> str:
    """The worktree search folder as the Settings row shows it (SPEC-CAPACITY 18.2): its last
    part, never the path that leads to it; ``not set`` when the setting is empty."""
    from . import _last_part

    raw = " ".join(str(value or "").split())
    if not raw:
        return "not set"
    return _last_part(raw, 40) or raw[:1]


def _config_card(snapshot: Any, actions: ThemeActions, subtab: str = "display") -> _Card:
    """`⚙️ Settings` Tab: Compact 2-Sub-Tab Control Center (`Display` | `Engine & Updates`)."""
    sub = "engine" if subtab == "engine" else "display"
    card = _Card("belkins_card", "belkins_card_edge", rule="belkins_flame_rule")
    h = _cfg_make_helpers(snapshot, actions)
    _get_s = h["get_s"]
    _put_s = h["put_s"]
    _cur_view = h["cur_view"]
    _cur_icon = h["cur_icon"]
    _cur_theme = h["cur_theme"]
    _set_hub_view = h["set_hub_view"]
    _set_theme = h["set_theme"]
    _set_view = h["set_view"]
    _set_icon = h["set_icon"]
    _toggle_key = h["toggle_key"]
    _set_val = h["set_val"]

    _ICON_SF_MAP: dict[str, str] = {
        "bolt": "bolt.fill",
        "companion": "sparkles",
        "crown": "crown.fill",
        "flame": "flame.fill",
        "cpu": "gamecontroller.fill",
        "bars": "chart.bar.fill",
        "shield": "bolt.shield.fill",
    }

    # 1. Header (+ Live Menu-Bar Preview Strip on `Display` sub-tab) with clamped feedback pill
    def draw_cfg_head(pen: Any, y0: float, is_display: bool = (sub == "display")) -> float:
        base = y0 + HEAD_BASE - 2.0
        symbol(pen, "gearshape.fill", X0, base - 4.0, 11.5, "belkins_flame_rule", "semibold")
        raw_note = _LAST_CFG_NOTE if _LAST_CFG_NOTE else f"VIEW: {_cur_hub_view(snapshot).upper()}"
        max_pill_w = 136.0
        fitted_note = pen.fit(raw_note, F["tag"][0], "semibold", max_pill_w - 10.0)
        pw = min(max_pill_w, _pill_w(pen, fitted_note))
        pill_x = max(X0, X1 - pw)
        title_x = X0 + 18.0
        title_maxw = min(168.0, max(48.0, (pill_x - 6.0) - title_x))
        title_lbl = "Settings & Studio" if is_display else "Settings · Engine"
        text(pen, title_lbl, "title", "label", title_x, base, maxw=title_maxw)
        pen.pill(
            fitted_note,
            pill_x,
            base - 0.5,
            F["tag"][0],
            role="good_text" if _LAST_CFG_NOTE else "belkins_flame_text",
            bg="belkins_good_pill" if _LAST_CFG_NOTE else "belkins_flame_pill",
            weight="semibold",
        )
        if not is_display:
            return base + 8.0

        # Recessed Live Menu-Bar Preview Strip
        strip_y = base + 7.0
        strip_h = 24.0
        pen.rrect(
            X0,
            strip_y,
            W_INNER,
            strip_h,
            6.5,
            "belkins_inner_panel",
            stroke="belkins_inner_edge",
            stroke_width=0.75,
        )
        sb = strip_y + 15.8
        text(pen, "LIVE MENU BAR", "tag", "secondary", X0 + 9.0, sb)

        live_fn = getattr(actions, "render_live_title", None)
        live_str = str(live_fn() or "").strip() if callable(live_fn) else ""
        if not live_str:
            act_row = getattr(snapshot, "active", None)
            alias_s = str(getattr(act_row, "alias", "main") or "main")[:8]
            raw_pct = getattr(act_row, "five_hour_pct", None)
            if raw_pct is None:
                raw_pct = getattr(act_row, "seven_day_pct", None)
            pct_s = f"{int(round(raw_pct or 0))}%" if act_row else "0%"
            live_str = f"{alias_s} {pct_s}"
        if live_str.startswith("⚡"):
            live_str = live_str.lstrip("⚡").strip()

        ic_style = _cur_icon()
        ic_sf = _ICON_SF_MAP.get(ic_style)
        tw_live = text_w(pen, live_str, "caption_med")
        ic_w = 16.5 if ic_sf else 0.0
        pill_pad = 16.0
        mock_w = min(W_INNER - 115.0, max(54.0, tw_live + ic_w + pill_pad))
        mock_x = X1 - mock_w - 6.0
        pen.rrect(mock_x, strip_y + 2.5, mock_w, strip_h - 5.0, 5.0, "belkins_badge_off", stroke="belkins_badge_on_edge")
        tx = mock_x + 8.0
        if ic_sf:
            sw_live = symbol(pen, ic_sf, tx, strip_y + strip_h / 2.0, 9.5, "belkins_flame_text", "semibold")
            tx += max(15.5, sw_live + 3.5)
        text(pen, live_str or "Icon Only", "caption_med", "label", tx, sb, maxw=mock_x + mock_w - tx - 5.0)
        return strip_y + strip_h + 3.0

    card.add(
        draw_cfg_head,
        key=f"belkins-cfg-head-{sub}",
        ax="Settings and View Studio with Live Menu-Bar Preview",
        tooltip="Every change below updates your macOS menu-bar status item and Hub view immediately.",
    )

    # 2. Settings Sub-Tab Switcher (`Display` | `Engine & Updates`)
    def draw_cfg_subtabs(pen: Any, y0: float) -> float:
        bar_y = y0 + 2.0
        bar_h = 23.0
        half_w = (W_INNER - 6.0) / 2.0
        pen.rrect(X0, bar_y, W_INNER, bar_h, 6.0, "belkins_subtab_bg", stroke="belkins_inner_edge", stroke_width=0.75)
        tabs_sub = (
            ("display", "paintbrush.pointed.fill", "Display"),
            ("engine", "cpu.fill", "Engine & Updates"),
        )
        for idx, (sid, ic_name, slabel) in enumerate(tabs_sub):
            sx = X0 + 2.5 + idx * (half_w + 1.0)
            is_on = _CFG_SUBTAB == sid
            if is_on:
                pen.rrect(sx, bar_y + 2.0, half_w, bar_h - 4.0, 4.5, "belkins_tab_active_fill")
            txt_role = "belkins_tab_active_text" if is_on else "belkins_tab_inactive_text"
            tw_lbl = text_w(pen, slabel, "caption_med")
            ic_sz = 8.5
            tot_w = ic_sz + 4.5 + tw_lbl
            start_x = sx + max(4.0, (half_w - tot_w) / 2.0)
            symbol(pen, ic_name, start_x, bar_y + bar_h / 2.0, ic_sz, txt_role, "semibold")
            text(
                pen,
                slabel,
                "caption_med",
                txt_role,
                start_x + ic_sz + 4.5,
                bar_y + 15.0,
                maxw=max(24.0, half_w - ic_sz - 10.0),
            )
        return bar_y + bar_h + 3.0

    def on_cfg_subtab_click(click_x: float) -> None:
        set_cfg_subtab("display" if click_x < W / 2.0 else "engine")

    card.add(
        draw_cfg_subtabs,
        key=f"belkins-cfg-subtabs-{sub}",
        ax="Settings sub-tabs: Display or Engine and Updates",
        tooltip="Switch between Display controls and Engine, Auto-Switch, Alerts & Updates controls",
        action=lambda: set_cfg_subtab("engine" if _CFG_SUBTAB == "display" else "display"),
        on_click_x=on_cfg_subtab_click,
        keep_open=True,
        no_hover_bg=True,
    )

    if sub == "display":
        # 1. Hub View Style
        _add_cfg_segmented_bar(
            card,
            "belkins-cfg-hub-view-bar",
            "HUB VIEW",
            [
                ("Luxury", "sparkles", lambda: _cur_hub_view(snapshot) == "luxury", lambda: _set_hub_view("luxury", "Luxury"), "Sculptural Master Stamina Hero + 1-line ready standby rows (Default)"),
                ("Full Party", "bolt.fill", lambda: _cur_hub_view(snapshot) == "detailed", lambda: _set_hub_view("detailed", "Full Party"), "Expanded standby slots with Switch/Pause pills & multi-bar hero"),
                ("2×2 Bento", "square.grid.2x2.fill", lambda: _cur_hub_view(snapshot) == "bento", lambda: _set_hub_view("bento", "2×2 Bento"), "Compact side-by-side 2×2 Game Bento tiles + 1-line Quest Banner"),
                ("CleanMac", "shield.fill", lambda: _cur_hub_view(snapshot) == "cleanmymac", lambda: _set_hub_view("cleanmymac", "CleanMac"), "CleanMyMac Fleet Protection Banner + cyan quota tiles"),
            ],
        )

        # 2. App Theme (structural rebuild -> keep_open=False so menu closes cleanly before rebuild)
        _add_cfg_segmented_bar(
            card,
            "belkins-cfg-theme-bar",
            "THEME",
            [
                ("Belkins", "bolt.fill", lambda: _cur_theme() == "belkins", lambda: _set_theme("belkins", "Belkins"), "Belkins Companion, Boss Raid & Party Command Center"),
                ("Cards", "rectangle.stack.fill", lambda: _cur_theme() == "cards", lambda: _set_theme("cards", "Cards"), "Classic native Cards theme"),
                ("Apple", "apple.logo", lambda: _cur_theme() == "apple", lambda: _set_theme("apple", "Apple"), "Classic Apple native bars theme"),
                ("Dense", "list.bullet", lambda: _cur_theme() == "dense", lambda: _set_theme("dense", "Dense"), "Compact Dense card theme"),
                ("Glance", "doc.text", lambda: _cur_theme() == "glance", lambda: _set_theme("glance", "Glance"), "Glance text menu layout"),
                ("Classic", "list.dash", lambda: _cur_theme() == "classic", lambda: _set_theme("classic", "Classic"), "Original Classic text menu layout"),
            ],
            keep_open=False,
        )

        # 3. Menu-Bar Icon (6-Segment Horizontal Picker)
        _add_cfg_segmented_bar(
            card,
            "belkins-cfg-icon-bar",
            "HEADER ICON",
            [
                ("Game", "gamecontroller.fill", lambda: _cur_icon() == "cpu", lambda: _set_icon("cpu", "Game"), "Crowned Cyber-Gamepad menu-bar icon"),
                ("Sprite", "sparkles", lambda: _cur_icon() == "companion", lambda: _set_icon("companion", "Sprite"), "Live 12x12 color pixel sprite of your active Companion"),
                ("Bolt", "bolt.fill", lambda: _cur_icon() == "bolt", lambda: _set_icon("bolt", "Bolt"), "Belkins Lightning Bolt icon"),
                ("Crown", "crown.fill", lambda: _cur_icon() == "crown", lambda: _set_icon("crown", "Crown"), "Sovereign Crown icon"),
                ("Bars", "chart.bar.fill", lambda: _cur_icon() == "bars", lambda: _set_icon("bars", "Bars"), "Classic Usage Bars icon"),
                ("None", "nosign", lambda: _cur_icon() == "none", lambda: _set_icon("none", "None"), "Text only (hide menu-bar icon)"),
            ],
        )

        # 4. Menu-Bar View Preset (4-Segment Horizontal Picker)
        _add_cfg_segmented_bar(
            card,
            "belkins-cfg-view-bar",
            "HEADER PRESET",
            [
                ("Custom", "slider.horizontal.3", lambda: _cur_view() == "standard", lambda: _set_view("standard", "Custom"), "Show the exact stats toggled below"),
                ("Full Info", "chart.bar.fill", lambda: _cur_view() == "full", lambda: _set_view("full", "Full Info"), "Show Account + 5h% + 7d% + Codex% + Today Cost"),
                ("Companion", "sparkles", lambda: _cur_view() == "companion", lambda: _set_view("companion", "Companion"), "Show Companion Level/Form + 5h% + SparkCoins"),
                ("Compact", "rectangle.compress.vertical", lambda: _cur_view() == "compact", lambda: _set_view("compact", "Compact"), "Ultra-narrow V·C 100/100 view for crowded menu bars"),
            ],
        )

        # 5. Visible Menu-Bar Stats (Compact 4-Column × 3-Row Chip Grid including ✦G4 & 🔓!)
        card.add(
            lambda pen, y0: text(pen, "HEADER STATS", "tag", "belkins_cmm_sub", X0, y0 + 11.0) and (y0 + 13.5),
            key="belkins-cfg-chips-hdr",
        )
        chip_rows = [
            [
                ("Alias", "person.fill", lambda: bool(_get_s("title_show_alias", True)), lambda: _toggle_key("title_show_alias", "Alias", True), "Show active Claude account alias"),
                ("5h %", "bolt.fill", lambda: bool(_get_s("title_show_five_hour_pct", True)), lambda: _toggle_key("title_show_five_hour_pct", "5h %", True), "Show active 5-hour quota %"),
                ("7d %", "calendar", lambda: bool(_get_s("title_show_seven_day_pct", False)), lambda: _toggle_key("title_show_seven_day_pct", "7d %", False), "Show 7-day weekly quota %"),
                ("Codex", "terminal.fill", lambda: bool(_get_s("title_show_codex_pct", False)), lambda: _toggle_key("title_show_codex_pct", "Codex %", False), "Show active Codex weekly %"),
            ],
            [
                ("$ Cost", "dollarsign.circle.fill", lambda: bool(_get_s("title_show_cost", True)), lambda: _toggle_key("title_show_cost", "Cost", True), "Show today's notional USD spend ($/d)"),
                ("Tokens", "number.square.fill", lambda: bool(_get_s("title_show_tokens", False)), lambda: _toggle_key("title_show_tokens", "Tokens", False), "Show today's token burn (e.g. 42M)"),
                ("✦G4", "atom", lambda: bool(_get_s("title_show_antigravity", False)), lambda: _toggle_key("title_show_antigravity", "✦G4 Chip", False), "Show Antigravity Gemini 4 chip (✦G4) in the menu bar"),
                # SPEC-CAPACITY 13.6: the Mac's headroom (+N) sits after the Antigravity chip in
                # the title, so its switch sits beside that chip's switch here.
                ("Mac", "memorychip", lambda: bool(_get_s("title_show_capacity", False)), lambda: _toggle_key("title_show_capacity", "Mac", False), "Show the Mac's headroom (+N, mem! when memory is critical) after the ✦G4 chip in the menu bar"),
            ],
            [
                ("Level", "sparkles", lambda: bool(_get_s("title_show_companion", False)), lambda: _toggle_key("title_show_companion", "Level", False), "Show Companion Level & Stage in header"),
                ("Boss", "flame.fill", lambda: bool(_get_s("title_show_boss", False)), lambda: _toggle_key("title_show_boss", "Boss HP", False), "Show active Raid Boss HP% in header"),
                ("Coins", "star.fill", lambda: bool(_get_s("title_show_coins", False)), lambda: _toggle_key("title_show_coins", "Coins", False), "Show SparkCoins balance in menu bar"),
                ("Fable", "bolt.shield.fill", lambda: bool(_get_s("title_show_scoped_pct", False)), lambda: _toggle_key("title_show_scoped_pct", "Fable %", False), "Show scoped Fable weekly % in menu bar"),
            ],
            [
                ("🔓", "lock.open.fill", lambda: bool(_get_s("title_show_next_unlock", False)), lambda: _toggle_key("title_show_next_unlock", "Unlock Chip", False), "Show next capped seat unlock countdown (🔓3h) in the menu bar"),
            ],
        ]
        chip_gap = 5.0
        chip_w = (W_INNER - chip_gap * 3.0) / 4.0
        for r_idx, c_row in enumerate(chip_rows):
            def draw_chip_row(pen: Any, y0: float, row_items: list = c_row) -> float:
                by = y0 + 1.5
                bh = 22.0
                bt = by + 14.8
                for c_i, (clbl, _c_sf, on_fn, _act, _tip) in enumerate(row_items):
                    cx = X0 + c_i * (chip_w + chip_gap)
                    on = bool(on_fn())
                    bg = "belkins_good_pill" if on else "belkins_badge_off"
                    edge = "belkins_emerald_edge" if on else "belkins_badge_off_edge"
                    pen.rrect(cx, by, chip_w, bh, 5.0, bg, stroke=edge)
                    dot_role = "belkins_good_fill" if on else "dead_fill"
                    pen.circle(cx + 5.5, by + 8.5, 5.0, dot_role)
                    state_s = "ON" if on else "OFF"
                    state_r = "good_text" if on else "secondary"
                    text(pen, state_s, "tag", state_r, cx + chip_w - 5.0, bt, right=True)
                    txt_r = "label" if on else "belkins_tab_inactive_text"
                    tx_c = cx + 13.0
                    text(pen, clbl, "tag", txt_r, tx_c, bt, maxw=max(18.0, (cx + chip_w - 23.0) - tx_c))
                return by + bh + 2.0

            def on_chip_row_click(click_x: float, row_items: list = c_row) -> None:
                rel = max(0.0, min(W_INNER - 1.0, click_x - X0))
                idx = min(3, max(0, int(rel // (chip_w + chip_gap))))
                if idx < len(row_items):  # the last row is not full: a click past its chips does nothing
                    row_items[idx][3]()

            def on_chip_row_cycle(row_items: list = c_row) -> None:
                active_idx = next((i for i, it in enumerate(row_items) if bool(it[2]())), -1)
                row_items[(active_idx + 1) % len(row_items)][3]()

            card.add(
                draw_chip_row,
                key=f"belkins-cfg-chip-row-{r_idx}",
                ax="Menu-bar data chips: " + ", ".join(c[0] for c in c_row),
                tooltip="\n".join(c[4] for c in c_row),
                action=on_chip_row_cycle,
                on_click_x=on_chip_row_click,
                keep_open=True,
                no_hover_bg=True,
            )
    else:
        # Engine & Updates sub-tab: Auto-Switch, Strategy, AGY Plan, Polling, Reset Radar, Modules
        def _cur_thresh() -> int:
            return int(round(float(_LIVE_AUTOSWITCH_THRESHOLD or 85.0)))

        def _set_auto_thresh(pct: int) -> None:
            global _LIVE_AUTOSWITCH_THRESHOLD, _LAST_CFG_NOTE
            _LIVE_AUTOSWITCH_THRESHOLD = float(pct)
            _put_s("notification_threshold_pct", pct)
            set_thr_fn = getattr(actions, "set_autoswitch_threshold", None)
            if callable(set_thr_fn):
                set_thr_fn(float(pct))
            actions.set_setting("notification_threshold_pct", pct)
            _LAST_CFG_NOTE = f"Threshold → {pct}% ✓"

        # SPEC-CAPACITY 18.2: the Mac row below MODULES took 26 pt; the Engine sub-tab stays inside
        # its 580 pt by folding two section labels into the one above them: STRATEGY now sits
        # under AUTO-SWITCH (it is the auto-switch's strategy) and RESET RADAR under ALERTS.
        _add_cfg_segmented_bar(
            card,
            "belkins-cfg-thresh-bar",
            "AUTO-SWITCH & STRATEGY",
            [
                (
                    lambda: "ON" if _LIVE_AUTOSWITCH else "OFF",
                    "bolt.fill",
                    lambda: bool(_LIVE_AUTOSWITCH),
                    lambda: _toggle_autoswitch_ui(actions),
                    "Toggle automatic Claude account rotation before hitting the wall",
                ),
                ("80%", None, lambda: _cur_thresh() == 80, lambda: _set_auto_thresh(80), "Auto-switch & warn at 80% quota utilization"),
                ("85%", None, lambda: _cur_thresh() == 85, lambda: _set_auto_thresh(85), "Auto-switch & warn at 85% quota utilization (default)"),
                ("90%", None, lambda: _cur_thresh() == 90, lambda: _set_auto_thresh(90), "Auto-switch & warn at 90% quota utilization"),
                ("95%", None, lambda: _cur_thresh() == 95, lambda: _set_auto_thresh(95), "Auto-switch & warn at 95% quota utilization"),
            ],
            compact=True,
        )

        def _cur_strategy() -> str:
            return str(_LIVE_AUTOSWITCH_STRATEGY or "best")

        def _set_strategy(val: str, label: str) -> None:
            global _LIVE_AUTOSWITCH_STRATEGY, _LAST_CFG_NOTE
            _LIVE_AUTOSWITCH_STRATEGY = val
            fn = getattr(actions, "set_autoswitch_strategy", None)
            if callable(fn):
                fn(val)
            _LAST_CFG_NOTE = f"Strategy → {label} ✓"

        _add_cfg_segmented_bar(
            card,
            "belkins-cfg-strategy-bar",
            "",
            [
                ("Best", None, lambda: _cur_strategy() == "best", lambda: _set_strategy("best", "Best"), "Hold active seat until threshold, then pick best headroom"),
                ("Weekly", None, lambda: _cur_strategy() == "weekly-first", lambda: _set_strategy("weekly-first", "Weekly"), "Hold active seat until threshold, then land on soonest weekly reset"),
                ("Consume", None, lambda: _cur_strategy() == "consume-first", lambda: _set_strategy("consume-first", "Consume"), "Proactively drain soonest-expiring quota windows"),
                ("Prio", None, lambda: _cur_strategy() == "priority-consume-first", lambda: _set_strategy("priority-consume-first", "Priority"), "Prefer higher-priority accounts (bswap priority) before reset order"),
            ],
            compact=True,
        )

        def _cur_agy_plan() -> str:
            return str(_get_s("antigravity_plan", "auto") or "auto").lower()

        _add_cfg_segmented_bar(
            card,
            "belkins-cfg-agy-plan-bar",
            "AGY PLAN",
            [
                ("Auto", None, lambda: _cur_agy_plan() == "auto", lambda: _set_val("antigravity_plan", "auto", "AGY Plan → Auto ✓"), "Infer Antigravity plan tier from CLI statusLine or default catalog"),
                ("Free", None, lambda: _cur_agy_plan() == "free", lambda: _set_val("antigravity_plan", "free", "AGY Plan → Free ✓"), "Google Antigravity Free / Individual plan"),
                ("Pro", None, lambda: _cur_agy_plan() == "pro", lambda: _set_val("antigravity_plan", "pro", "AGY Plan → Pro ✓"), "Google AI Pro plan (Gemini 4 Neon/Carbon/Hydrogen + Partner)"),
                ("Ultra", None, lambda: _cur_agy_plan() == "ultra", lambda: _set_val("antigravity_plan", "ultra", "AGY Plan → Ultra ✓"), "Google AI Ultra plan (highest quota limits)"),
                ("Ent", None, lambda: _cur_agy_plan() == "enterprise", lambda: _set_val("antigravity_plan", "enterprise", "AGY Plan → Ent ✓"), "Google Cloud / Antigravity Enterprise plan"),
            ],
            compact=True,
        )

        def _cur_poll() -> int:
            return int(_get_s("codex_quota_interval_seconds", 300) or 300)

        _add_cfg_segmented_bar(
            card,
            "belkins-cfg-poll-bar",
            "ALERTS, POLLING & RESET RADAR",
            [
                (
                    lambda: "Bell: ON" if bool(_get_s("notifications_enabled", True)) else "Bell: OFF",
                    "bell.fill",
                    lambda: bool(_get_s("notifications_enabled", True)),
                    lambda: _toggle_key("notifications_enabled", "Alerts", True),
                    "Toggle macOS Notification Center quota alerts",
                ),
                ("1m", None, lambda: _cur_poll() == 60, lambda: _set_val("codex_quota_interval_seconds", 60, "Codex Poll → 1m ✓"), "Poll live Codex quotas every 1 minute"),
                ("5m", None, lambda: _cur_poll() == 300, lambda: _set_val("codex_quota_interval_seconds", 300, "Codex Poll → 5m ✓"), "Poll live Codex quotas every 5 minutes (recommended)"),
                ("10m", None, lambda: _cur_poll() == 600, lambda: _set_val("codex_quota_interval_seconds", 600, "Codex Poll → 10m ✓"), "Poll live Codex quotas every 10 minutes"),
                ("15m", None, lambda: _cur_poll() == 900, lambda: _set_val("codex_quota_interval_seconds", 900, "Codex Poll → 15m ✓"), "Poll live Codex quotas every 15 minutes"),
            ],
            compact=True,
        )

        _add_cfg_segmented_bar(
            card,
            "belkins-cfg-radar-bar",
            "",
            [
                (
                    lambda: f"Unlock: {'ON' if bool(_get_s('title_show_next_unlock', False)) else 'OFF'}",
                    "lock.open.fill",
                    lambda: bool(_get_s("title_show_next_unlock", False)),
                    lambda: _toggle_key("title_show_next_unlock", "Unlock Chip", False),
                    "Show next capped Claude Fable / Codex unlock countdown (🔓3h) in the menu bar",
                ),
                (
                    lambda: f"Reset Bell: {'ON' if bool(_get_s('reset_imminent_alert_enabled', True)) else 'OFF'}",
                    "bell.badge.fill",
                    lambda: bool(_get_s("reset_imminent_alert_enabled", True)),
                    lambda: _toggle_key("reset_imminent_alert_enabled", "Reset Bell", True),
                    "Notify once when a capped seat unlocks in <=15m or a Codex seat >=90% has usable reset credits",
                ),
            ],
            compact=True,
        )

        _add_cfg_segmented_bar(
            card,
            "belkins-cfg-engine-bar",
            "MODULES",
            [
                (
                    lambda: f"Guard: {'ON' if bool(_get_s('belkins_thinking_guard', True)) else 'OFF'}",
                    "shield.lefthalf.filled",
                    lambda: bool(_get_s("belkins_thinking_guard", True)),
                    lambda: _toggle_key("belkins_thinking_guard", "Guard", True),
                    "Briefly hold mid-turn auto-switches (<=90s, up to 91.5% Fable / 88% proactive buffer) while Claude is busy, switching cleanly at turn boundary",
                ),
                (
                    lambda: f"Fable: {'ON' if bool(_get_s('belkins_fable_guard', True)) else 'OFF'}",
                    "bolt.shield.fill",
                    lambda: bool(_get_s("belkins_fable_guard", True)),
                    lambda: _toggle_key("belkins_fable_guard", "Fable Guard", True),
                    "Skip Team/Pro accounts without included Fable allowance so auto-switch never hits usage-credits walls",
                ),
                (
                    lambda: f"Codex: {'ON' if bool(_get_s('codex_live_quota_enabled', False)) else 'OFF'}",
                    "antenna.radiowaves.left.and.right",
                    lambda: bool(_get_s("codex_live_quota_enabled", False)),
                    lambda: _toggle_key("codex_live_quota_enabled", "Codex Live", False),
                    "Enable live per-account Codex OAuth quota polling",
                ),
                (
                    lambda: f"AGY: {'ON' if bool(_get_s('antigravity_enabled', True)) else 'OFF'}",
                    "atom",
                    lambda: bool(_get_s("antigravity_enabled", True)),
                    lambda: _toggle_key("antigravity_enabled", "AGY", True),
                    "Enable Antigravity & Gemini Models Availability tab and background probe",
                ),
            ],
            compact=True,
        )
        _add_cfg_segmented_bar(
            card,
            "belkins-cfg-engine-bar-2",
            "",
            [
                (
                    lambda: f"Cost: {'ON' if bool(_get_s('cost_tracking_enabled', True)) else 'OFF'}",
                    "dollarsign.circle.fill",
                    lambda: bool(_get_s("cost_tracking_enabled", True)),
                    lambda: _toggle_key("cost_tracking_enabled", "Cost", True),
                    "Track local transcript token & USD spend",
                ),
                (
                    lambda: f"Anim: {'ON' if bool(_get_s('belkins_animations_enabled', True)) else 'OFF'}",
                    "sparkles",
                    lambda: bool(_get_s("belkins_animations_enabled", True)),
                    lambda: _toggle_key("belkins_animations_enabled", "Anim", True),
                    "Toggle retro pixel breathing/bobbing animations while menu is open",
                ),
                (
                    lambda: f"Slim: {'ON' if bool(_get_s('belkins_slim_hero', True)) else 'OFF'}",
                    "rectangle.compress.vertical",
                    lambda: bool(_get_s("belkins_slim_hero", True)),
                    lambda: _toggle_key("belkins_slim_hero", "Slim Hero", True),
                    "Compact 34pt command header (default); OFF shows the full 68pt RPG hero",
                ),
                (
                    lambda: f"Tail: {'ON' if bool(_get_s('belkins_native_tail', False)) else 'OFF'}",
                    "list.bullet.rectangle",
                    lambda: bool(_get_s("belkins_native_tail", False)),
                    lambda: _toggle_key("belkins_native_tail", "Menu Tail", False),
                    "Show classic macOS menu tail (Cost, Sessions, Resets, Settings) at bottom of dropdown",
                ),
            ],
            close_on_indices=(2, 3),
            compact=True,
        )
        _add_cfg_segmented_bar(
            card,
            "belkins-cfg-engine-bar-3",
            "",
            [
                (
                    lambda: f"AutoChk: {'ON' if bool(_get_s('update_check_enabled', True)) else 'OFF'}",
                    None,
                    lambda: bool(_get_s("update_check_enabled", True)),
                    lambda: _toggle_key("update_check_enabled", "Auto-Check", True),
                    "Automatically check GitHub Releases for Belkins Usage Panel updates every 6 hours",
                ),
                (
                    lambda: f"CdxAuto: {'ON' if bool(_get_s('codex_autoswitch_enabled', False)) else 'OFF'}",
                    None,
                    lambda: bool(_get_s("codex_autoswitch_enabled", False)),
                    lambda: _toggle_key("codex_autoswitch_enabled", "Codex Auto", False),
                    "Automatically switch ~/.codex/auth.json when the active Codex account hits its limit",
                ),
                (
                    lambda: f"Expiry: {'ON' if bool(_get_s('expiring_quota_alert_enabled', True)) else 'OFF'}",
                    None,
                    lambda: bool(_get_s("expiring_quota_alert_enabled", True)),
                    lambda: _toggle_key("expiring_quota_alert_enabled", "Expiry Alert", True),
                    "Warn when unused weekly quota is about to expire before its reset window",
                ),
                (
                    lambda: f"Keys: {'ON' if bool(_get_s('global_hotkeys_enabled', False)) else 'OFF'}",
                    None,
                    lambda: bool(_get_s("global_hotkeys_enabled", False)),
                    lambda: _toggle_key("global_hotkeys_enabled", "Hotkeys", False),
                    "Enable global hotkeys (⌃⌥B Switch Best, ⌃⌥U Refresh Now)",
                ),
            ],
            compact=True,
        )

        # SPEC-CAPACITY 18.2: the Mac row, a fourth MODULES row. Capacity and the two notices of
        # 17.8 are the tab's own switches (the same settings toggle); the last segment shows the
        # worktree search folder by its NAME, never its path, and a click opens the system's
        # folder picker through the app, which stores the choice as ``worktree_root``.
        def _root_name() -> str:
            return _worktree_root_name(_get_s("worktree_root", ""))

        def _pick_root() -> None:
            global _LAST_CFG_NOTE
            pick = getattr(actions, "pick_worktree_root", None)
            if callable(pick):
                pick()
                _LAST_CFG_NOTE = "Choosing the worktree folder…"

        _add_cfg_segmented_bar(
            card,
            "belkins-cfg-mac-bar",
            "",
            [
                (
                    lambda: f"Capacity: {'ON' if bool(_get_s('capacity_enabled', True)) else 'OFF'}",
                    None,
                    lambda: bool(_get_s("capacity_enabled", True)),
                    lambda: _toggle_key("capacity_enabled", "Capacity", True),
                    "Capacity: the memory, sessions and worktrees of this Mac (the Mac tab and the +N chip)",
                ),
                (
                    lambda: f"Asks: {'ON' if bool(_get_s('notify_session_asking', True)) else 'OFF'}",
                    None,
                    lambda: bool(_get_s("notify_session_asking", True)),
                    lambda: _toggle_key("notify_session_asking", "Asks notice", True),
                    "Asks: a notice when a session asks which account to use",
                ),
                (
                    lambda: f"Think: {'ON' if bool(_get_s('notify_thinking_dropped', True)) else 'OFF'}",
                    None,
                    lambda: bool(_get_s("notify_thinking_dropped", True)),
                    lambda: _toggle_key("notify_thinking_dropped", "Thinking notice", True),
                    "Think: a notice when a session's thinking was dropped by an account change",
                ),
                (
                    _root_name,
                    "folder.fill",
                    lambda: bool(_worktree_root_name(_get_s("worktree_root", "")) != "not set"),
                    _pick_root,
                    f"Worktree folder: {_root_name()}. Click to choose the folder the panel searches for worktrees.",
                ),
            ],
            close_on_indices=(3,),
            compact=True,
        )

        # OWNERSHIP & ISOLATION: the three switches that decide what happens when a session's
        # account and the shared login disagree. States come from the worker-filled snapshot;
        # shim/hooks changes are CLI operations (copied, never run from the menu).
        def _copy_cli(cmd: str) -> None:
            global _LAST_CFG_NOTE
            _copy_text(cmd, actions)
            _LAST_CFG_NOTE = f"Copied `{cmd}` ✓"

        def _shim_on() -> bool:
            return bool(getattr(snapshot, "shim_active", False))

        def _hooks_on() -> bool:
            return bool(getattr(snapshot, "hooks_installed", False))

        def _dialog_on() -> bool:
            return not bool(_get_s("account_dialog_off", False))

        dlg_supported = bool(getattr(snapshot, "account_dialog_off_supported", False))
        cc_ver = str(getattr(snapshot, "claude_code_version", "") or "").strip()
        _add_cfg_segmented_bar(
            card,
            "belkins-cfg-ownership-bar",
            "OWNERSHIP & ISOLATION",
            [
                (
                    lambda: f"Shim: {'ON' if _shim_on() else 'OFF'}",
                    "arrow.triangle.branch",
                    _shim_on,
                    lambda: _copy_cli("bswap shim off" if _shim_on() else "bswap shim on"),
                    "Shim: bswap's claude/codex shims route each new launch to its owner seat (click copies the command)",
                ),
                (
                    lambda: f"Hooks: {'ON' if _hooks_on() else 'OFF'}",
                    "link",
                    _hooks_on,
                    lambda: _copy_cli("bswap hooks off" if _hooks_on() else "bswap hooks on"),
                    "Hooks: Belkins Claude Code hooks mark compactions & ownership crossings (click copies the command)",
                ),
                (
                    lambda: f"AcctDlg: {'ON' if _dialog_on() else 'OFF'}",
                    "person.crop.circle.badge.questionmark",
                    _dialog_on,
                    lambda: _toggle_key("account_dialog_off", "Account dialog off", False),
                    "AcctDlg: Claude Code's cross-account dialog (default ON). OFF sets CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG "
                    "for bswap launches" + (f" (Claude Code {cc_ver})" if cc_ver else "")
                    + ("" if dlg_supported else " - needs Claude Code 2.1.337+")
                    + "; it never restores thinking lost across organizations",
                ),
            ],
            compact=True,
        )

        # Compact 1-line setup readiness summary (fits inside Settings <= 580pt): the score of
        # hooks.setup_readiness, carried on the snapshot, so it reads as `bswap doctor` does.
        # Codex Auto is optional and keeps its own ON/OFF switch (CdxAuto) above.
        rd_score = int(getattr(snapshot, "setup_readiness_score", 0) or 0)
        rd_total = int(getattr(snapshot, "setup_readiness_total", 0) or 0)
        all_ready_0 = rd_total > 0 and rd_score >= rd_total

        def draw_setup_readiness(pen: Any, y0: float) -> float:
            b = y0 + 13.0
            if all_ready_0:
                symbol(pen, "checkmark.shield.fill", X0 + 1.0, b - 3.6, 9.5, "belkins_good_fill", "semibold")
                text(pen, "✓ All protections active", "caption_med", "good_text", X0 + 15.0, b, maxw=W_INNER - 64.0)
                score_lbl = f"{rd_score}/{rd_total}"
                pw = _pill_w(pen, score_lbl)
                pen.pill(score_lbl, X1 - pw, b - 0.5, F["tag"][0], role="good_text", bg="belkins_good_pill", weight="semibold")
                return y0 + 18.0
            hint_lbl = "bswap setup"
            pw = _pill_w(pen, hint_lbl)
            pen.pill(hint_lbl, X1 - pw, b - 0.5, F["tag"][0], role="belkins_cmm_aqua", bg="belkins_plan_pill", weight="semibold")
            x = X0 + text(pen, "Setup:", "tag", "belkins_cmm_sub", X0, b) + 5.0
            detail = f"{rd_score}/{rd_total} recommended active" if rd_total > 0 else "not checked yet"
            text(pen, detail, "tag", "belkins_cmm_sub", x, b, maxw=X1 - pw - 6.0 - x)
            return y0 + 18.0

        readiness_tip = (
            f"✓ All protections active ({rd_score}/{rd_total} recommended)"
            if all_ready_0
            else (
                f"Setup readiness: {rd_score}/{rd_total} recommended protections active\n"
                if rd_total > 0
                else "Setup readiness: not checked yet\n"
            )
            + "Click to copy `bswap setup`"
        )

        def _on_setup_readiness_click() -> None:
            if not all_ready_0:
                _copy_cli("bswap setup")

        card.add(
            draw_setup_readiness,
            key="belkins-cfg-setup-readiness",
            ax=_ax(readiness_tip),
            tooltip=readiness_tip,
            action=(None if all_ready_0 else _on_setup_readiness_click),
            keep_open=True,
            **(ROW_HL if not all_ready_0 else {}),
        )

    card.add(_gap(5.0), key=f"belkins-cfg-foot-{sub}")
    return card


def _config_footer_card(snapshot: Any, actions: ThemeActions) -> _Card:
    """Shared compact Version, Update Check & Tools card at bottom of Settings."""
    card = _Card("belkins_card", "belkins_card_edge", rule="belkins_flame_rule")
    upd_info = getattr(snapshot, "update_info", None)
    upd_avail = bool(getattr(upd_info, "update_available", False))
    upd_panel_avail = bool(getattr(upd_info, "panel_update_available", False))
    upd_is_mock = bool(getattr(upd_info, "is_mock", False))
    upd_brand = str(getattr(upd_info, "brand", "") or APP_BRAND).strip() or APP_BRAND
    upd_cur_ver = str(getattr(upd_info, "current_version", "") or WIDGET_VERSION).strip().lstrip("vV") or WIDGET_VERSION
    upd_latest_ver = str(getattr(upd_info, "latest_version", "") or "").strip().lstrip("vV")
    upd_eng_latest = str(getattr(upd_info, "engine_latest_version", "") or "").strip().lstrip("vV")
    upd_release_url = str(getattr(upd_info, "release_url", "") or "").strip()
    upd_checked_at = getattr(upd_info, "checked_at", None)

    def _trig_update() -> None:
        global _LAST_CFG_NOTE
        fn = getattr(actions, "update_app", None)
        if callable(fn):
            fn()
        _LAST_CFG_NOTE = f"Updating {upd_brand}…"

    def _trig_check_updates() -> None:
        global _LAST_CFG_NOTE
        fn = getattr(actions, "check_updates", None)
        if callable(fn):
            fn()
        if upd_info is not None and not upd_avail:
            _LAST_CFG_NOTE = "Up to date ✓"
        else:
            _LAST_CFG_NOTE = "Checking updates…"

    def _trig_dash() -> None:
        global _LAST_CFG_NOTE
        fn = getattr(actions, "open_dashboard", None)
        if callable(fn):
            fn()
        _LAST_CFG_NOTE = "Opened Dashboard ✓"

    def _trig_csv() -> None:
        global _LAST_CFG_NOTE
        fn = getattr(actions, "export_csv", None)
        if callable(fn):
            fn()
        _LAST_CFG_NOTE = "Exported CSV ✓"

    ver_pill_s = "Update ▸" if upd_avail else "Check"
    if upd_avail and (upd_panel_avail or upd_is_mock) and upd_latest_ver:
        ver_label = f"{upd_brand} · v{upd_latest_ver} Ready"
    elif upd_avail:
        ver_label = f"{upd_brand} · Update Ready"
    else:
        ver_label = f"{upd_brand} v{upd_cur_ver}"
    ver_pill_hit_x = (X1 - 6.0) - _pill_w(_Measure(), ver_pill_s) - 4.0

    def draw_version_row(pen: Any, y0: float) -> float:
        strip_y = y0 + 4.0
        strip_h = 24.0
        edge_role = "belkins_flame_rule" if upd_avail else "belkins_inner_edge"
        pen.rrect(
            X0,
            strip_y,
            W_INNER,
            strip_h,
            6.0,
            "belkins_inner_panel",
            stroke=edge_role,
            stroke_width=0.9 if upd_avail else 0.75,
        )
        sb = strip_y + 15.8
        ic_name = "arrow.down.circle.fill" if upd_avail else "checkmark.seal.fill"
        ic_role = "belkins_flame_rule" if upd_avail else "belkins_good_fill"
        symbol(pen, ic_name, X0 + 8.0, strip_y + strip_h / 2.0, 10.0, ic_role, "semibold")
        pw = _pill_w(pen, ver_pill_s)
        pill_x = X1 - pw - 6.0
        pen.pill(
            ver_pill_s,
            pill_x,
            sb - 0.5,
            F["tag"][0],
            role="belkins_flame_text" if upd_avail else "belkins_plan_text",
            bg="belkins_flame_pill" if upd_avail else "belkins_plan_pill",
            weight="semibold",
        )
        text(
            pen,
            ver_label,
            "caption_med",
            "belkins_flame_text" if upd_avail else "label",
            X0 + 24.0,
            sb,
            maxw=max(60.0, (pill_x - 6.0) - (X0 + 24.0)),
        )
        return strip_y + strip_h + 2.0

    def on_version_row_click(click_x: float) -> None:
        if upd_avail:
            if click_x >= ver_pill_hit_x:
                _trig_update()
            else:
                open_fn = getattr(actions, "open_url", None)
                if upd_release_url and callable(open_fn):
                    open_fn(upd_release_url)
                else:
                    _trig_update()
        else:
            _trig_check_updates()

    checked_suffix = ""
    if isinstance(upd_checked_at, (int, float)) and upd_checked_at > 0:
        try:
            checked_suffix = f" · checked {dt.datetime.fromtimestamp(float(upd_checked_at)).strftime('%H:%M')}"
        except (OSError, OverflowError, ValueError):
            checked_suffix = ""
    ver_tip = (
        f"{ver_label} — click Update ▸ to run `bswap update`"
        if upd_avail
        else f"{ver_label} (up to date{checked_suffix}) — click Check to look for updates"
    )
    if upd_avail and not (upd_panel_avail or upd_is_mock) and upd_eng_latest:
        ver_tip = f"{ver_label} (runtime v{upd_eng_latest}) — click Update ▸ to run `bswap update`"
    card.add(
        draw_version_row,
        key="belkins-cfg-version-row",
        ax=ver_tip,
        tooltip=ver_tip,
        action=_trig_update if upd_avail else _trig_check_updates,
        on_click_x=on_version_row_click,
        keep_open=not upd_avail,
        no_hover_bg=True,
    )

    tools_update_lbl = (
        f"Update v{upd_latest_ver}"
        if upd_avail and (upd_panel_avail or upd_is_mock) and upd_latest_ver
        else ("Update Ready" if upd_avail else "Update App")
    )
    _add_cfg_segmented_bar(
        card,
        "belkins-cfg-actions-bar",
        "TOOLS",
        [
            (
                tools_update_lbl,
                "arrow.triangle.2.circlepath",
                lambda: upd_avail,
                _trig_update,
                "Update Belkins Usage Panel & runtime (bswap update)",
            ),
            ("Cmd Center", "safari.fill", lambda: False, _trig_dash, "Open the local Belkins Usage Panel HTML Command Center"),
            ("Export CSV", "square.and.arrow.down.fill", lambda: False, _trig_csv, "Export daily token & USD history to ~/Downloads"),
        ],
        keep_open=False,
    )

    card.add(_gap(5.0), key="belkins-cfg-foot")
    return card


def _tag_blocks(
    blocks: list[Block],
    tab_id: str,
    extra_pred: Callable[[], bool] | None = None,
) -> list[Block]:
    for b in blocks:
        b.tab = tab_id
        prev = b.is_visible
        if extra_pred is None and prev is None:
            b.is_visible = lambda t=tab_id: _ACTIVE_TAB == t
        elif extra_pred is None:
            b.is_visible = lambda t=tab_id, pv=prev: (_ACTIVE_TAB == t) and pv()
        elif prev is None:
            b.is_visible = lambda t=tab_id, p=extra_pred: (_ACTIVE_TAB == t) and p()
        else:
            b.is_visible = lambda t=tab_id, p=extra_pred, pv=prev: (_ACTIVE_TAB == t) and p() and pv()
    return blocks


def _footer_dock_block(snapshot: Any, actions: ThemeActions) -> Block:
    """CleanMyMac-style bottom utility dock (`[▤]   Open Command Center   [↻] [⚙] [⏻]`).

    Three plain controls: the gear is Settings' one entry point (lit while Settings is open,
    a second click goes back to the Hub). The Hub view style lives in Settings ▸ Display.
    """
    btn_sz = 26.0
    btn_gap = 5.0
    n_btn = 3
    dock_blk: Block | None = None

    def paint(pen: Pen, w: float, h: float) -> None:
        _draw_cmm_backdrop(pen, w, h)
        pen.line(0.0, 1.0, w, "belkins_hair", thickness=0.5)
        y = 7.0
        mid_y = y + btn_sz / 2.0
        fill, edge, _ = _card_surface_roles("belkins_glass_btn", "belkins_glass_btn_edge", None)

        # Left square Command Center button (`macwindow` -> `chart.bar.fill` fallback)
        lx = CARD_X
        draw_glass_tile(pen, lx, y, btn_sz, btn_sz, 6.5, fill, edge)
        sw_left = pen.symbol(
            "macwindow",
            lx + btn_sz / 2.0,
            mid_y,
            11.0,
            "belkins_cmm_aqua",
            "semibold",
            anchor="center",
        )
        if sw_left <= 0.0:
            pen.symbol(
                "chart.bar.fill",
                lx + btn_sz / 2.0,
                mid_y,
                10.5,
                "belkins_cmm_aqua",
                "semibold",
                anchor="center",
            )

        # Right square icon buttons (`Refresh`, `Settings`, `Quit`)
        cfg_on = _ACTIVE_TAB == "config"
        right_icons = [
            ("arrow.clockwise", "belkins_cmm_sub", False),
            ("gearshape.fill", "belkins_cmm_aqua" if cfg_on else "belkins_cmm_sub", cfg_on),
            ("power", "belkins_cmm_coral", False),
        ]
        r_start = w - CARD_X - len(right_icons) * btn_sz - (len(right_icons) - 1) * btn_gap
        for idx, (ic_nm, ic_rl, lit) in enumerate(right_icons):
            rx = r_start + idx * (btn_sz + btn_gap)
            if lit:
                draw_glass_tile(pen, rx, y, btn_sz, btn_sz, 6.5, "belkins_tab_active_glass", "belkins_tab_active_edge",
                                stroke_width=0.85)
                pen.rrect(rx + 6.0, y + btn_sz - 3.2, btn_sz - 12.0, 2.0, 1.0, "belkins_codex_rule")
            else:
                draw_glass_tile(pen, rx, y, btn_sz, btn_sz, 6.5, fill, edge)
            pen.symbol(ic_nm, rx + btn_sz / 2.0, mid_y, 10.2, ic_rl, "semibold", anchor="center")

        # Center action text (`Open Command Center`) symmetrically centered between left & right docks
        left_end = lx + btn_sz
        center_x = (left_end + r_start) / 2.0
        text(
            pen,
            "Open Command Center",
            "primary_med",
            "label",
            center_x,
            y + 17.5,
            center=True,
            maxw=max(60.0, r_start - left_end - 10.0),
        )

    def on_click_x(click_x: float) -> None:
        r_start = W - CARD_X - n_btn * btn_sz - (n_btn - 1) * btn_gap
        if click_x >= r_start - 2.0:
            rel = max(0.0, click_x - r_start)
            slot = min(n_btn - 1, int(rel // (btn_sz + btn_gap)))
            if slot <= 0:
                if dock_blk is not None:
                    dock_blk.keep_open = True
                if callable(actions.refresh):
                    actions.refresh()
            elif slot == 1:
                if dock_blk is not None:
                    dock_blk.keep_open = True
                set_active_tab("party" if _ACTIVE_TAB == "config" else "config")
            else:
                if dock_blk is not None:
                    dock_blk.keep_open = False
                if callable(actions.quit_app):
                    actions.quit_app()
            return
        if dock_blk is not None:
            dock_blk.keep_open = False
        if callable(actions.open_dashboard):
            actions.open_dashboard()

    dock_blk = Block(
        40.0,
        paint,
        key="belkins-footer-dock",
        tooltip="Open Command Center · ↻ Refresh · ⚙ Settings (click again for the Hub) · ⏻ Quit",
        ax="Open Command Center, Refresh, Settings, Quit",
        action=actions.open_dashboard,
        on_click_x=on_click_x,
        keep_open=False,
        no_hover_bg=True,
    )
    return dock_blk


# ------------------------------------------------------------------ build ---

HUB_BUDGET_PT = 760.0
"""Gate 2: header + tab bar + Hub + dock never taller than this (the Hub folds to fit)."""


def _tab_bar_h_after(blocks: list[Block]) -> float:
    """0 once the tab bar is in *blocks* (already counted), else its 36 pt."""
    return 0.0 if any(b.key == "belkins-tab-bar" for b in blocks) else 36.0


class _TabAnchor(Block):
    """Where a tab that is not shown sits in :func:`build`'s list (SPEC-CAPACITY 19.5).

    A rebuild of the whole menu happened on every publish and made the blocks of all eight
    tabs, of which one is seen. An anchor holds its tab's builder instead and is never drawn
    (no height, never visible). Its blocks are made from the same snapshot the first time the
    tab is shown, and once: iterating :class:`TabBlocks` yields them once the tab is the active
    one, and an open menu inserts them when the tab is clicked
    (:func:`card_base._sync_menu_visibility`). So a tab switched to draws what it drew when
    every tab was built at each rebuild."""

    def __init__(self, tab_id: str, builder: Callable[[], list[Block]]) -> None:
        super().__init__(0.0, None, key=f"belkins-tab-anchor-{tab_id}", tab=tab_id, is_visible=lambda: False)
        self.lazy_tab = tab_id
        self._builder: Callable[[], list[Block]] | None = builder
        self._built: list[Block] | None = None

    def due(self) -> bool:
        """Whether its tab is the one shown now."""
        return _ACTIVE_TAB == self.lazy_tab

    @property
    def built(self) -> bool:
        return self._built is not None

    def blocks(self) -> list[Block]:
        """The tab's blocks, made on the first call and the same list after."""
        if self._built is None:
            builder, self._builder = self._builder, None
            self._built = list(builder()) if builder is not None else []
        return self._built


class TabBlocks(list):  # type: ignore[type-arg]
    """:func:`build`'s list. Iterating it yields each :class:`_TabAnchor` whose tab is shown (or
    was built already) as its tab's blocks, and every other anchor as itself: a reader that
    switches the tab and then reads the list sees that tab, as when every tab was built."""

    def __iter__(self) -> Any:
        for block in list.__iter__(self):
            if isinstance(block, _TabAnchor) and (block.built or block.due()):
                yield from block.blocks()
            else:
                yield block


def every_tab(blocks: Any) -> list[Block]:
    """*blocks* (:func:`build`'s list) with every tab built, in order: for a reader that is not
    the menu and reads tabs that are not shown (a test, an offscreen render of all tabs). The
    menu never calls it: there a tab is built when it is shown (SPEC-CAPACITY 19.5)."""
    out: list[Block] = []
    for block in (list.__iter__(blocks) if isinstance(blocks, list) else iter(blocks)):
        if isinstance(block, _TabAnchor):
            out += block.blocks()
        else:
            out.append(block)
    return out


def build(snapshot: Any, now: float, actions: ThemeActions | None = None) -> list[Block]:
    """Blocks for the top of the Belkins dropdown; the app appends the native tail.

    The header, the tab bar and the dock are built now, with the shown tab's blocks; every
    other tab is a :class:`_TabAnchor`, built when it is shown (SPEC-CAPACITY 19.5). The tab
    bar's counts come from the snapshot, never from built blocks."""
    from .. import app as A
    from .. import render as R

    global _LIVE_AUTOSWITCH, _LIVE_CODEX_AUTOSWITCH, _LIVE_AUTOSWITCH_THRESHOLD, _LIVE_AUTOSWITCH_STRATEGY, _CONTAINERS_ASK, _MAC_BUILT
    _ensure_roles()
    # Only a Mac tab built from this snapshot may set what an opening of its Memory page asks.
    _CONTAINERS_ASK, _MAC_BUILT = None, False
    acts = actions or ThemeActions()
    _LIVE_SETTINGS.clear()
    if isinstance(getattr(snapshot, "settings", None), dict):
        _LIVE_SETTINGS.update(snapshot.settings)
    _LIVE_AUTOSWITCH = bool(getattr(snapshot, "autoswitch_enabled", False))
    _LIVE_CODEX_AUTOSWITCH = bool(
        getattr(snapshot, "codex_autoswitch_enabled", False)
        or _LIVE_SETTINGS.get("codex_autoswitch_enabled", False)
    )
    _LIVE_SETTINGS["codex_autoswitch_enabled"] = _LIVE_CODEX_AUTOSWITCH
    raw_thr = getattr(snapshot, "autoswitch_threshold", None)
    _LIVE_AUTOSWITCH_THRESHOLD = float(
        raw_thr if raw_thr is not None else (_LIVE_SETTINGS.get("notification_threshold_pct", 85.0) or 85.0)
    )
    _LIVE_AUTOSWITCH_STRATEGY = str(getattr(snapshot, "autoswitch_strategy", "best") or "best")
    companion = companion_from_snapshot(snapshot)

    attn = _attention_spec(A, snapshot, acts)
    radar = _fleet_reset_radar(A, snapshot, now)
    initial_hub = _cur_hub_view(snapshot)
    upd_ready = bool(getattr(getattr(snapshot, "update_info", None), "update_available", False))
    agy_live = bool(
        snapshot.settings.get("antigravity_enabled", True)
        and getattr(snapshot, "antigravity", None) is not None
        and str(getattr(getattr(snapshot, "antigravity", None), "probe_mode", "") or "").lower() != "disabled"
    )
    # When Update Ready + Reset Radar + AGY strip are ALL visible simultaneously
    # on Hub / luxury, auto-compact the top hero to keep popover height <= 760pt.
    auto_slim_hero = bool(initial_hub == "luxury" and upd_ready and agy_live and radar is not None)

    # 1. Always-visible Command Header (34pt slim by default) + 5-Tab Primary Bar
    hero_card = _companion_card(snapshot, companion, acts, auto_slim=auto_slim_hero)
    blocks: list[Block] = hero_card.blocks(TOP_GAP, 2.0)

    claude_sp = _claude_spec(A, R, snapshot, now, acts)
    codex_sp = _codex_spec(A, R, snapshot, now, acts)
    if claude_sp:
        own = _ownership_summary(snapshot)
        if own:
            claude_sp["ownership"] = own
        c_hero = claude_sp.get("hero")
        if c_hero and c_hero.get("fallback") and radar is not None:
            nxt_u = getattr(getattr(radar, "capacity", None), "claude_next_unlock", None)
            if nxt_u is not None:
                al = _short_alias(str(getattr(nxt_u, "alias", "") or ""))
                cd = str(getattr(nxt_u, "countdown_label", "") or "").strip()
                c_hero["next_unlock"] = " ".join(p for p in ("next 🔓", al, cd) if p)
    claude_cnt = len(getattr(snapshot, "accounts", ()) or ())
    codex_cnt = len([r for r in A._visible_quota_rows_of(snapshot) if r.vendor != A.VENDOR_CLAUDE and r.slot < 0])
    from . import mac_needs, needs_count, needs_sentence

    needs = mac_needs(snapshot)
    blocks.append(_tab_bar_block(claude_cnt, codex_cnt, needs_count(needs), needs_sentence(needs)))

    # 2. Tab "party" ("Hub"): all 4 Hub View Styles (`luxury`, `detailed`, `bento`, `cleanmymac`) for instant
    # in-menu switching. Each view folds (density 0 -> 4) until header + tab bar + Hub + dock fit the 760 pt budget.
    # Each tab below is a builder: only the shown tab's blocks are made now, and another tab's
    # when it is shown (SPEC-CAPACITY 19.5, _TabAnchor). Every builder reads this one snapshot.
    hub_overhead = sum(b.height for b in blocks) + _tab_bar_h_after(blocks) + 40.0

    def party() -> list[Block]:
        out: list[Block] = []
        for hub_mode in _HUB_VIEWS:
            kp = "belkins-hub" if hub_mode == initial_hub else f"belkins-hub-{hub_mode}"
            density = 0
            while True:
                hub_blocks = _hub_bento_blocks(
                    claude_sp,
                    codex_sp,
                    snapshot,
                    attn,
                    acts,
                    view_mode=hub_mode,
                    key_prefix=kp,
                    radar=radar,
                    density=density,
                )
                hub_h = sum(b.height for b in hub_blocks if b.is_visible is None or b.is_visible())
                if density >= 4 or hub_overhead + hub_h <= HUB_BUDGET_PT:
                    break
                density += 1
            out += _tag_blocks(
                hub_blocks,
                "party",
                extra_pred=lambda m=hub_mode: _cur_hub_view(snapshot) == m,
            )
        return out

    # 2b. Tab "mac" ("Mac"): the control room (SPEC-CAPACITY 13.5): the Mac, every session, leftovers
    def mac() -> list[Block]:
        out = _tag_blocks(_mac_tab_blocks(snapshot, acts), "mac")
        _mac_tab_built()
        return out

    # 3. Tab "claude": Full Claude Party Manager + Individual Re-Login Slots + Active Claude CLI Sessions
    def claude() -> list[Block]:
        out: list[Block] = []
        if claude_sp:
            claude_attn = [it for it in (attn["items"] if attn else ()) if it["provider"] == "Claude"]
            out += _tag_blocks(
                _provider_card(claude_sp, claude_attn, key_prefix="belkins", expand_attn=True).blocks(4.0, 4.0),
                "claude",
            )
            sess_card = _claude_sessions_card(snapshot, acts)
            if sess_card is not None:
                out += _tag_blocks(sess_card.blocks(4.0, TAIL_GAP), "claude")
        return out

    # 4. Tab "codex": Full Codex Party Manager + Detailed Fleet Line
    def codex() -> list[Block]:
        if not codex_sp:
            return []
        codex_attn = [it for it in (attn["items"] if attn else ()) if it["provider"] == "Codex"]
        return _tag_blocks(
            _provider_card(codex_sp, codex_attn, key_prefix="belkins", expand_attn=True).blocks(4.0, TAIL_GAP),
            "codex",
        )

    # 4b. Tab "antigravity" ("AGY"): Antigravity & Gemini Models Availability Matrix
    def antigravity() -> list[Block]:
        return _tag_blocks(
            _render_antigravity_tab(snapshot, now, acts, "gemini"),
            "antigravity",
            extra_pred=lambda: _AGY_SUBTAB == "gemini",
        ) + _tag_blocks(
            _render_antigravity_tab(snapshot, now, acts, "all"),
            "antigravity",
            extra_pred=lambda: _AGY_SUBTAB == "all",
        )

    # 5. Tab "dex": Interactive Boss Raid Arena + Daily Crate + 8-Stage Pokedex / 14-Trophy Bento Grid
    def dex() -> list[Block]:
        return _tag_blocks(
            _dex_card(snapshot, companion, "pokedex").blocks(4.0, TAIL_GAP),
            "dex",
            extra_pred=lambda: _DEX_SUBTAB == "pokedex",
        ) + _tag_blocks(
            _dex_card(snapshot, companion, "trophies").blocks(4.0, TAIL_GAP),
            "dex",
            extra_pred=lambda: _DEX_SUBTAB == "trophies",
        )

    # 6. Tab "shop": 12-Item Belkins Spark Vault ("gear" sub-tab & "style" sub-tab)
    def shop() -> list[Block]:
        return _tag_blocks(
            _shop_card(snapshot, companion, "gear").blocks(4.0, TAIL_GAP),
            "shop",
            extra_pred=lambda: _SHOP_SUBTAB == "gear",
        ) + _tag_blocks(
            _shop_card(snapshot, companion, "style").blocks(4.0, TAIL_GAP),
            "shop",
            extra_pred=lambda: _SHOP_SUBTAB == "style",
        )

    # 7. Tab "config": 2-Sub-Tab Settings (`Display` | `Engine & Updates`) + Shared Version/Tools Footer
    def config() -> list[Block]:
        return (
            _tag_blocks(
                _config_card(snapshot, acts, "display").blocks(4.0, 2.0),
                "config",
                extra_pred=lambda: _CFG_SUBTAB == "display",
            )
            + _tag_blocks(
                _config_card(snapshot, acts, "engine").blocks(4.0, 2.0),
                "config",
                extra_pred=lambda: _CFG_SUBTAB == "engine",
            )
            + _tag_blocks(
                _config_footer_card(snapshot, acts).blocks(2.0, 4.0),
                "config",
            )
        )

    for tab_id, builder in (
        ("party", party), ("mac", mac), ("claude", claude), ("codex", codex), ("antigravity", antigravity),
        ("dex", dex), ("shop", shop), ("config", config),
    ):
        anchor = _TabAnchor(tab_id, builder)
        if _ACTIVE_TAB == tab_id:
            blocks += anchor.blocks()
        else:
            blocks.append(anchor)

    # 8. Always-visible Liquid Glass Utility Dock
    blocks.append(_footer_dock_block(snapshot, acts))
    return TabBlocks(blocks)
