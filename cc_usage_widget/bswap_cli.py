"""Belkins Usage Panel (`bswap` / `belkins`) — Interactive TUI & Unified CLI for Belkins AI Squad, Cyber-Forge, Boss Raids & Spark Vault.

Replaces raw ``cswap`` commands with a Belkins-branded interactive TUI and CLI that:
- Launches an interactive arrow-key selector TUI (`bswap` with no args) with live Companion HUD, Account Switcher, Spark Vault, Boss Raid Arena, Cyber-Form Morphing, and Hall of Fame Trophies
- Shows your live Belkins AI Companion (8 Cyber-Forms, Level, ATK, Crit, Boss Raid HP, SparkCoins, 14 Trophies)
- Includes the 12-item Belkins Spark Vault (`bswap vault`, `bswap buy <item>`, `bswap equip <item>`)
- Includes the Boss Raid Arena (`bswap raid [strikes]`) & Cyber-Form Morphing (`bswap morph <stage|auto>`)
- Unifies Claude account switching, Codex account management, Companion inspection, and menu-bar controls
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import difflib
import errno
import fcntl
import getpass
import inspect
import io
import json
import math
import os
import plistlib
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, is_dataclass, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from . import belkins_game, updater, wake
from .accounts import DEFAULT_PINNED_ADMISSION_MAX_PCT
from .contracts import (
    APP_BRAND,
    CODEX_ACCOUNTS_DIR,
    CODEX_ACCOUNTS_REGISTRY_PATH,
    CODEX_FETCH_EXPIRE_SECONDS,
    CODEX_QUOTA_SNAPSHOTS_PATH,
    VENDOR_CLAUDE,
    VENDOR_CODEX,
    WIDGET_HOME,
    WIDGET_VERSION,
    AccountRow,
    spawn_run,
)
from .pricing import DEFAULT_PRICING
from .rollup import DailyRollupStore

_INSTALL_DIR = Path(__file__).resolve().parents[1]
WIDGET_DIR = _INSTALL_DIR
_LAUNCH_AGENT_LABEL = "com.cc-usage-widget"
_RIVAL_LAUNCH_AGENT_LABEL = "com.claude-swap.menubar"
_FORWARDED_ENV_KEYS: tuple[str, ...] = (
    "https_proxy",
    "HTTPS_PROXY",
    "http_proxy",
    "HTTP_PROXY",
    "no_proxy",
    "NO_PROXY",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "CLAUDE_CONFIG_DIR",
    "CLAUDE_SECURESTORAGE_CONFIG_DIR",
    "XDG_DATA_HOME",
)

RESET = "\033[0m"
BOLD = "\033[1m"
DIM = "\033[2m"
ORANGE = "\033[38;2;255;92;38m"
GOLD = "\033[38;2;250;194;46m"
GREEN = "\033[38;2;56;217;122m"
CYAN = "\033[38;2;77;184;255m"
RED = "\033[38;2;245;84;84m"
PURPLE = "\033[38;2;192;132;252m"

_COLOUR_NAMES = ("RESET", "BOLD", "DIM", "ORANGE", "GOLD", "GREEN", "CYAN", "RED", "PURPLE")
"""The colour constants above. Every print reads them from the module at call time, so
:func:`_colours_off_unless_wanted` blanks them in one place for the whole process."""


def _colour_wanted(environ: Mapping[str, str] | None = None, stream: Any = None) -> bool:
    """Colour only on a terminal and only while ``NO_COLOR`` is not set (any value counts, the
    empty string included): a log file, a pipe into ``grep`` or an agent reading the output
    gets plain words, never escape codes it would print or parse as text."""
    env = os.environ if environ is None else environ
    if "NO_COLOR" in env:
        return False
    out = sys.stdout if stream is None else stream
    try:
        return bool(out.isatty())
    except (AttributeError, ValueError, OSError):
        return False


def _colours_off_unless_wanted() -> dict[str, str] | None:
    """Blank every colour constant for this process when colour is not wanted, and return the
    old values so :func:`main` can put them back (a test that calls ``main`` twice in one
    process sees each call decide on its own). ``None`` when colour stays on."""
    if _colour_wanted():
        return None
    module = globals()
    saved = {name: module[name] for name in _COLOUR_NAMES}
    for name in _COLOUR_NAMES:
        module[name] = ""
    return saved


_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_UPSTREAM_UPDATE_NOTICE_RE = re.compile(
    r"^\s*A newer version of (?:claude-swap|Belkins Swap \(bswap\)) is available\b.*"
    r"Run `(?:cswap|bswap|uv tool|pipx)\b[^`]*`.*$",
    re.IGNORECASE,
)
_REBRAND_CLAUDE_SWAP_RE = re.compile(r"(?<![\w.@/-])claude-swap(?![\w.@/-])")
_REBRAND_CSWAP_RE = re.compile(r"(?<![\w.@/-])cswap(?![\w.@/-])")

_TTY_PASSTHROUGH_COMMANDS: frozenset[str] = frozenset({"tui", "watch", "run"})
_PROMPT_INTERACTIVE_COMMANDS: frozenset[str] = frozenset(
    {"add", "login", "add-token", "remove", "rm", "purge"}
)
_PROMPT_INTERACTIVE_FLAGS: frozenset[str] = frozenset(
    {"--add", "--login", "--add-token", "--remove", "--purge"}
)
_UPDATE_NOTICE_SKIP_COMMANDS: frozenset[str] = frozenset(
    {
        "setup",
        "update",
        "upgrade",
        "self-update",
        "uninstall",
        "completions",
        "completion",
        "tui",
        "watch",
        "run",
        "purge",
        "--help",
        "-h",
        "help",
        "--purge",
        "--upgrade",
    }
)
_ALL_KNOWN_COMMANDS: tuple[str, ...] = tuple(
    sorted(
        {
            # Belkins Usage Panel native commands & aliases
            "tui",
            "watch",
            "status",
            "resets",
            "schedule",
            "calendar",
            "unlocks",
            "agy",
            "antigravity",
            "gemini",
            "best",
            "setup",
            "doctor",
            "diag",
            "diagnose",
            "health",
            "capacity",
            "cap",
            "machine",
            "worktrees",
            "room",
            "apps",
            "fable-guard",
            "fable_guard",
            "fableguard",
            "fable",
            "switch",
            "help",
            "version",
            "evo",
            "dex",
            "trophies",
            "companion",
            "badges",
            "pokedex",
            "forms",
            "claim",
            "daily",
            "crate",
            "drop",
            "raid",
            "attack",
            "strike",
            "boss",
            "battle",
            "morph",
            "evolve",
            "stage",
            "vault",
            "shop",
            "mart",
            "store",
            "armory",
            "buy",
            "equip",
            "unequip",
            "feed",
            "inject",
            "use",
            "dashboard",
            "dash",
            "bar",
            "widget",
            "menubar",
            "update",
            "upgrade",
            "self-update",
            "uninstall",
            "completions",
            "completion",
            "codex",
            "claude",
            "isolate",
            "locked",
            "shim",
            "shims",
            "hooks",
            "hook",
            "handoff",
            "account-dialog",
            "account_dialog",
            "account-dialog-off",
            "roi",
            "value",
            "savings",
            "threshold",
            "thresh",
            "model",
            "models",
            "strategy",
            "strat",
            "priority",
            "prio",
            "unpin",
            "unmap",
            "sessions",
            "session",
            "thinking",
            "fix-thinking",
            "sync-org",
            "restore-org",
            # Upstream claude-swap (v1.3+) subcommands & aliases
            "list",
            "ls",
            "add",
            "login",
            "add-token",
            "remove",
            "rm",
            "disable",
            "enable",
            "run",
            "map",
            "alias",
            "swap",
            "move",
            "auto",
            "config",
            "unclaimed",
            "export",
            "import",
            "import-usage",
            "purge",
        }
    )
)


def _data_home() -> Path:
    """Resolve the active panel state directory (honoring ``WIDGET_HOME`` and test overrides)."""
    if WIDGET_DIR != _INSTALL_DIR:
        return WIDGET_DIR
    env_home = (os.environ.get("CC_USAGE_WIDGET_HOME") or "").strip()
    if env_home:
        return Path(env_home).expanduser()
    return Path(WIDGET_HOME)


def _launch_agents_dir() -> Path:
    """Resolve ``~/Library/LaunchAgents`` (test seam)."""
    return Path.home() / "Library" / "LaunchAgents"


def _local_bin_dir() -> Path:
    """Resolve ``~/.local/bin`` (test seam)."""
    return Path.home() / ".local" / "bin"


def _codex_accounts_dir() -> Path:
    """Resolve tracked Codex account homes directory (test- and env-aware)."""
    override = (os.environ.get("CC_USAGE_WIDGET_CODEX_ACCOUNTS_DIR") or "").strip()
    if override:
        return Path(override).expanduser()
    if WIDGET_DIR != _INSTALL_DIR:
        return WIDGET_DIR / "codex-accounts"
    env_home = (os.environ.get("CC_USAGE_WIDGET_HOME") or "").strip()
    if env_home:
        return Path(env_home).expanduser() / "codex-accounts"
    return Path(CODEX_ACCOUNTS_DIR)


def _codex_registry_path() -> Path:
    """Resolve ``codex_accounts.json`` (test- and env-aware)."""
    override = (os.environ.get("CC_USAGE_WIDGET_CODEX_ACCOUNTS_REGISTRY") or "").strip()
    if override:
        return Path(override).expanduser()
    if WIDGET_DIR != _INSTALL_DIR:
        return WIDGET_DIR / "codex_accounts.json"
    env_home = (os.environ.get("CC_USAGE_WIDGET_HOME") or "").strip()
    if env_home:
        return Path(env_home).expanduser() / "codex_accounts.json"
    return Path(CODEX_ACCOUNTS_REGISTRY_PATH)


def _codex_snapshots_path() -> Path:
    """Resolve ``codex_quota_snapshots.json`` (test- and env-aware)."""
    override = (os.environ.get("CC_USAGE_WIDGET_CODEX_QUOTA_SNAPSHOTS") or "").strip()
    if override:
        return Path(override).expanduser()
    if WIDGET_DIR != _INSTALL_DIR:
        return WIDGET_DIR / "codex_quota_snapshots.json"
    env_home = (os.environ.get("CC_USAGE_WIDGET_HOME") or "").strip()
    if env_home:
        return Path(env_home).expanduser() / "codex_quota_snapshots.json"
    return Path(CODEX_QUOTA_SNAPSHOTS_PATH)


def _widget_log_path() -> Path:
    """Resolve ``logs/widget.log`` under active data home (fallback ``WIDGET_DIR``)."""
    primary = _data_home() / "logs" / "widget.log"
    if primary.is_file() or _data_home() == WIDGET_DIR:
        return primary
    alt = WIDGET_DIR / "logs" / "widget.log"
    return alt if alt.is_file() else primary


def _update_cache_path() -> Path | None:
    """Resolve ``update_check.json`` path (``None`` lets ``updater`` honor env override)."""
    cache_env = (os.environ.get("CC_USAGE_WIDGET_UPDATE_CHECK") or "").strip()
    if cache_env:
        return Path(cache_env).expanduser()
    return _data_home() / "update_check.json"


def _tool_search_dirs() -> tuple[Path, ...]:
    """Candidate executable directories checked when launchd supplies a minimal ``PATH``."""
    home = Path.home()
    return (
        home / ".local" / "bin",
        Path("/opt/homebrew/bin"),
        Path("/usr/local/bin"),
        home / ".cargo" / "bin",
    )


def _resolve_tool_bin(name: str) -> str | None:
    """Resolve *name* (``uv``, ``pipx``, etc.) across ``PATH`` and standard macOS locations."""
    found = shutil.which(name)
    if found:
        return name
    for directory in _tool_search_dirs():
        try:
            cand = directory / name
            if cand.is_file() and os.access(cand, os.X_OK):
                return str(cand)
        except OSError:
            continue
    return None


def _notify_panel_wake(scopes: Iterable[str] | str, *, force: bool = False) -> bool:
    """Signal the running ``Belkins Usage Panel`` to refresh *scopes* in <250ms.

    Never raises. Skips when ``CC_USAGE_WIDGET_NO_REVEAL=1`` unless *force* is
    True or ``BELKINS_FORCE_WAKE=1`` is set (explicit live-wake verification).
    """
    if (
        not force
        and os.environ.get("CC_USAGE_WIDGET_NO_REVEAL") == "1"
        and os.environ.get("BELKINS_FORCE_WAKE") != "1"
    ):
        return False
    try:
        return bool(wake.notify_widget_wake(scopes, widget_home=_data_home()))
    except Exception:
        return False


def _allow_home_launcher_ops() -> bool:
    """Return True when inspecting/updating LaunchAgents & ``~/.local/bin`` is safe.

    Always True in normal interactive/launchd runs (``CC_USAGE_WIDGET_NO_REVEAL != '1'``),
    or in tests that redirect ``_launch_agents_dir()`` / ``_local_bin_dir()`` away from
    the real user home directory.
    """
    if os.environ.get("CC_USAGE_WIDGET_NO_REVEAL") != "1":
        return True
    real_agents = Path.home() / "Library" / "LaunchAgents"
    real_bin = Path.home() / ".local" / "bin"
    return _launch_agents_dir() != real_agents or _local_bin_dir() != real_bin


def _find_cswap() -> Path | None:
    local = _local_bin_dir() / "cswap"
    if local.is_file():
        return local
    which = shutil.which("cswap")
    if which:
        return Path(which)
    for directory in _tool_search_dirs():
        cand = directory / "cswap"
        if cand.is_file() and os.access(cand, os.X_OK):
            return cand
    return None


def sanitize_cswap_output(text: str, *, is_json: bool = False) -> str:
    """Strip leaked upstream update banners and safely rebrand cswap/claude-swap copy.

    When *is_json* is True, returns *text* completely untouched so JSON payloads
    are never corrupted. Rebranding uses email/path-safe boundaries so emails
    (``foo-cswap@bar.com``), URLs, and ``.claude-swap-backup`` paths stay intact.
    """
    if not text or is_json:
        return text

    kept: list[str] = []
    skip_next_blank = False
    for line in text.splitlines(keepends=True):
        plain = _ANSI_RE.sub("", line).strip()
        if _UPSTREAM_UPDATE_NOTICE_RE.match(plain):
            # Upstream prints `\n{muted(msg)}` — drop the preceding separator blank too.
            if kept and not _ANSI_RE.sub("", kept[-1]).strip():
                kept.pop()
            skip_next_blank = True
            continue
        if skip_next_blank and not plain:
            skip_next_blank = False
            continue
        skip_next_blank = False
        kept.append(line)

    out = "".join(kept)
    out = _REBRAND_CLAUDE_SWAP_RE.sub(APP_BRAND, out)
    out = _REBRAND_CSWAP_RE.sub("bswap", out)
    return out


def _rebrand_text(text: str) -> str:
    """Replace cswap/claude-swap branding with Belkins Usage Panel branding safely."""
    return sanitize_cswap_output(text, is_json=False)


def _fmt_tokens(n: int) -> str:
    if n >= 1_000_000_000:
        return f"{n / 1_000_000_000:.2f}B"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}K"
    return str(n)


def _load_companion_state() -> belkins_game.CompanionState:
    """Compute live CompanionState from rollups.json, game save, and account state files."""
    rollups_path = _data_home() / "rollups.json"
    tokens_30d = 0
    tokens_today = 0
    usd_30d = 0.0
    usd_today = 0.0
    models_seen: set[str] = set()
    today_str = dt.date.today().isoformat()

    if rollups_path.is_file():
        try:
            store = DailyRollupStore(path=rollups_path, keep_days=30)
            store.load()
            for rollup in store.last_n_days(30, today=today_str):
                for key, usage in (rollup.models or {}).items():
                    tok = int(usage.total_tokens)
                    if tok <= 0:
                        continue
                    models_seen.add(str(key))
                    tokens_30d += tok
                    cost = 0.0
                    try:
                        cost = float(DEFAULT_PRICING.cost_usd(str(key), usage, rollup.day))
                    except Exception:
                        cost = 0.0
                    usd_30d += cost
                    if rollup.day == today_str:
                        tokens_today += tok
                        usd_today += cost
        except Exception:
            pass

    claude_rows: list[AccountRow] = []
    recent_events: tuple[str, ...] = ()
    autoswitch_thresh: float | None = None
    try:
        from . import accounts as _accounts_mod

        src = _accounts_mod.create_account_source()
        src.refresh(force=False)
        claude_rows = list(src.rows())
        recent_events = tuple(src.recent_events())
        autoswitch_thresh = src.autoswitch_threshold()
    except Exception:
        claude_rows = []

    if not claude_rows:
        for swap_state in (
            Path.home() / ".claude-swap-backup" / "sequence.json",
            Path.home() / ".claude" / "claude-swap" / "state.json",
            Path.home() / ".claude-swap" / "state.json",
        ):
            if swap_state.is_file():
                try:
                    st = json.loads(swap_state.read_text(encoding="utf-8"))
                    active_slot = (
                        st.get("activeAccountNumber")
                        or st.get("active_account")
                        or st.get("active")
                    )
                    for k, v in (st.get("accounts", {}) or {}).items():
                        slot_num = int(k)
                        usage = v.get("usage") or {}
                        fh = (usage.get("five_hour") or {}).get("utilization")
                        sd = (usage.get("seven_day") or {}).get("utilization")
                        claude_rows.append(
                            AccountRow(
                                slot=slot_num,
                                alias=str(v.get("alias") or f"slot-{slot_num}"),
                                email=str(v.get("email") or ""),
                                is_active=(str(slot_num) == str(active_slot)),
                                disabled=bool(v.get("disabled", False)),
                                five_hour_pct=float(fh) if fh is not None else None,
                                seven_day_pct=float(sd) if sd is not None else None,
                                vendor=VENDOR_CLAUDE,
                            )
                        )
                    break
                except Exception:
                    pass

    active_codex_id = ""
    try:
        from .contracts import CODEX_AUTH_PATH

        if CODEX_AUTH_PATH.is_file():
            auth_obj = json.loads(CODEX_AUTH_PATH.read_text(encoding="utf-8"))
            if isinstance(auth_obj, dict) and isinstance(auth_obj.get("tokens"), dict):
                active_codex_id = str(auth_obj["tokens"].get("account_id") or "").strip()
    except Exception:
        active_codex_id = ""

    codex_rows: list[AccountRow] = []
    codex_reg_path = _codex_registry_path()
    codex_snap_path = _codex_snapshots_path()
    if codex_reg_path.is_file():
        try:
            reg_data = json.loads(codex_reg_path.read_text(encoding="utf-8"))
            snap_accounts: dict[str, object] = {}
            if codex_snap_path.is_file():
                try:
                    snap_data = json.loads(codex_snap_path.read_text(encoding="utf-8"))
                    snap_accounts = snap_data.get("accounts", {}) or {}
                except Exception:
                    snap_accounts = {}
            for i, entry in enumerate(reg_data.get("accounts", []) or []):
                if not isinstance(entry, dict) or not entry.get("enabled", True):
                    continue
                acc_id = str(entry.get("account_id") or "")
                alias = str(entry.get("alias") or acc_id[:8] or f"codex-{i + 1}")
                sd_pct: float | None = None
                fh_pct: float | None = None
                snap_entry = snap_accounts.get(acc_id)
                if isinstance(snap_entry, dict):
                    quota = snap_entry.get("quota")
                    if isinstance(quota, dict):
                        sd_obj = quota.get("seven_day")
                        if isinstance(sd_obj, dict) and sd_obj.get("used_percent") is not None:
                            sd_pct = float(sd_obj["used_percent"])
                        fh_obj = quota.get("five_hour")
                        if isinstance(fh_obj, dict) and fh_obj.get("used_percent") is not None:
                            fh_pct = float(fh_obj["used_percent"])
                is_cx_active = (acc_id == active_codex_id) if active_codex_id else (i == 0)
                codex_rows.append(
                    AccountRow(
                        slot=-(i + 1),
                        alias=alias,
                        email="",
                        is_active=is_cx_active,
                        five_hour_pct=fh_pct,
                        seven_day_pct=sd_pct,
                        vendor=VENDOR_CODEX,
                        switchable=False,
                    )
                )
        except Exception:
            pass
    if not codex_rows:
        codex_dir = Path.home() / ".codex-accounts"
        if codex_dir.is_dir():
            try:
                idx = -1
                for p in sorted(codex_dir.glob("*.json")):
                    if p.name.startswith(".") or p.name == "state.json":
                        continue
                    codex_rows.append(
                        AccountRow(
                            slot=idx,
                            alias=p.stem,
                            email="",
                            is_active=(idx == -1),
                            vendor=VENDOR_CODEX,
                            switchable=False,
                        )
                    )
                    idx -= 1
            except Exception:
                pass

    return belkins_game.compute_companion(
        tokens_today=tokens_today,
        tokens_30d=tokens_30d,
        usd_today=usd_today,
        usd_30d=usd_30d,
        accounts=tuple(claude_rows),
        quota_rows=tuple(codex_rows),
        distinct_models_count=len(models_seen),
        recent_switches_count=len(recent_events) if recent_events else (1 if len(claude_rows) > 1 else 0),
        recent_events=recent_events,
        autoswitch_threshold=autoswitch_thresh,
    )


def _xp_bar(frac: float, width: int = 16, color: str | None = None) -> str:
    filled = max(0, min(width, int(round(frac * width))))
    color = ORANGE if color is None else color  # read at call time, so NO_COLOR blanks it too
    return f"{color}{'█' * filled}{DIM}{'░' * (width - filled)}{RESET}"


def _print_banner() -> None:
    try:
        comp = _load_companion_state()
    except Exception:
        return

    st = comp.stage
    boss = comp.boss
    unlocked = [b for b in comp.badges if b.unlocked]
    badge_icons = " ".join(b.icon for b in unlocked) if unlocked else "none yet"
    eq_icons = " ".join(it.icon for it in comp.shop_items if it.equipped)
    gear_str = f"  {DIM}│{RESET}  Gear: {eq_icons}" if eq_icons else ""
    shiny_prefix = f"{GOLD}★ {RESET}" if "shiny_core" in comp.equipped_items else ""
    dollar = chr(36)

    print(
        f"{BOLD}{ORANGE}⚡ BELKINS AI SQUAD & CYBER-FORGE{RESET}  "
        f"{DIM}│{RESET}  {shiny_prefix}{BOLD}{st.name}{RESET} {GOLD}Lv.{comp.level}{RESET} ({st.passive})  "
        f"{DIM}│{RESET}  {RED}⚔️ {boss.player_atk} ATK ({boss.player_crit_pct}% Crit){RESET}  "
        f"{DIM}│{RESET}  {BOLD}{comp.mood_label}{RESET}  "
        f"{DIM}│{RESET}  {GOLD}🪙 {comp.coins_available:,} Coins{RESET}{gear_str}"
    )
    print(
        f"   {DIM}XP{RESET} [{_xp_bar(comp.xp_fraction)}] "
        f"{BOLD}{comp.xp_total:,}{RESET} XP (+{comp.xp_today:,}/d)  "
        f"{DIM}│{RESET}  Today: {BOLD}{_fmt_tokens(comp.tokens_today)}{RESET} tok ({dollar}{comp.usd_today:,.0f})  "
        f"{DIM}│{RESET}  Boss: {RED}{boss.spec.icon} {boss.spec.name} ({boss.hp_current:,}/{boss.hp_max:,} HP · 💀 {boss.bosses_slain}){RESET}  "
        f"{DIM}│{RESET}  🏆 {comp.unlocked_badges_count}/{len(comp.badges)}: {badge_icons}"
    )
    print()


TUI_CAPACITY_REFRESH_S = 10.0
"""How often the TUI's open Capacity menu reads again: the panel's own default pass interval."""


def _build_belkins_tui_app(switcher: object, *, start: str = "dashboard", detected: str | None = None):
    """Construct the BelkinsTuiApp instance (used by _run_belkins_tui and tests)."""
    import claude_swap.tui.app as cswap_app_mod
    from claude_swap.tui.app import CswapApp
    from claude_swap.tui.dashboard import DashboardScreen, MenuEntries, WatchScreen, _BACK
    from claude_swap.tui.theme import CSWAP_DARK, CSWAP_LIGHT, Palette
    from claude_swap.tui.widgets import AccountsPanel, MenuItem
    from rich.text import Text
    from textual.app import ComposeResult
    from textual.binding import Binding
    from textual.widgets import Footer, ListItem, ListView, Static

    class BelkinsHudPanel(Static):
        """Top HUD inside the interactive TUI showing Companion, SparkCoins, Boss HP & Update status."""

        def render(self) -> Text:
            palette = Palette.from_theme(self.app.current_theme)
            try:
                comp = _load_companion_state()
            except Exception:
                return Text("⚡ BELKINS AI SQUAD & CYBER-FORGE", style="bold #FF5C26")

            st = comp.stage
            boss = comp.boss
            eq_icons = " ".join(it.icon for it in comp.shop_items if it.equipped)
            shiny = "★ " if "shiny_core" in comp.equipped_items else ""

            t = Text()
            t.append("⚡ BELKINS MISSION CONTROL", style="bold #FF5C26")
            t.append("  │  ", style=palette.muted)
            t.append(f"{shiny}#{st.stage} {st.name} ", style="bold")
            t.append(f"Lv.{comp.level}", style="bold #FAC22E")
            t.append(f" ({st.passive})", style=palette.muted)
            t.append("  │  ", style=palette.muted)
            t.append(f"⚔️ {boss.player_atk} ATK ({boss.player_crit_pct}% Crit)", style="bold #F55454")
            t.append("  │  ", style=palette.muted)
            t.append(f"🪙 {comp.coins_available:,} SparkCoins", style="bold #FAC22E")
            if eq_icons:
                t.append("  │  ", style=palette.muted)
                t.append(f"Relics: {eq_icons}", style="bold")
            upd = _read_cached_update_info()
            if upd is not None and getattr(upd, "update_available", False) and getattr(upd, "latest_version", None):
                t.append("  │  ", style=palette.muted)
                t.append(f"⬆ v{upd.latest_version} ready", style="bold #38D97A")

            t.append("\n")
            xp_w = 12
            xp_fill = max(0, min(xp_w, int(round(comp.xp_fraction * xp_w))))
            t.append("XP ", style=palette.muted)
            t.append("━" * xp_fill, style="#FF5C26")
            t.append("─" * (xp_w - xp_fill), style=palette.track)
            t.append(f" {_fmt_tokens(comp.xp_total)} XP", style=palette.muted)

            t.append("  │  ", style=palette.muted)
            hp_w = 10
            hp_fill = max(0, min(hp_w, int(round((boss.hp_pct / 100.0) * hp_w))))
            t.append(f"Boss: {boss.spec.icon} {boss.spec.name} Lv.{boss.level} ", style="bold #F55454")
            t.append("━" * hp_fill, style="#F55454")
            t.append("─" * (hp_w - hp_fill), style=palette.track)
            t.append(f" {boss.hp_current:,}/{boss.hp_max:,} HP (💀 {boss.bosses_slain})", style=palette.muted)

            t.append("  │  ", style=palette.muted)
            t.append(f"🏆 {comp.unlocked_badges_count}/{len(comp.badges)} Trophies", style="bold #FAC22E")
            return t

    class BelkinsResetRadarPanel(Static):
        """Compact Reset Radar, Codex & Antigravity HUD strip for the interactive TUI Watch view."""

        def render(self) -> Text:
            palette = Palette.from_theme(self.app.current_theme)
            try:
                radar = _load_live_reset_radar()
            except Exception:
                return Text("🔭 RESET RADAR  │  unavailable", style=palette.muted)

            cap = radar.capacity
            cred = radar.credits
            rec = radar.recommendation
            nxt = _next_fleet_unlock(radar)

            codex_active_lbl = ""
            try:
                cx_rows = _collect_codex_quota_rows()
                cx_act = next((r for r in cx_rows if r.is_active), None)
                if cx_act is not None:
                    codex_active_lbl = f" (● {_sanitize_alias(cx_act.alias, vendor=VENDOR_CODEX, slot=cx_act.slot)})"
            except Exception:
                codex_active_lbl = ""

            agy_summary_txt = ""
            agy_style = "bold #4DB8FF"
            try:
                agy_snap = _load_antigravity_snapshot(live=False, respect_disabled=True, probe_gcp=False)
                if agy_snap is not None and str(getattr(agy_snap, "probe_mode", "")) != "disabled":
                    models = tuple(getattr(agy_snap, "models", ()) or ())
                    g4 = [m for m in models if getattr(m, "family", "") == "gemini-4"]
                    targets = g4 if g4 else [m for m in models if getattr(m, "family", "") != "partner"]
                    if targets:
                        ready_n = sum(1 for m in targets if getattr(m, "status", "") == "ready")
                        ok_n = sum(1 for m in targets if getattr(m, "status", "") in {"ready", "plan_ok"})
                        cap_n = sum(1 for m in targets if getattr(m, "status", "") == "capped")
                        if cap_n:
                            agy_summary_txt = f"✦ AGY {cap_n}/{len(targets)} capped"
                            agy_style = "bold #F55454"
                        elif ready_n:
                            agy_summary_txt = f"✦ AGY G4 {ready_n}/{len(targets)} ready"
                            agy_style = "bold #38D97A"
                        else:
                            agy_summary_txt = f"✦ AGY G4 {ok_n}/{len(targets)} ok"
                        sh_st = str(getattr(getattr(agy_snap, "service_health", None), "status", "") or "")
                        if sh_st == "operational":
                            agy_summary_txt += " · GCP ok"
                        elif sh_st in {"degraded", "outage"}:
                            agy_summary_txt += f" · GCP {sh_st}"
                            agy_style = "bold #FAC22E" if sh_st == "degraded" else "bold #F55454"
            except Exception:
                agy_summary_txt = ""

            t = Text()
            t.append("🔭 RESET RADAR", style="bold #4DB8FF")
            t.append("  │  ", style=palette.muted)
            t.append(
                f"✦ Fable {cap.claude_fable_free_seats:.1f}/{cap.claude_fable_total_seats}",
                style="bold #38D97A" if cap.claude_fable_free_seats > 0 else "bold #F55454",
            )
            t.append("  │  ", style=palette.muted)
            t.append(
                f"◈ Codex {cap.codex_free_seats:.1f}/{cap.codex_total_seats}{codex_active_lbl}",
                style="bold #38D97A" if cap.codex_free_seats > 0 else "bold #FAC22E",
            )
            t.append("  │  ", style=palette.muted)
            if cred.total_usable > 0:
                t.append(
                    f"↺ Credits {cred.live_available}× live ({cred.total_usable}× usable now)",
                    style="bold #38D97A",
                )
            elif cred.live_available > 0 or cred.total_available > 0:
                extra = (
                    f" ({cred.total_available}× total)"
                    if cred.total_available > cred.live_available
                    else ""
                )
                t.append(f"↺ Credits {cred.live_available}× live{extra}", style="bold #FAC22E")
            else:
                t.append("↺ Credits 0", style=palette.muted)

            if agy_summary_txt:
                t.append("  │  ", style=palette.muted)
                t.append(agy_summary_txt, style=agy_style)

            t.append("  │  ", style=palette.muted)
            if nxt is not None:
                t.append(
                    f"Next unlock: {_format_event_ref(nxt)} in {nxt.countdown_label} ({nxt.reset_label})",
                    style="bold #FF5C26",
                )
            elif radar.events:
                ev0 = radar.events[0]
                t.append(
                    f"Next reset: {_format_event_ref(ev0)} in {ev0.countdown_label} ({ev0.reset_label})",
                    style=palette.muted,
                )
            else:
                t.append("Next unlock: none", style=palette.muted)

            t.append("\n")
            if rec is not None:
                headline = _scrub_emails(str(rec.headline or ""))
                detail = _scrub_emails(str(rec.detail or ""))
                rec_style = {
                    "use_reset_credit": "bold #38D97A",
                    "burn_perishable": "bold #FAC22E",
                    "unlock_soon": "bold #4DB8FF",
                    "relogin_capacity": "bold #F55454",
                }.get(str(rec.kind or ""), "bold #38D97A")
                t.append("💡 ", style=rec_style)
                t.append(headline, style=rec_style)
                if detail:
                    t.append(f" — {detail}", style=palette.muted)
            else:
                t.append("💡 Fleet capacity balanced — run `bswap resets` for full schedule", style=palette.muted)
            return t

    class BelkinsWatchScreen(WatchScreen):
        """Live multi-account Watch screen enhanced with unified Reset Radar, Codex & AGY strip."""

        def compose(self) -> ComposeResult:
            yield BelkinsResetRadarPanel(id="belkins-reset-radar")
            yield Static("", id="list-title")
            yield ListView(id="accounts")
            yield Footer()

        async def _on_snapshot(self, snap) -> None:
            await super()._on_snapshot(snap)
            try:
                self.query_one("#belkins-reset-radar", BelkinsResetRadarPanel).refresh(layout=True)
            except Exception:
                pass

    class BelkinsAccountsPanel(AccountsPanel):
        """AccountsPanel wrapper that rebrands leaked `cswap` commands to `bswap` while preserving Rich styles."""

        def render(self) -> Text:
            rendered = super().render()
            plain = rendered.plain
            # Same-length 5-char substitution preserves every Rich style span offset verbatim.
            rebranded = _REBRAND_CSWAP_RE.sub("bswap", plain)
            if rebranded == plain:
                return rendered
            out = Text(rebranded, style=rendered.style)
            for span in rendered.spans:
                out.stylize(span.style, span.start, span.end)
            return out

    class BelkinsSectionHeader(ListItem):
        """Non-selectable visual section divider skipped automatically by ListView cursor movement."""

        def __init__(self, title: str, *, first: bool = False) -> None:
            cls = "menu-section-header menu-section-first" if first else "menu-section-header"
            super().__init__(Static(title, markup=False, classes=cls), disabled=True)
            self.action_id = ""

    class BelkinsMenuItem(MenuItem):
        """Cleanly aligned menu row with optional muted `[key]` shortcut prefix."""

        def __init__(self, label: str, action_id: str, *, muted: bool = False) -> None:
            key_match = re.match(r"^(\[[^\]]+\])\s+(.*)$", label)
            if key_match and not muted:
                key_tok, rest = key_match.group(1), key_match.group(2)
                styled = Text()
                styled.append(f"{key_tok:<4} ", style="bold #FF5C26")
                styled.append(rest)
                ListItem.__init__(self, Static(styled))
                self.action_id = action_id
                return
            if label.startswith("     ") and not muted:
                styled = Text()
                styled.append("     ")
                styled.append(label[5:])
                ListItem.__init__(self, Static(styled))
                self.action_id = action_id
                return
            super().__init__(label, action_id, muted=muted)

    class BelkinsDashboardScreen(DashboardScreen):
        """Clean, scannable Belkins Usage Panel TUI with grouped sections and aligned hotkeys."""

        BINDINGS = [
            Binding("s", "open_switch", "Switch"),
            Binding("w", "app.open_watch", "Watch"),
            Binding("c", "open_codex", "Codex"),
            Binding("a", "open_agy", "AGY"),
            Binding("u", "open_resets", "Resets"),
            Binding("d", "open_doctor", "Doctor"),
            Binding("S", "open_setup", "Setup", show=False),
            Binding("M", "open_capacity", "Capacity", show=False),
            Binding("p", "open_panel", "Panel", show=False),
            Binding("o", "open_dashboard", "Command Center", show=False),
            Binding("U", "run_update", "Update", show=False),
            Binding("v", "open_cyber_forge", "Cyber-Forge", show=False),
            Binding("r", "open_raid", "Raid", show=False),
            Binding("m", "open_morph", "Morph", show=False),
            Binding("escape,left", "menu_back", "Back", show=False),
            Binding("q", "app.quit", "Quit"),
            Binding("g", "app.open_auto", "Auto view", show=False),
            Binding("f", "app.refresh_full", "Refresh usage", show=False),
            Binding("j", "cursor_down", show=False),
            Binding("k", "cursor_up", show=False),
        ]

        def compose(self) -> ComposeResult:
            yield BelkinsHudPanel(id="belkins-hud")
            yield BelkinsAccountsPanel(id="accounts-panel")
            yield Static("", id="menu-title")
            yield ListView(id="menu")
            yield Footer()

        def _refresh_hud(self) -> None:
            try:
                self.query_one("#belkins-hud", BelkinsHudPanel).refresh(layout=True)
            except Exception:
                pass

        @staticmethod
        def _is_section_id(action_id: str) -> bool:
            return action_id.startswith("__section__:")

        @classmethod
        def _build_menu_widgets(cls, entries: MenuEntries) -> list[ListItem]:
            widgets: list[ListItem] = []
            seen_section = False
            for label, action_id in entries:
                if cls._is_section_id(action_id):
                    widgets.append(BelkinsSectionHeader(label, first=not seen_section))
                    seen_section = True
                else:
                    widgets.append(BelkinsMenuItem(label, action_id, muted=(action_id == "back")))
            return widgets

        @classmethod
        def _first_selectable_index(cls, entries: MenuEntries, preferred: int = 0) -> int | None:
            selectable = [i for i, (_lbl, aid) in enumerate(entries) if not cls._is_section_id(aid)]
            if not selectable:
                return None
            if preferred in selectable:
                return preferred
            for i in selectable:
                if i >= preferred:
                    return i
            return selectable[-1]

        async def _render_menu(self) -> None:
            _title, entries = self._menu_stack[-1]
            if len(self._menu_stack) == 1:
                crumb = "↑↓ navigate  ·  Enter select  ·  hotkey jumps"
            else:
                crumb = " › ".join(t for t, _ in self._menu_stack)
            self.query_one("#menu-title", Static).update(crumb)
            menu = self.query_one("#menu", ListView)
            await menu.clear()
            await menu.extend(self._build_menu_widgets(entries))
            menu.index = self._first_selectable_index(entries, 0)
            self._sync_capacity_timer()

        # The Capacity menu refreshes itself while it is the menu on screen (SPEC 18.4): every
        # push and pop renders, so the render is where the timer starts and stops.
        _capacity_timer: Any = None
        _capacity_busy: bool = False

        def _capacity_menu_open(self) -> bool:
            return bool(self._menu_stack) and self._menu_stack[-1][0] == "capacity"

        def _sync_capacity_timer(self) -> None:
            if self._capacity_menu_open():
                if self._capacity_timer is None:
                    self._capacity_timer = self.set_interval(TUI_CAPACITY_REFRESH_S, self._capacity_tick)
            elif self._capacity_timer is not None:
                timer, self._capacity_timer = self._capacity_timer, None
                try:
                    timer.stop()
                except Exception:
                    pass

        async def _capacity_tick(self) -> None:
            """One refresh of the open Capacity menu. The reading runs off the event loop (a
            Capacity pass walks the process table), one at a time, and only while this screen
            is the one shown; a closed menu stops the timer here too."""
            if not self._capacity_menu_open():
                self._sync_capacity_timer()
                return
            if self._capacity_busy or self.app.screen is not self:
                return
            self._capacity_busy = True
            try:
                entries = await asyncio.to_thread(self._capacity_entries)
                if self._capacity_menu_open():
                    await self._refresh_current_menu(entries)
            except Exception:
                pass
            finally:
                self._capacity_busy = False

        def on_unmount(self) -> None:
            timer, self._capacity_timer = self._capacity_timer, None
            if timer is not None:
                try:
                    timer.stop()
                except Exception:
                    pass

        async def _refresh_current_menu(self, entries: MenuEntries) -> None:
            if not self._menu_stack:
                return
            title, _old = self._menu_stack[-1]
            self._menu_stack[-1] = (title, entries)
            menu = self.query_one("#menu", ListView)
            prev_idx = menu.index if menu.index is not None else 0
            await menu.clear()
            await menu.extend(self._build_menu_widgets(entries))
            menu.index = self._first_selectable_index(entries, prev_idx)
            self._refresh_hud()

        def _root_entries(self) -> MenuEntries:
            upd_label = "Update Belkins Usage Panel"
            try:
                upd = _read_cached_update_info()
                if upd is not None and getattr(upd, "update_available", False) and getattr(upd, "latest_version", None):
                    upd_label = f"Update Belkins Usage Panel (v{upd.latest_version} ready)"
            except Exception:
                pass

            forge_label = "Cyber-Forge (Vault · Raid · Morph · Trophies)…"
            try:
                comp = _load_companion_state()
                if not getattr(comp, "daily_claimed", True):
                    forge_label = "Cyber-Forge (Daily crate ready · Vault · Raid · Morph)…"
            except Exception:
                pass

            setup_label = "Guided setup & readiness…"
            try:
                from . import hooks as _hooks_mod

                rd = _hooks_mod.setup_readiness(
                    home=Path.home(),
                    widget_home=_data_home(),
                    settings=_widget_settings_store().as_dict(),
                    shims_dir=_resolved_shims_dir(),
                    backup_dir=_backup_dir(),
                )
                if rd.get("ready"):
                    setup_label = f"Guided setup ({rd['score']}/{rd['total']} ready)…"
                else:
                    setup_label = f"Guided setup ({rd['score']}/{rd['total']} — {len(rd['missing'])} off)…"
            except Exception:
                pass

            return [
                ("FLEET", "__section__:fleet"),
                ("[s] Switch account…", "switch"),
                ("[w] Watch accounts", "watch"),
                ("[c] Codex accounts…", "belkins-codex"),
                ("[a] Antigravity & Gemini models…", "belkins-agy"),
                ("[u] Reset Radar & credits…", "belkins-resets"),
                ("[g] Auto-switch view", "auto"),
                ("PANEL & TOOLS", "__section__:panel"),
                (f"[S] {setup_label}", "belkins-setup"),
                ("[d] Doctor & Fable Guard…", "belkins-doctor"),
                ("[M] Capacity · this Mac…", "belkins-capacity"),
                ("[p] Menu-bar panel control…", "belkins-panel"),
                ("[o] Open Command Center (HTML)", "belkins-dashboard"),
                (f"[U] {upd_label}", "belkins-update"),
                (f"[v] {forge_label}", "belkins-cyber-forge"),
                ("ACCOUNTS", "__section__:accounts"),
                ("     Add account…", "add-menu"),
                ("     Disable / enable account…", "disable-menu"),
                ("     Remove account…", "remove-menu"),
                ("     Theme…", "theme-menu"),
                ("[q] Quit", "quit"),
            ]

        def _cyber_forge_entries(self) -> MenuEntries:
            return [
                ("Claim Daily Supply Crate (+150 CR & +15K XP)", "belkins-claim"),
                ("Belkins Spark Vault (Buy / Equip Relics)…", "belkins-vault"),
                ("Boss Raid Arena (Strike Raid Boss)…", "belkins-raid"),
                ("Morph Companion Form (8 Cyber-Forms)…", "belkins-morph"),
                ("Hall of Fame (14 Trophies)…", "belkins-trophies"),
                _BACK,
            ]

        def _codex_entries(self) -> MenuEntries:
            from . import codex_accounts as cx_mod

            entries: MenuEntries = []
            now_ts = _now_ts()
            rows_by_idx = _collect_codex_quota_rows(now=now_ts)
            reg_entries = []
            try:
                reg_entries = list(cx_mod.Registry(_codex_registry_path()).entries())
            except Exception:
                reg_entries = []

            enabled_rows_iter = iter(rows_by_idx)
            for reg_e in reg_entries:
                row = next(enabled_rows_iter, None) if reg_e.enabled else None
                alias = _sanitize_alias(reg_e.alias, vendor=VENDOR_CODEX, slot=-1, account_id=reg_e.account_id)
                if not reg_e.enabled:
                    entries.append(
                        (
                            f"  [DISABLED]  {alias:<18} ({reg_e.account_id[:8]}) — Enter to enable",
                            f"codex-enable:{reg_e.account_id}",
                        )
                    )
                    continue
                is_act = bool(row.is_active) if row is not None else False
                mark = "● ACTIVE" if is_act else "  switch"
                sd_s = f"7d {row.seven_day_pct:.0f}%" if (row is not None and row.seven_day_pct is not None) else "7d —"
                note = _scrub_emails(str(getattr(row, "attention_note", "") or "")) if row is not None else ""
                note_s = f"  ⚠ {note}" if note else ""
                cred_a = getattr(row, "reset_credits_available", None) if row is not None else None
                cred_s = f"  ↺ {cred_a}×" if isinstance(cred_a, int) and cred_a > 0 else ""
                entries.append(
                    (
                        f"{mark:<10}  {alias:<18} ({reg_e.account_id[:8]})  {sd_s:<8}{cred_s}{note_s}",
                        f"codex-switch:{reg_e.account_id}",
                    )
                )
            if not entries:
                entries.append(("No tracked Codex accounts yet — choose Login / Add below.", "codex-refresh"))
            entries.append(("ACTIONS", "__section__:codex-actions"))
            entries.append(("Login / Add Codex account (browser flow)…", "codex-login"))
            entries.append(("Adopt pending Codex logins (new-*/auth.json)", "codex-adopt"))
            entries.append(("Refresh Codex accounts", "codex-refresh"))
            entries.append(_BACK)
            return entries

        def _agy_entries(self) -> MenuEntries:
            entries: MenuEntries = []
            try:
                snap = _load_antigravity_snapshot(live=False, respect_disabled=False, probe_gcp=False)
            except Exception:
                snap = None
            key_h = _inspect_agy_key_health()
            key_s = f"configured ({key_h['source']})" if key_h["configured"] else "not set (`bswap agy key set`)"
            if snap is None:
                entries.append((f"Antigravity snapshot unavailable · Key: {key_s}", "agy-refresh"))
            else:
                probe_lbl = _AGY_PROBE_LABELS.get(str(snap.probe_mode), str(snap.probe_mode))
                sh_st = str(getattr(snap.service_health, "status", "unknown") or "unknown").title()
                entries.append(
                    (
                        f"Plan: {str(snap.plan_tier).title()}  │  Probe: {probe_lbl}  │  GCP: {sh_st}  │  Key: {key_s}",
                        "agy-refresh",
                    )
                )
                for b in getattr(snap, "quota_buckets", ()) or ():
                    pct_s = f"{b.used_pct:.0f}% used" if b.used_pct is not None else "—"
                    rst_s = f" (resets {b.reset_label})" if b.reset_label else ""
                    entries.append((f"  Quota · {b.label:<16}  {pct_s}{rst_s}", "agy-refresh"))
                for m in list(getattr(snap, "models", ()) or ())[:10]:
                    if getattr(m, "family", "") == "partner":
                        continue
                    lbl = str(getattr(m, "status_label", "") or getattr(m, "status", ""))
                    entries.append(
                        (
                            f"  {m.display_name:<24} [{lbl:<14}]  {_format_agy_model_meta(m)}",
                            "agy-refresh",
                        )
                    )
            entries.append(("ACTIONS", "__section__:agy-actions"))
            entries.append(("Force live probe (Gemini API + GCP Health)", "agy-live-probe"))
            entries.append(_BACK)
            return entries

        def _setup_entries(self) -> MenuEntries:
            from . import hooks as _hooks_mod

            rd = _hooks_mod.setup_readiness(
                home=Path.home(),
                widget_home=_data_home(),
                settings=_widget_settings_store().as_dict(),
                shims_dir=_resolved_shims_dir(),
                backup_dir=_backup_dir(),
            )
            items = rd["items"]
            codex_gate = _hooks_mod.codex_gate_status(home=Path.home())
            labels = (
                ("shim", "CLI Shims (pinned claude & codex)"),
                ("hooks", "Compaction Hooks (PreCompact / SessionStart)"),
                ("memory_gate", "Memory Gate Hook (Agent|Task|Workflow)"),
                ("handoff_skill", "/handoff Skill"),
                ("strategy_weekly_first", "Auto-Switch Strategy (weekly-first)"),
                ("fable_guard", "Fable Guard"),
            )
            entries: MenuEntries = [
                (
                    f"Setup Readiness: {rd['score']}/{rd['total']} recommended protections active",
                    "setup-refresh",
                ),
            ]
            for key, title in labels:
                mark = "✓ ON " if items.get(key) else "✗ OFF"
                entries.append((f"  {mark}  {title}", "setup-refresh"))
            cdx_mark = "ON" if rd.get("optional", {}).get("codex_autoswitch") else "OFF"
            entries.append((f"  · {cdx_mark:<12} Codex Auto-Switch (optional)", "setup-refresh"))
            dlg_mark = "ON (opt-in)" if items.get("account_dialog_off") else "OFF (default)"
            entries.append((f"  · {dlg_mark:<12} Account Dialog Off", "setup-refresh"))
            cg_mark = (
                "TRUSTED"
                if codex_gate.get("trusted")
                else ("UNTRUSTED" if codex_gate.get("hooks_configured") else "NOT SET")
            )
            entries.append((f"  · Codex Gate: {cg_mark} (read-only)", "setup-refresh"))
            entries.append(("ACTIONS", "__section__:setup-actions"))
            entries.append(
                ("Apply recommended setup (`bswap setup --apply`)", "setup-run-apply")
            )
            entries.append(("Refresh readiness", "setup-refresh"))
            entries.append(_BACK)
            return entries

        def _doctor_entries(self) -> MenuEntries:
            bdir = _backup_dir()
            fg = _fable_guard_enabled()
            policy, policy_warnings = _read_autoswitch_policy(bdir)
            bad_f, bad_d = _scan_state_permissions(_data_home(), _codex_accounts_dir())
            stale_credit, stale_reason = _read_stale_credit_reason(_claude_config_path())
            # The same three Machine checks as `bswap doctor` (`_capacity_issues`), so the two counters agree.
            # Quick: this runs on the TUI's event loop at every Doctor keypress, and needs no CPU share.
            cap_view = _capacity_machine_view(quick=True)
            machine_cnt = len(cap_view["issues"])
            issue_cnt = (
                len(policy_warnings)
                + (0 if fg else 1)
                + (1 if stale_credit else 0)
                + (1 if (bad_f or bad_d) else 0)
                + machine_cnt
            )
            fg_label = "ON (Protected)" if fg else "OFF (Unprotected)"
            entries: MenuEntries = [
                (
                    f"Fable Guard: {fg_label}  — Enter to toggle",
                    "doctor-toggle-fable",
                ),
                (
                    f"Policy: {policy.get('strategy', 'best')} @ {policy.get('threshold', 90):.0f}% "
                    f"(weekly {policy.get('weeklyThreshold') or 'unset'} · model={policy.get('model') or 'unset'})",
                    "doctor-refresh",
                ),
                (
                    f"Health Summary: {issue_cnt} finding(s)"
                    + (f" · stale credit={stale_reason}" if stale_credit else "")
                    + (f" · {len(bad_f)} perm issue(s)" if bad_f else "")
                    + (f" · {machine_cnt} machine" if machine_cnt else ""),
                    "doctor-refresh",
                ),
                (
                    f"Machine: {_capacity_headline(cap_view['snap']) if cap_view['enabled'] else 'switched off'}"
                    "  — Enter for Capacity",
                    "belkins-capacity",
                ),
                ("ACTIONS", "__section__:doctor-actions"),
                ("Run `bswap doctor --fix` (auto-heal policy, perms, plist & credits)", "doctor-run-fix"),
                ("Wake menu-bar panel now (<250ms live refresh)", "panel-wake"),
                _BACK,
            ]
            return entries

        def _capacity_entries(self) -> MenuEntries:
            entries: MenuEntries = list(_capacity_menu_entries(_capacity_machine_view(with_room=True)))
            entries.append(_BACK)
            return entries

        def _panel_entries(self) -> MenuEntries:
            rt = _probe_panel_runtime()
            pid_s = f" (PID {rt['pid']})" if rt["pid"] else ""
            upd_s = f" · v{rt['latest_version']} ready" if rt["update_available"] and rt["latest_version"] else " · up to date"
            return [
                (
                    f"{APP_BRAND}: {rt['status'].upper()}{pid_s} · v{rt['version']}{upd_s}",
                    "panel-refresh-view",
                ),
                ("ACTIONS", "__section__:panel-actions"),
                ("Refresh / wake panel (<250ms, no restart)", "panel-wake"),
                ("Restart panel (kickstart -k)", "panel-restart"),
                ("Reload LaunchAgent plist (bootout + bootstrap)", "panel-reload"),
                ("Check for updates now", "panel-check-update"),
                ("Open Command Center (HTML)", "belkins-dashboard"),
                ("Start panel LaunchAgent", "panel-start"),
                ("Stop panel LaunchAgent", "panel-stop"),
                _BACK,
            ]

        def _resets_entries(self) -> MenuEntries:
            radar = _load_live_reset_radar()
            cap = radar.capacity
            cred = radar.credits
            entries: MenuEntries = [
                (
                    f"Claude Fable {cap.claude_fable_free_seats:.1f}/{cap.claude_fable_total_seats} free  │  "
                    f"Codex {cap.codex_free_seats:.1f}/{cap.codex_total_seats} free  │  "
                    f"Credits {cred.live_available}× live ({cred.total_usable}× usable)",
                    "resets-refresh",
                ),
            ]
            if radar.recommendation is not None:
                entries.append(
                    (
                        f"Advisor: {_scrub_emails(str(radar.recommendation.headline or ''))}",
                        "resets-advisor",
                    )
                )
            for idx, ev in enumerate(radar.events[:12]):
                badge = (
                    "UNLOCK  "
                    if ev.kind == "unlock"
                    else ("EXPIRING" if ev.kind == "perishable" else "RESET   ")
                )
                pct_s = f"{ev.used_pct:3.0f}%" if ev.used_pct is not None else " — "
                entries.append(
                    (
                        f"{badge}  {_format_event_ref(ev):<28} {pct_s:>4}  in {ev.countdown_label:<8} ({ev.reset_label})",
                        f"resets-event:{idx}",
                    )
                )
            if not radar.events:
                entries.append(("No upcoming Claude or Codex resets reported.", "resets-refresh"))
            entries.append(_BACK)
            return entries

        def _vault_entries(self) -> MenuEntries:
            comp = _load_companion_state()
            entries: MenuEntries = []
            for idx, it in enumerate(comp.shop_items, start=1):
                if it.slug == "rare_candy":
                    status = f"[INJECT · {it.price} CR (×{it.count})]"
                elif it.equipped:
                    status = "[EQUIPPED · Enter to unequip]"
                elif it.owned:
                    status = "[OWNED · Enter to equip]"
                elif comp.coins_available >= it.price:
                    status = f"[BUY · {it.price} CR]"
                else:
                    status = f"[Need {it.price} CR · Have {comp.coins_available}]"
                entries.append(
                    (
                        f"{idx:>2}. {it.name:<20} {status:<30}  {it.description}",
                        f"vault-item:{it.slug}",
                    )
                )
            entries.append(_BACK)
            return entries

        def _raid_entries(self) -> MenuEntries:
            comp = _load_companion_state()
            boss = comp.boss
            return [
                (
                    f"Strike {boss.spec.name} Lv.{boss.level} (1× Attack · {boss.player_atk} ATK · {boss.hp_current:,}/{boss.hp_max:,} HP)",
                    "raid-strike:1",
                ),
                (
                    f"Combo Strike (3× Attacks · Bounty: +{boss.spec.coin_reward} CR & +{boss.spec.xp_reward:,} XP on slay)",
                    "raid-strike:3",
                ),
                (
                    "All-Out Blitz (5× Attacks)",
                    "raid-strike:5",
                ),
                (
                    "Hyper Barrage (10× Attacks)",
                    "raid-strike:10",
                ),
                _BACK,
            ]

        def _morph_entries(self) -> MenuEntries:
            comp = _load_companion_state()
            auto_mark = "● ACTIVE" if comp.selected_stage == 0 else "  select"
            entries: MenuEntries = [
                (f"{auto_mark:<10}  AUTO (Highest unlocked stage for Lv.{comp.level})", "morph-stage:0")
            ]
            for st in belkins_game.EVOLUTION_LINE:
                is_cur = st.stage == comp.stage.stage and comp.selected_stage == st.stage
                unlocked = comp.level >= st.min_level
                if is_cur:
                    mark = "● ACTIVE"
                elif unlocked:
                    mark = "✓ READY"
                else:
                    mark = f"  Lv.{st.min_level}"
                entries.append(
                    (
                        f"{mark:<10}  #{st.stage} {st.name:<15} ({st.passive:<22} · ATK {st.base_atk:>3}) — {st.lore}",
                        f"morph-stage:{st.stage}",
                    )
                )
            entries.append(_BACK)
            return entries

        def _trophy_entries(self) -> MenuEntries:
            comp = _load_companion_state()
            entries: MenuEntries = []
            for idx, b in enumerate(comp.badges, start=1):
                mark = "✓ UNLOCKED" if b.unlocked else "· LOCKED  "
                entries.append(
                    (
                        f"{mark}  {b.name:<20} ({b.progress_text}) — {b.description}",
                        f"trophy-info:{idx - 1}",
                    )
                )
            entries.append(_BACK)
            return entries

        async def action_open_codex(self) -> None:
            while len(self._menu_stack) > 1:
                self._menu_stack.pop()
            await self._push_menu("codex accounts", self._codex_entries())

        async def action_open_agy(self) -> None:
            while len(self._menu_stack) > 1:
                self._menu_stack.pop()
            await self._push_menu("antigravity & gemini", self._agy_entries())

        async def action_open_doctor(self) -> None:
            while len(self._menu_stack) > 1:
                self._menu_stack.pop()
            await self._push_menu("doctor & fable guard", self._doctor_entries())

        async def action_open_setup(self) -> None:
            while len(self._menu_stack) > 1:
                self._menu_stack.pop()
            await self._push_menu("guided setup", self._setup_entries())

        async def action_open_capacity(self) -> None:
            while len(self._menu_stack) > 1:
                self._menu_stack.pop()
            await self._push_menu("capacity", self._capacity_entries())

        async def action_open_panel(self) -> None:
            while len(self._menu_stack) > 1:
                self._menu_stack.pop()
            await self._push_menu("panel control", self._panel_entries())

        async def action_open_resets(self) -> None:
            while len(self._menu_stack) > 1:
                self._menu_stack.pop()
            await self._push_menu("reset radar", self._resets_entries())

        async def action_open_dashboard(self) -> None:
            await self._dispatch("belkins-dashboard")

        async def action_run_update(self) -> None:
            await self._dispatch("belkins-update")

        async def action_open_cyber_forge(self) -> None:
            while len(self._menu_stack) > 1:
                self._menu_stack.pop()
            await self._push_menu("cyber-forge", self._cyber_forge_entries())

        async def action_open_vault(self) -> None:
            while len(self._menu_stack) > 1:
                self._menu_stack.pop()
            await self._push_menu("spark vault", self._vault_entries())

        async def action_open_raid(self) -> None:
            while len(self._menu_stack) > 1:
                self._menu_stack.pop()
            await self._push_menu("boss raid arena", self._raid_entries())

        async def action_open_morph(self) -> None:
            while len(self._menu_stack) > 1:
                self._menu_stack.pop()
            await self._push_menu("morph cyber-form", self._morph_entries())

        async def _dispatch(self, action_id: str) -> None:
            if not action_id or self._is_section_id(action_id):
                return
            if action_id == "belkins-cyber-forge":
                await self._push_menu("cyber-forge", self._cyber_forge_entries())
                return
            if action_id == "belkins-codex":
                await self._push_menu("codex accounts", self._codex_entries())
                return
            if action_id == "codex-refresh":
                await self._refresh_current_menu(self._codex_entries())
                self.app.notify("Codex accounts refreshed")
                return
            if action_id.startswith("codex-switch:"):
                acc_id = action_id.split(":", 1)[1]
                from . import codex_accounts as cx_mod

                ok, msg = cx_mod.safe_switch_codex_auth(
                    acc_id,
                    accounts_dir=_codex_accounts_dir(),
                    auth_path=_codex_auth_path(),
                )
                if ok:
                    _notify_panel_wake(("codex",))
                self.app.notify(
                    f"Switched Codex account ({acc_id[:8]})" if ok else f"Switch failed: {msg}",
                    severity="information" if ok else "warning",
                )
                await self._refresh_current_menu(self._codex_entries())
                return
            if action_id.startswith("codex-enable:"):
                acc_id = action_id.split(":", 1)[1]
                from . import codex_accounts as cx_mod

                ok, msg = cx_mod.set_codex_enabled(acc_id, True, registry_path=_codex_registry_path())
                if ok:
                    _notify_panel_wake(("codex",))
                self.app.notify(msg, severity="information" if ok else "warning")
                await self._refresh_current_menu(self._codex_entries())
                return
            if action_id == "codex-login":
                rc = _cmd_codex(["login", "--terminal"])
                self.app.notify(
                    "Opened Terminal for Codex login" if rc == 0 else "Could not start Codex login",
                    severity="information" if rc == 0 else "warning",
                )
                return
            if action_id == "codex-adopt":
                rc = _cmd_codex(["adopt", "--replace"])
                if rc == 0:
                    _notify_panel_wake(("codex",))
                self.app.notify(
                    "Checked & adopted pending Codex logins" if rc == 0 else "No pending logins adopted",
                    severity="information" if rc == 0 else "warning",
                )
                await self._refresh_current_menu(self._codex_entries())
                return

            if action_id == "belkins-agy":
                await self._push_menu("antigravity & gemini", self._agy_entries())
                return
            if action_id == "agy-refresh":
                await self._refresh_current_menu(self._agy_entries())
                self.app.notify("Antigravity view refreshed")
                return
            if action_id == "agy-live-probe":
                try:
                    _load_antigravity_snapshot(live=True, respect_disabled=False, probe_gcp=True)
                    _notify_panel_wake(("antigravity",))
                    self.app.notify("Antigravity live probe completed")
                except Exception as exc:
                    self.app.notify(f"Live probe failed: {exc}", severity="warning")
                await self._refresh_current_menu(self._agy_entries())
                return

            if action_id == "belkins-setup":
                await self._push_menu("guided setup", self._setup_entries())
                return
            if action_id == "setup-refresh":
                await self._refresh_current_menu(self._setup_entries())
                return
            if action_id == "setup-run-apply":
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = _cmd_setup(["--apply", "--skip-runtime-update"])
                self.app.notify(
                    "Guided setup applied & woke panel" if rc == 0 else "Guided setup reported issues",
                    severity="information" if rc == 0 else "warning",
                )
                await self._refresh_current_menu(self._setup_entries())
                return

            if action_id == "belkins-doctor":
                await self._push_menu("doctor & fable guard", self._doctor_entries())
                return
            if action_id == "doctor-refresh":
                await self._refresh_current_menu(self._doctor_entries())
                return
            if action_id == "doctor-toggle-fable":
                store = _widget_settings_store()
                new_val = not bool(store.get("belkins_fable_guard", True))
                store.set("belkins_fable_guard", new_val)
                _notify_panel_wake(("settings", "accounts"))
                self.app.notify(f"Fable Guard {'ENABLED' if new_val else 'DISABLED'}")
                await self._refresh_current_menu(self._doctor_entries())
                return
            if action_id == "doctor-run-fix":
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = _cmd_doctor(["--fix"])
                self.app.notify(
                    "Doctor --fix completed & woke panel" if rc == 0 else "Doctor --fix reported issues",
                    severity="information" if rc == 0 else "warning",
                )
                await self._refresh_current_menu(self._doctor_entries())
                return

            if action_id == "belkins-panel":
                await self._push_menu("panel control", self._panel_entries())
                return
            if action_id == "panel-refresh-view":
                await self._refresh_current_menu(self._panel_entries())
                return
            if action_id == "panel-wake":
                woke = _notify_panel_wake(("all",))
                self.app.notify("Sent <250ms wake to panel" if woke else "Wrote wake signal (panel stopped)")
                await self._refresh_current_menu(self._panel_entries() if self._menu_stack and "panel" in self._menu_stack[-1][0] else self._doctor_entries())
                return
            if action_id in {"panel-restart", "panel-reload", "panel-start", "panel-stop", "panel-check-update"}:
                bar_sub = {
                    "panel-restart": "restart",
                    "panel-reload": "reload",
                    "panel-start": "on",
                    "panel-stop": "off",
                    "panel-check-update": "check-update",
                }[action_id]
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = _cmd_bar([bar_sub])
                self.app.notify(
                    f"Panel `{bar_sub}` succeeded" if rc == 0 else f"Panel `{bar_sub}` failed",
                    severity="information" if rc == 0 else "warning",
                )
                await self._refresh_current_menu(self._panel_entries())
                return

            if action_id == "belkins-capacity":
                await self._push_menu("capacity", self._capacity_entries())
                return
            if action_id == "capacity-refresh":
                await self._refresh_current_menu(self._capacity_entries())
                self.app.notify("Capacity refreshed")
                return
            if action_id == "belkins-resets":
                await self._push_menu("reset radar", self._resets_entries())
                return
            if action_id == "resets-refresh":
                await self._refresh_current_menu(self._resets_entries())
                self.app.notify("Reset Radar refreshed")
                return
            if action_id == "resets-advisor":
                radar = _load_live_reset_radar()
                if radar.recommendation is not None:
                    self.app.notify(
                        _scrub_emails(
                            f"{radar.recommendation.headline}: {radar.recommendation.detail}"
                        )
                    )
                return
            if action_id.startswith("resets-event:"):
                await self._refresh_current_menu(self._resets_entries())
                return
            if action_id == "belkins-vault":
                await self._push_menu("spark vault", self._vault_entries())
                return
            if action_id.startswith("vault-item:"):
                slug = action_id.split(":", 1)[1]
                comp = _load_companion_state()
                ok, msg = belkins_game.toggle_or_buy_shop_item(slug, comp.coins_earned)
                if ok:
                    _notify_panel_wake(("game",))
                self.app.notify(msg, severity="information" if ok else "warning")
                await self._refresh_current_menu(self._vault_entries())
                return
            if action_id == "belkins-raid":
                await self._push_menu("boss raid arena", self._raid_entries())
                return
            if action_id.startswith("raid-strike:"):
                strikes = int(action_id.split(":", 1)[1])
                last_msg = ""
                for _ in range(strikes):
                    comp = _load_companion_state()
                    _ok, last_msg = belkins_game.strike_raid_boss(comp)
                _notify_panel_wake(("game",))
                prefix = f"[{strikes}× Strike] " if strikes > 1 else ""
                self.app.notify(f"{prefix}{last_msg}")
                await self._refresh_current_menu(self._raid_entries())
                return
            if action_id == "belkins-morph":
                await self._push_menu("morph cyber-form", self._morph_entries())
                return
            if action_id.startswith("morph-stage:"):
                st_num = int(action_id.split(":", 1)[1])
                comp = _load_companion_state()
                ok, msg = belkins_game.select_companion_stage(st_num, comp.level)
                if ok:
                    _notify_panel_wake(("game",))
                self.app.notify(msg, severity="information" if ok else "warning")
                await self._refresh_current_menu(self._morph_entries())
                return
            if action_id == "belkins-trophies":
                await self._push_menu("hall of fame", self._trophy_entries())
                return
            if action_id.startswith("trophy-info:"):
                idx = int(action_id.split(":", 1)[1])
                comp = _load_companion_state()
                if 0 <= idx < len(comp.badges):
                    b = comp.badges[idx]
                    state_txt = "UNLOCKED (+250 CR)" if b.unlocked else f"Progress: {b.progress_text}"
                    self.app.notify(f"{b.name}: {b.description} [{state_txt}]")
                return
            if action_id == "belkins-dashboard":
                _cmd_dashboard([])
                self.app.notify(f"Opened {APP_BRAND} — Command Center in browser")
                return
            if action_id == "belkins-claim":
                ok, msg = belkins_game.claim_daily_supply_drop()
                if ok:
                    _notify_panel_wake(("game",))
                self._refresh_hud()
                self.app.notify(msg, severity="information" if ok else "warning")
                return
            if action_id == "belkins-update":
                rc = _cmd_update([])
                self.app.notify(
                    f"{APP_BRAND} updated & restarted!"
                    if rc == 0
                    else "Update failed — run `bswap update` in terminal",
                    severity="information" if rc == 0 else "warning",
                )
                return

            await super()._dispatch(action_id)
            if (
                action_id in {"switch", "add-menu", "disable-menu", "remove-menu"}
                or action_id.startswith(("switch:", "enable:", "disable:", "remove:", "add:"))
            ):
                _notify_panel_wake(("accounts",))

    class BelkinsTuiApp(CswapApp):
        """Belkins Usage Panel interactive Textual application."""

        TITLE = "Belkins Usage Panel (bswap)"
        CSS_PATH = Path(inspect.getfile(cswap_app_mod)).with_name("cswap.tcss")
        CSS = """
        #belkins-hud, #belkins-reset-radar {
            height: auto;
            padding: 0 3;
            background: $background;
            border-bottom: solid $panel;
        }
        #menu ListItem:disabled {
            background: transparent;
            border-left: thick $background;
            opacity: 1.0;
        }
        #menu .menu-section-header {
            color: $secondary;
            text-style: bold;
            padding-top: 1;
        }
        #menu .menu-section-first {
            padding-top: 0;
        }
        """

        def push_screen(self, screen, *args, **kwargs):  # type: ignore[override]
            if type(screen) is DashboardScreen:
                screen = BelkinsDashboardScreen()
            elif type(screen) is WatchScreen:
                screen = BelkinsWatchScreen()
            return super().push_screen(screen, *args, **kwargs)

    return BelkinsTuiApp(switcher, start=start, detected=detected)


def _run_belkins_tui(start: str = "dashboard") -> int:
    """Launch the interactive Belkins Swap arrow-key TUI built on claude_swap.tui."""
    try:
        from claude_swap.appearance import detect_terminal_background, drain_stdin
        from claude_swap.exceptions import ClaudeSwitchError
        from claude_swap.printer import error as print_error
        from claude_swap.switcher import ClaudeAccountSwitcher
    except Exception:
        return _run_cswap(["tui" if start == "dashboard" else "watch"], show_banner=True)

    try:
        switcher = ClaudeAccountSwitcher(debug=False)
    except ClaudeSwitchError as exc:
        print_error(f"Error: {exc}")
        return 1

    try:
        detected = detect_terminal_background()
    except Exception:
        detected = None
    app = _build_belkins_tui_app(switcher, start=start, detected=detected)
    try:
        drain_stdin()
    except Exception:
        pass
    app.run()
    return app.return_code or 0


def _cmd_dex() -> int:
    comp = _load_companion_state()
    boss = comp.boss
    _print_banner()

    print(
        f"{BOLD}{RED}━━━ ⚔️ BOSS RAID ARENA (Bosses Slain: 💀 {boss.bosses_slain} · Your ATK: {boss.player_atk} · Crit: {boss.player_crit_pct}%) ━━━{RESET}"
    )
    print(
        f"  {boss.spec.icon} {BOLD}{boss.spec.name} · Lv.{boss.level}{RESET} ({boss.spec.title})  "
        f"[{_xp_bar(boss.hp_pct / 100.0, width=18, color=RED)}] "
        f"{BOLD}{boss.hp_current:,} / {boss.hp_max:,} HP{RESET}  "
        f"{DIM}(Bounty: +{boss.spec.coin_reward} 🪙 & +{boss.spec.xp_reward:,} XP){RESET}"
    )
    print(f"  {DIM}Attack from CLI:{RESET} {ORANGE}bswap raid [strikes]{RESET}   (e.g. {ORANGE}bswap raid 3{RESET})\n")

    print(f"{BOLD}{CYAN}━━━ 🧬 8-STAGE CYBER-FORM EVOLUTION TREE (Current: #{comp.stage.stage} {comp.stage.name}) ━━━{RESET}")
    for st in belkins_game.EVOLUTION_LINE:
        is_current = st.stage == comp.stage.stage
        unlocked = comp.level >= st.min_level
        marker = (
            f"{ORANGE}▶ ACTIVE  {RESET}"
            if is_current
            else (f"{GREEN}✓ UNLOCKED{RESET}" if unlocked else f"{DIM}🔒 Lv.{st.min_level:<2}  {RESET}")
        )
        print(
            f"  {marker}  #{st.stage} {BOLD}{st.name:<14}{RESET} "
            f"({CYAN}{st.passive:<22}{RESET} · ATK {st.base_atk:>3}) — {DIM}{st.lore}{RESET}"
        )
    print(f"  {DIM}Morph active Companion:{RESET} {ORANGE}bswap morph <1..8|auto>{RESET}\n")

    print(f"{BOLD}{GOLD}━━━ 🏆 BELKINS HALL OF FAME ({comp.unlocked_badges_count}/{len(comp.badges)} UNLOCKED) ━━━{RESET}")
    for b in comp.badges:
        status = f"{GREEN}✓{RESET}" if b.unlocked else f"{DIM}·{RESET}"
        name_col = f"{BOLD}{b.name:<20}{RESET}" if b.unlocked else f"{DIM}{b.name:<20}{RESET}"
        print(f"  {status} {b.icon}  {name_col} {DIM}{b.description}{RESET}  ({b.progress_text})")
    print()
    return 0


def _cmd_raid(args: list[str]) -> int:
    strikes = 1
    if args and args[0].isdigit():
        strikes = max(1, min(25, int(args[0])))
    for i in range(strikes):
        comp = _load_companion_state()
        _ok, msg = belkins_game.strike_raid_boss(comp)
        print(f"  {BOLD}[Strike {i + 1}/{strikes}]{RESET} {msg}")
    _notify_panel_wake(("game",))
    print()
    _print_banner()
    return 0


def _cmd_morph(args: list[str]) -> int:
    comp = _load_companion_state()
    if not args or args[0].lower() in {"auto", "0", "reset"}:
        ok, msg = belkins_game.select_companion_stage(0, comp.level)
        if ok:
            _notify_panel_wake(("game",))
        print(f"{GREEN}✓ {msg}{RESET}\n")
        _print_banner()
        return 0
    q = args[0].strip().lower()
    st_num = 0
    if q.isdigit():
        st_num = int(q)
    else:
        for s in belkins_game.EVOLUTION_LINE:
            if q in s.slug or q in s.name.lower():
                st_num = s.stage
                break
    ok, msg = belkins_game.select_companion_stage(st_num, comp.level)
    if ok:
        _notify_panel_wake(("game",))
    print(f"{GREEN if ok else RED}{'✓' if ok else '✗'} {msg}{RESET}\n")
    _print_banner()
    return 0 if ok else 1


def _resolve_shop_slug(query: str) -> str | None:
    q = query.strip().lower().replace("-", "_")
    if q.isdigit():
        idx = int(q) - 1
        if 0 <= idx < len(belkins_game.SHOP_CATALOG):
            return belkins_game.SHOP_CATALOG[idx].slug
    aliases = {
        "cell": "context_berry",
        "berry": "context_berry",
        "cool": "context_berry",
        "serum": "rare_candy",
        "candy": "rare_candy",
        "overclock": "rare_candy",
        "visor": "deal_shades",
        "shades": "deal_shades",
        "blade": "plasma_blade",
        "sword": "plasma_blade",
        "crown": "sovereign_crown",
        "core": "shiny_core",
        "prismatic": "shiny_core",
        "shiny": "shiny_core",
        "solar": "solar_pad",
        "emerald": "emerald_pad",
        "nebula": "nebula_pad",
        "halo": "cyber_halo",
        "drone": "mini_drone",
        "arcade": "arcade_skin",
    }
    if q in aliases:
        return aliases[q]
    for spec in belkins_game.SHOP_CATALOG:
        if q == spec.slug or q in spec.slug or q in spec.name.lower():
            return spec.slug
    return None


def _cmd_shop(args: list[str]) -> int:
    comp = _load_companion_state()
    if args:
        sub = args[0].lower()
        target = args[1] if len(args) > 1 and sub in {"buy", "equip", "unequip", "use", "feed", "inject"} else args[0]
        slug = _resolve_shop_slug(target)
        if not slug:
            print(f"{RED}Unknown Belkins Spark Vault relic: {target!r}{RESET}")
            print(f"Available items: {', '.join(it.slug for it in belkins_game.SHOP_CATALOG)}")
            return 1
        ok, msg = belkins_game.toggle_or_buy_shop_item(slug, comp.coins_earned)
        if ok:
            _notify_panel_wake(("game",))
        color = GREEN if ok else RED
        print(f"{color}{'✓' if ok else '✗'} {msg}{RESET}\n")
        comp = _load_companion_state()

    _print_banner()
    print(
        f"{BOLD}{GOLD}━━━ ⚡ BELKINS SPARK VAULT (Wallet: 🪙 {comp.coins_available:,} SparkCoins) ━━━{RESET}"
    )
    print(f"  {DIM}Earn 🪙 from token burn, Trophies (+250/badge), and Boss Raids (`bswap raid`).{RESET}\n")

    for tab_key, tab_title in (
        ("gear", f"{ORANGE}⚔️ RELICS, WEAPONS & LAB SERUMS{RESET}"),
        ("style", f"{PURPLE}🎨 HOLOPADS, BOTS & CONSOLE SKINS{RESET}"),
    ):
        print(f"  {BOLD}{tab_title}")
        for idx, it in enumerate(comp.shop_items, start=1):
            if it.tab != tab_key:
                continue
            if it.slug == "rare_candy":
                tag = f"{GOLD}[INJECT · 🪙 {it.price} (×{it.count})]{RESET}"
            elif it.equipped:
                tag = f"{GREEN}[EQUIPPED ✓]{RESET}"
            elif it.owned:
                tag = f"{ORANGE}[OWNED · equip]{RESET}"
            elif comp.coins_available >= it.price:
                tag = f"{GOLD}[BUY · 🪙 {it.price:>4}]{RESET}"
            else:
                tag = f"{DIM}[🔒 🪙 {it.price:>4}]{RESET}"
            print(
                f"    {BOLD}{idx:>2}.{RESET} {it.icon}  {BOLD}{it.name:<20}{RESET} {tag:<28} "
                f"{DIM}{it.description}{RESET}"
            )
        print()

    print(
        f"  {DIM}Buy / Equip / Inject:{RESET} {ORANGE}bswap buy <number|name>{RESET}  "
        f"(e.g. {ORANGE}bswap buy serum{RESET}, {ORANGE}bswap buy blade{RESET}, {ORANGE}bswap buy core{RESET}, {ORANGE}bswap buy arcade{RESET})"
    )
    print()
    return 0


# ---------------------------------------------------------------------------
# Self-Contained Panel LaunchAgent, Launcher & Runtime Helpers
# ---------------------------------------------------------------------------

_sleep = time.sleep


def _atomic_write_text_mode(path: Path, content: str, mode: int) -> None:
    """Atomically write UTF-8 text to *path* with explicit permissions *mode*."""
    path.parent.mkdir(parents=True, exist_ok=True)
    data = content.encode("utf-8")
    tmp_path: Path | None = None
    try:
        fd, tmp_name = tempfile.mkstemp(
            dir=str(path.parent),
            prefix=f".{path.name}.",
            suffix=".tmp",
        )
        tmp_path = Path(tmp_name)
        try:
            os.fchmod(fd, mode)
        except OSError:
            pass
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink()
            except OSError:
                pass


def _atomic_write_plist(path: Path, payload: Mapping[str, Any], mode: int = 0o600) -> None:
    """Atomically write XML plist *payload* to *path* at mode ``0o600``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        fd, tmp_name = tempfile.mkstemp(
            dir=str(path.parent),
            prefix=f".{path.name}.",
            suffix=".tmp",
        )
        tmp_path = Path(tmp_name)
        try:
            os.fchmod(fd, mode)
        except OSError:
            pass
        with os.fdopen(fd, "wb") as handle:
            plistlib.dump(dict(payload), handle, fmt=plistlib.FMT_XML, sort_keys=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink()
            except OSError:
                pass


def _is_tcc_protected_path(path: Path) -> bool:
    """Return True if *path* lives inside macOS TCC-guarded Desktop/Documents/Downloads."""
    try:
        resolved = path.expanduser().resolve()
        home = Path.home().resolve()
    except OSError:
        resolved = path.expanduser()
        home = Path.home()
    for folder in ("Desktop", "Documents", "Downloads"):
        tcc_root = home / folder
        if resolved == tcc_root or tcc_root in resolved.parents:
            return True
    return False


def _preferred_panel_python(widget_dir: Path) -> str:
    """Choose the best Python interpreter for ``run.sh`` and ``~/.local/bin/bswap``."""
    uv_py = _uv_tool_python()
    if uv_py is not None and uv_py.is_file():
        return str(uv_py)
    local_venv_py = widget_dir / ".venv" / "bin" / "python"
    if local_venv_py.is_file():
        return str(local_venv_py)
    return sys.executable


def _build_run_sh_content(widget_dir: Path, python_bin: str) -> str:
    """Render the self-healing ``run.sh`` launcher matching ``install.sh``."""
    here_q = shlex.quote(str(widget_dir))
    py_q = shlex.quote(str(python_bin))
    here_comment = str(widget_dir).replace("\n", " ")
    return "\n".join(
        [
            "#!/usr/bin/env bash",
            f"# Launch {APP_BRAND} (foreground; Ctrl-C or menu Quit to stop).",
            f"# {APP_BRAND} install: {here_comment}",
            f"WIDGET_DIR={here_q}",
            f"PY={py_q}",
            'if [ ! -x "$PY" ]; then',
            '  UV_BIN=""',
            "  if command -v uv >/dev/null 2>&1; then",
            '    UV_BIN="$(command -v uv)"',
            "  else",
            '    for _cand in "$HOME/.local/bin/uv" "/opt/homebrew/bin/uv" "/usr/local/bin/uv" "$HOME/.cargo/bin/uv"; do',
            '      if [ -x "$_cand" ]; then',
            '        UV_BIN="$_cand"',
            "        break",
            "      fi",
            "    done",
            "  fi",
            '  TOOLS_DIR=""',
            '  if [ -n "$UV_BIN" ]; then',
            '    TOOLS_DIR="$("$UV_BIN" tool dir 2>/dev/null || true)"',
            "  fi",
            '  if [ -z "$TOOLS_DIR" ]; then',
            '    TOOLS_DIR="${UV_TOOL_DIR:-$HOME/.local/share/uv/tools}"',
            "  fi",
            '  if [ -n "$TOOLS_DIR" ] && [ -x "$TOOLS_DIR/claude-swap/bin/python" ]; then',
            '    PY="$TOOLS_DIR/claude-swap/bin/python"',
            '    echo "[run.sh] interpreter moved — re-resolved to $PY" >&2',
            "  else",
            '    echo "[run.sh] FATAL: python not found at $PY (venv removed or moved?). Re-run: $WIDGET_DIR/install.sh" >&2',
            "    exit 1",
            "  fi",
            "fi",
            'cd "$WIDGET_DIR" && exec "$PY" -m cc_usage_widget "$@"',
            "",
        ]
    )


def _build_bswap_launcher_content(widget_dir: Path, python_bin: str) -> str:
    """Render ``~/.local/bin/bswap`` matching ``install.sh`` (safe quoting + ``uv tool dir`` fallback)."""
    here_q = shlex.quote(str(widget_dir))
    py_q = shlex.quote(str(python_bin))
    here_comment = str(widget_dir).replace("\n", " ")
    return "\n".join(
        [
            "#!/usr/bin/env bash",
            f"# {APP_BRAND} CLI launcher (`bswap`).",
            f"# {APP_BRAND} install: {here_comment}",
            "set -euo pipefail",
            f"WIDGET_DIR={here_q}",
            f"PY={py_q}",
            'if [ ! -x "$PY" ]; then',
            '  UV_BIN=""',
            "  if command -v uv >/dev/null 2>&1; then",
            '    UV_BIN="$(command -v uv)"',
            "  else",
            '    for _cand in "$HOME/.local/bin/uv" "/opt/homebrew/bin/uv" "/usr/local/bin/uv" "$HOME/.cargo/bin/uv"; do',
            '      if [ -x "$_cand" ]; then',
            '        UV_BIN="$_cand"',
            "        break",
            "      fi",
            "    done",
            "  fi",
            '  TOOLS_DIR=""',
            '  if [ -n "$UV_BIN" ]; then',
            '    TOOLS_DIR="$("$UV_BIN" tool dir 2>/dev/null || true)"',
            "  fi",
            '  if [ -z "$TOOLS_DIR" ]; then',
            '    TOOLS_DIR="${UV_TOOL_DIR:-$HOME/.local/share/uv/tools}"',
            "  fi",
            '  if [ -n "$TOOLS_DIR" ] && [ -x "$TOOLS_DIR/claude-swap/bin/python" ]; then',
            '    PY="$TOOLS_DIR/claude-swap/bin/python"',
            "  else",
            '    PY="python3"',
            "  fi",
            "fi",
            'export PYTHONSAFEPATH=1',
            'export PYTHONPATH="$WIDGET_DIR${PYTHONPATH:+:$PYTHONPATH}"',
            'exec "$PY" -m cc_usage_widget.bswap_cli "$@"',
            "",
        ]
    )


def _build_belkins_launcher_content() -> str:
    """Render ``~/.local/bin/belkins`` alias launcher matching ``install.sh``."""
    return "\n".join(
        [
            "#!/usr/bin/env bash",
            f"# {APP_BRAND} CLI launcher (`belkins` alias for `bswap`).",
            'exec "$HOME/.local/bin/bswap" "$@"',
            "",
        ]
    )


def _build_panel_plist_dict(
    widget_dir: Path,
    *,
    env_source: Mapping[str, str] | None = None,
    existing: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Construct the canonical ``com.cc-usage-widget`` LaunchAgent dictionary."""
    env_map = os.environ if env_source is None else env_source
    data: dict[str, Any] = {
        "Label": _LAUNCH_AGENT_LABEL,
        "ProgramArguments": [str(widget_dir / "run.sh")],
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},
        "ProcessType": "Interactive",
        "ExitTimeOut": 20,
        "ThrottleInterval": 60,
        "StandardOutPath": str(widget_dir / "logs" / "widget.log"),
        "StandardErrorPath": str(widget_dir / "logs" / "widget.log"),
    }
    forwarded: dict[str, str] = {}
    if isinstance(existing, Mapping) and isinstance(existing.get("EnvironmentVariables"), Mapping):
        for k in _FORWARDED_ENV_KEYS:
            if k in existing["EnvironmentVariables"]:
                forwarded[k] = str(existing["EnvironmentVariables"][k])
    for k in _FORWARDED_ENV_KEYS:
        if k in env_map:
            forwarded[k] = str(env_map[k])
    if forwarded:
        data["EnvironmentVariables"] = forwarded
    return data


def _inspect_panel_plist(
    plist_path: Path,
    widget_dir: Path,
    *,
    tls_cert_standing: bool = False,
) -> dict[str, Any]:
    """Inspect ``com.cc-usage-widget.plist`` for permissions, drift, and TCC/env issues."""
    info: dict[str, Any] = {
        "path": str(plist_path),
        "exists": False,
        "is_symlink": False,
        "mode": None,
        "bad_mode": False,
        "parse_error": False,
        "exit_timeout": None,
        "throttle_interval": None,
        "program_arg": None,
        "dead_program": False,
        "tcc_path": False,
        "missing_forwarded_env": [],
        "tls_missing_ca": False,
        "drifted": False,
        "issues": [],
        "data": None,
    }
    try:
        st = plist_path.lstat()
    except OSError:
        return info
    info["exists"] = True
    if stat.S_ISLNK(st.st_mode):
        info["is_symlink"] = True
        info["issues"].append(f"{plist_path.name} is a symlink (refusing to modify symlinked LaunchAgent)")
        return info
    mode = stat.S_IMODE(st.st_mode)
    info["mode"] = mode
    if mode != 0o600:
        info["bad_mode"] = True
        info["drifted"] = True
        info["issues"].append(
            f"LaunchAgent plist permissions are {oct(mode)} (expected 0o600)"
        )
    try:
        with open(plist_path, "rb") as fh:
            data = plistlib.load(fh)
    except Exception:
        info["parse_error"] = True
        info["drifted"] = True
        info["issues"].append("LaunchAgent plist is malformed / unreadable XML")
        return info
    if not isinstance(data, Mapping):
        info["parse_error"] = True
        info["drifted"] = True
        info["issues"].append("LaunchAgent plist root is not a dictionary")
        return info
    info["data"] = dict(data)

    exit_to = data.get("ExitTimeOut")
    info["exit_timeout"] = exit_to if isinstance(exit_to, int) else None
    if not isinstance(exit_to, int) or exit_to < 20:
        info["drifted"] = True
        info["issues"].append(f"LaunchAgent ExitTimeOut={exit_to!r} (< 20s risks SIGKILL mid-flush)")

    throttle = data.get("ThrottleInterval")
    info["throttle_interval"] = throttle if isinstance(throttle, int) else None
    if not isinstance(throttle, int) or throttle < 60:
        info["drifted"] = True
        info["issues"].append(f"LaunchAgent ThrottleInterval={throttle!r} (< 60s)")

    prog_args = data.get("ProgramArguments")
    prog0 = str(prog_args[0]) if isinstance(prog_args, list) and prog_args else ""
    info["program_arg"] = prog0 or None
    if not prog0 or not Path(prog0).is_file():
        info["dead_program"] = True
        info["drifted"] = True
        info["issues"].append(f"LaunchAgent ProgramArguments target missing: {prog0 or '<unset>'}")
    else:
        if _is_tcc_protected_path(Path(prog0)):
            info["tcc_path"] = True
            info["issues"].append(
                f"LaunchAgent runs from macOS TCC-protected folder ({prog0}) — move install to ~/.claude/cc-usage-widget"
            )

    env_vars = data.get("EnvironmentVariables")
    plist_env = dict(env_vars) if isinstance(env_vars, Mapping) else {}
    missing_env = [
        k for k in _FORWARDED_ENV_KEYS if k in os.environ and plist_env.get(k) != os.environ[k]
    ]
    if missing_env:
        info["missing_forwarded_env"] = missing_env
        info["drifted"] = True
        info["issues"].append(
            f"LaunchAgent missing forwarded environment variable(s): {', '.join(missing_env)}"
        )
    if tls_cert_standing and not any(
        plist_env.get(k) for k in ("SSL_CERT_FILE", "SSL_CERT_DIR", "HTTPS_PROXY", "https_proxy")
    ):
        info["tls_missing_ca"] = True
        info["issues"].append(
            "Standing tls-cert error while LaunchAgent plist has no SSL_CERT_FILE / SSL_CERT_DIR / HTTPS_PROXY forwarded"
        )
    return info


def _inspect_launchers(widget_dir: Path) -> dict[str, Any]:
    """Inspect ``~/.local/bin/{bswap,belkins}`` and ``PATH`` hygiene."""
    bin_dir = _local_bin_dir()
    bswap_bin = bin_dir / "bswap"
    belkins_bin = bin_dir / "belkins"
    stale_bswap = False
    stale_belkins = False
    reasons: list[str] = []

    if bswap_bin.is_file() and not bswap_bin.is_symlink():
        try:
            txt = bswap_bin.read_text(encoding="utf-8", errors="replace")
            if (
                "sys.path.insert" in txt
                or "cc_usage_widget.bswap_cli" not in txt
                or "tool dir" not in txt
                or "PYTHONSAFEPATH=1" not in txt
            ):
                stale_bswap = True
                reasons.append(f"stale {bswap_bin} launcher (missing PYTHONSAFEPATH / PYTHONPATH / uv tool dir fallback)")
        except OSError:
            stale_bswap = True
            reasons.append(f"unreadable {bswap_bin}")
    elif not bswap_bin.exists():
        stale_bswap = True
        reasons.append(f"{bswap_bin} missing")

    if belkins_bin.is_file() and not belkins_bin.is_symlink():
        try:
            txt = belkins_bin.read_text(encoding="utf-8", errors="replace")
            if "bswap" not in txt:
                stale_belkins = True
                reasons.append(f"stale {belkins_bin} alias launcher")
        except OSError:
            stale_belkins = True
            reasons.append(f"unreadable {belkins_bin}")
    elif not belkins_bin.exists():
        stale_belkins = True
        reasons.append(f"{belkins_bin} missing")

    path_entries = [p for p in (os.environ.get("PATH") or "").split(":") if p]
    bin_resolved = str(bin_dir)
    in_path = any(
        os.path.normpath(os.path.expanduser(p)) == os.path.normpath(bin_resolved)
        for p in path_entries
    )
    return {
        "bin_dir": str(bin_dir),
        "bswap_exists": bswap_bin.is_file(),
        "belkins_exists": belkins_bin.is_file(),
        "stale_bswap": stale_bswap,
        "stale_belkins": stale_belkins,
        "in_path": in_path,
        "reasons": reasons,
    }


def _refresh_launchers_and_plist(
    widget_dir: Path,
    *,
    refresh_run_sh: bool = True,
    refresh_cli: bool = True,
    refresh_plist_if_drifted: bool = True,
    create_plist_if_missing: bool = False,
) -> dict[str, bool]:
    """Refresh ``run.sh``, ``~/.local/bin/{bswap,belkins}``, and ``com.cc-usage-widget.plist``."""
    out = {
        "run_sh_updated": False,
        "launchers_updated": False,
        "plist_updated": False,
    }
    py_bin = _preferred_panel_python(widget_dir)

    if refresh_run_sh:
        run_sh = widget_dir / "run.sh"
        desired_run = _build_run_sh_content(widget_dir, py_bin)
        try:
            current_run = run_sh.read_text(encoding="utf-8", errors="replace") if run_sh.is_file() else ""
            if current_run != desired_run or not os.access(run_sh, os.X_OK):
                _atomic_write_text_mode(run_sh, desired_run, 0o755)
                out["run_sh_updated"] = True
        except OSError:
            pass

    logs_dir = widget_dir / "logs"
    if logs_dir.is_dir() and not logs_dir.is_symlink():
        try:
            if stat.S_IMODE(logs_dir.stat().st_mode) & 0o077:
                os.chmod(logs_dir, 0o700)
        except OSError:
            pass

    if refresh_cli:
        bin_dir = _local_bin_dir()
        bswap_bin = bin_dir / "bswap"
        belkins_bin = bin_dir / "belkins"
        desired_bswap = _build_bswap_launcher_content(widget_dir, py_bin)
        desired_belkins = _build_belkins_launcher_content()
        try:
            if not bswap_bin.is_symlink():
                cur_b = bswap_bin.read_text(encoding="utf-8", errors="replace") if bswap_bin.is_file() else ""
                if cur_b != desired_bswap or not os.access(bswap_bin, os.X_OK):
                    _atomic_write_text_mode(bswap_bin, desired_bswap, 0o755)
                    out["launchers_updated"] = True
            if not belkins_bin.is_symlink():
                cur_k = belkins_bin.read_text(encoding="utf-8", errors="replace") if belkins_bin.is_file() else ""
                if cur_k != desired_belkins or not os.access(belkins_bin, os.X_OK):
                    _atomic_write_text_mode(belkins_bin, desired_belkins, 0o755)
                    out["launchers_updated"] = True
        except OSError:
            pass

    if refresh_plist_if_drifted or create_plist_if_missing:
        plist_path = _launch_agents_dir() / f"{_LAUNCH_AGENT_LABEL}.plist"
        plist_info = _inspect_panel_plist(plist_path, widget_dir)
        should_write = False
        if plist_info["is_symlink"]:
            should_write = False
        elif not plist_info["exists"]:
            should_write = bool(create_plist_if_missing)
        elif refresh_plist_if_drifted and (plist_info["drifted"] or plist_info["bad_mode"]):
            should_write = True
        if should_write:
            try:
                logs_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
                try:
                    os.chmod(logs_dir, 0o700)
                except OSError:
                    pass
                new_plist = _build_panel_plist_dict(
                    widget_dir, existing=plist_info.get("data")
                )
                _atomic_write_plist(plist_path, new_plist, mode=0o600)
                out["plist_updated"] = True
            except OSError:
                pass
    return out


def _probe_lock_pid(widget_home: Path | None = None) -> tuple[int | None, bool]:
    """Probe ``widget.lock`` via non-blocking ``flock`` -> ``(live_pid, stale_lock)``.

    Never holds the lock across return; never kills or modifies ``widget.lock``.
    """
    lock_path = (_data_home() if widget_home is None else Path(widget_home)) / "widget.lock"
    open_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(lock_path), open_flags)
    except OSError:
        return None, False
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            return None, False
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno not in (errno.EWOULDBLOCK, errno.EAGAIN):
                return None, False
            os.lseek(fd, 0, os.SEEK_SET)
            raw = os.read(fd, 64).decode("utf-8", errors="ignore").strip()
            tok = raw.splitlines()[0].strip() if raw else ""
            try:
                pid = int(tok)
                return (pid if pid > 1 else None), False
            except ValueError:
                return None, False
        else:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
            return None, True
    except OSError:
        return None, False
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def _read_cached_update_info() -> Any | None:
    """Read cached ``UpdateInfo`` (or mock env) with zero network traffic."""
    try:
        mock_ver = (os.environ.get("BELKINS_MOCK_UPDATE_VERSION") or "").strip()
        if mock_ver:
            return updater.check_for_updates(enabled=True, cache_path=_update_cache_path())
        cache_p = _update_cache_path()
        if cache_p is not None and cache_p.is_file():
            raw = json.loads(cache_p.read_text(encoding="utf-8", errors="replace"))
            if isinstance(raw, Mapping) and raw.get("ok") and raw.get("latest_version"):
                latest = updater.normalize_version(str(raw["latest_version"]))
                cur = updater.normalize_version(WIDGET_VERSION)
                if latest and cur:
                    is_newer = updater.is_newer_version(latest, cur)
                    return SimpleNamespace(
                        update_available=is_newer,
                        latest_version=latest,
                        current_version=cur,
                        release_url=str(raw.get("release_url") or ""),
                    )
    except Exception:
        return None
    return None


def _launchd_domain() -> str:
    return f"gui/{os.getuid()}"


def _launchagent_print(label: str = _LAUNCH_AGENT_LABEL) -> tuple[bool, int | None, str]:
    """Run ``launchctl print gui/<uid>/<label>`` -> ``(loaded, pid, state_text)``."""
    if sys.platform != "darwin" and not os.environ.get("BELKINS_TEST_LAUNCHCTL"):
        return False, None, "non-macOS"
    try:
        proc = subprocess.run(
            ["launchctl", "print", f"{_launchd_domain()}/{label}"],
            capture_output=True,
            text=True,
            timeout=3.0,
        )
    except Exception:
        return False, None, "unavailable"
    if getattr(proc, "returncode", 1) != 0:
        return False, None, "stopped"
    out = str(getattr(proc, "stdout", "") or "")
    pid_m = re.search(r"\bpid\s*=\s*(\d+)", out)
    state_m = re.search(r"\bstate\s*=\s*([A-Za-z0-9_-]+)", out)
    pid = int(pid_m.group(1)) if pid_m else None
    state = state_m.group(1) if state_m else ("running" if pid else "loaded")
    return True, pid, state


def _launchagent_stop(label: str = _LAUNCH_AGENT_LABEL, *, wait_s: float = 4.0) -> tuple[bool, str]:
    """Boot out *label* and wait cleanly for teardown."""
    domain = _launchd_domain()
    try:
        proc = subprocess.run(
            ["launchctl", "bootout", f"{domain}/{label}"],
            capture_output=True,
            text=True,
            timeout=10.0,
        )
    except Exception as exc:
        return False, str(exc)
    deadline = time.monotonic() + max(0.0, wait_s)
    while time.monotonic() < deadline:
        loaded, _pid, _st = _launchagent_print(label)
        if not loaded:
            return True, "stopped"
        _sleep(0.25)
    loaded, _pid, _st = _launchagent_print(label)
    if not loaded:
        return True, "stopped"
    if getattr(proc, "returncode", 1) == 0:
        return True, "bootout sent"
    err = (getattr(proc, "stderr", "") or getattr(proc, "stdout", "") or "").strip()
    return False, err or "still tearing down"


def _launchagent_start(
    plist_path: Path,
    *,
    label: str = _LAUNCH_AGENT_LABEL,
    wait_s: float = 3.0,
) -> tuple[bool, int | None, str]:
    """Bootstrap *plist_path* (with retry), kickstart, and wait briefly for PID."""
    domain = _launchd_domain()
    if not plist_path.is_file():
        return False, None, f"LaunchAgent plist missing at {plist_path}"
    loaded, pid, _st = _launchagent_print(label)
    if not loaded:
        last_err = ""
        for attempt in range(4):
            try:
                proc = subprocess.run(
                    ["launchctl", "bootstrap", domain, str(plist_path)],
                    capture_output=True,
                    text=True,
                    timeout=10.0,
                )
            except Exception as exc:
                last_err = str(exc)
                break
            if getattr(proc, "returncode", 1) == 0:
                loaded = True
                break
            loaded, pid, _st = _launchagent_print(label)
            if loaded:
                break
            last_err = (getattr(proc, "stderr", "") or getattr(proc, "stdout", "") or "").strip()
            if attempt < 3:
                _sleep(0.35)
        if not loaded:
            return False, None, last_err or f"could not bootstrap {plist_path}"

    try:
        subprocess.run(
            ["launchctl", "kickstart", f"{domain}/{label}"],
            capture_output=True,
            text=True,
            timeout=10.0,
        )
    except Exception:
        pass

    deadline = time.monotonic() + max(0.0, wait_s)
    while True:
        loaded, pid, state = _launchagent_print(label)
        if pid is None:
            pid, _stale = _probe_lock_pid()
        if pid is not None or time.monotonic() >= deadline:
            return loaded or (pid is not None), pid, state
        _sleep(0.25)


def _launchagent_reload(
    plist_path: Path,
    *,
    label: str = _LAUNCH_AGENT_LABEL,
) -> tuple[bool, int | None, str]:
    """Full LaunchAgent plist reload: ``bootout`` -> wait teardown -> ``bootstrap`` -> ``kickstart``."""
    loaded, _pid, _st = _launchagent_print(label)
    if loaded:
        _ok, _msg = _launchagent_stop(label, wait_s=4.0)
    return _launchagent_start(plist_path, label=label, wait_s=3.0)


def _probe_panel_runtime(*, allow_launchctl: bool | None = None) -> dict[str, Any]:
    """Gather unified runtime status of ``Belkins Usage Panel`` (never raises)."""
    home = _data_home()
    plist_path = _launch_agents_dir() / f"{_LAUNCH_AGENT_LABEL}.plist"
    plist_info = _inspect_panel_plist(plist_path, WIDGET_DIR)
    lock_pid, lock_stale = _probe_lock_pid(home)

    use_launchctl = (
        allow_launchctl
        if allow_launchctl is not None
        else (os.environ.get("CC_USAGE_WIDGET_NO_REVEAL") != "1" or _allow_home_launcher_ops())
    )
    la_loaded = False
    la_pid: int | None = None
    la_state = "skipped"
    if use_launchctl:
        la_loaded, la_pid, la_state = _launchagent_print(_LAUNCH_AGENT_LABEL)

    pid = la_pid or lock_pid
    running = bool(pid is not None or (la_loaded and la_state in {"running", "active", "loaded"}))
    if running:
        status_word = "running"
    elif la_state in {"skipped", "non-macOS"} and not plist_info["exists"]:
        status_word = "stopped"
    else:
        status_word = "stopped"

    upd_info = _read_cached_update_info()
    upd_avail = bool(getattr(upd_info, "update_available", False)) if upd_info is not None else False
    upd_latest = getattr(upd_info, "latest_version", None) if upd_avail else None

    return {
        "brand": APP_BRAND,
        "label": _LAUNCH_AGENT_LABEL,
        "version": WIDGET_VERSION,
        "runtime_version": updater.normalize_version(_installed_claude_swap_version()),
        "running": running,
        "status": status_word,
        "pid": pid,
        "lock_pid": lock_pid,
        "lock_stale": lock_stale,
        "launchagent_loaded": la_loaded,
        "launchagent_state": la_state,
        "plist_path": str(plist_path),
        "plist_exists": plist_info["exists"],
        "plist_mode": oct(plist_info["mode"]) if plist_info["mode"] is not None else None,
        "plist_drifted": bool(plist_info["drifted"]),
        "plist_issues": list(plist_info["issues"]),
        "update_available": upd_avail,
        "latest_version": upd_latest,
        "fable_guard": _fable_guard_enabled(),
        "log_path": str(_widget_log_path()),
        "widget_home": str(home),
    }


def _bar_help_text() -> str:
    return (
        f"{BOLD}Usage:{RESET} {ORANGE}bswap bar <subcommand>{RESET}  "
        f"{DIM}(aliases: widget, menubar){RESET}\n"
        f"  {ORANGE}status [--json]{RESET}     Live PID, LaunchAgent state, plist 0600 check, version, update & fleet summary\n"
        f"  {ORANGE}on | start{RESET}          Load & start the {APP_BRAND} LaunchAgent\n"
        f"  {ORANGE}off | stop{RESET}          Stop & unload the LaunchAgent cleanly\n"
        f"  {ORANGE}restart{RESET}             Kickstart running panel (falls back to `on` if unloaded)\n"
        f"  {ORANGE}reload{RESET}              Full bootout + wait + bootstrap to apply plist changes\n"
        f"  {ORANGE}refresh{RESET}             Instant <250ms live wake across all panel scopes (no restart)\n"
        f"  {ORANGE}logs [-n 50] [-f]{RESET}   Show or follow {_widget_log_path()}\n"
        f"  {ORANGE}open{RESET}                Build fresh HTML Command Center & open in browser\n"
        f"  {ORANGE}check-update{RESET}        Check GitHub releases for newer {APP_BRAND} & wake panel"
    )


def _cmd_bar(args: list[str]) -> int:
    """Self-contained native controller for ``Belkins Usage Panel`` (zero external ``usagebar`` dependency)."""
    action = args[0].strip().lower() if args else "status"
    rest = args[1:] if args else []

    if action in {"-h", "--help", "help"}:
        print(_bar_help_text())
        return 0

    if action in {"status", "info"}:
        as_json = any(a in {"--json", "-j"} for a in rest)
        rt = _probe_panel_runtime(allow_launchctl=True)
        policy, _ = _read_autoswitch_policy(_backup_dir())
        claude_rows, _sent = _collect_claude_radar_rows()
        codex_rows = _collect_codex_quota_rows()
        active_claude = next((r for r in claude_rows if r.is_active), None)
        active_codex = next((r for r in codex_rows if r.is_active), None)
        agy_snap = None
        try:
            agy_snap = _load_antigravity_snapshot(live=False, respect_disabled=True, probe_gcp=False)
        except Exception:
            agy_snap = None

        summary = {
            **rt,
            "policy": {
                "fable_guard": bool(rt["fable_guard"]),
                "autoswitch_enabled": bool(policy.get("enabled", False)),
                "strategy": str(policy.get("strategy") or "best"),
                "threshold": policy.get("threshold"),
                "weekly_threshold": policy.get("weeklyThreshold"),
            },
            "fleet": {
                "claude_total": len(claude_rows),
                "claude_active": (
                    {"slot": active_claude.slot, "alias": _sanitize_alias(active_claude.alias, vendor=VENDOR_CLAUDE, slot=active_claude.slot)}
                    if active_claude is not None
                    else None
                ),
                "codex_total": len(codex_rows),
                "codex_active": (
                    _sanitize_alias(active_codex.alias, vendor=VENDOR_CODEX, slot=active_codex.slot)
                    if active_codex is not None
                    else None
                ),
                "antigravity_mode": getattr(agy_snap, "probe_mode", "disabled") if agy_snap is not None else "disabled",
            },
        }
        if as_json:
            print(json.dumps(summary, indent=2))
            return 0

        st_color = GREEN if rt["running"] else GOLD
        pid_part = f" (PID {rt['pid']})" if rt["pid"] else ""
        rt_ver = f" · runtime v{rt['runtime_version']}" if rt["runtime_version"] else ""
        upd_txt = (
            f"{GREEN}v{rt['latest_version']} available (`bswap update`){RESET}"
            if rt["update_available"] and rt["latest_version"]
            else f"{DIM}up to date{RESET}"
        )
        fg_txt = f"{GREEN}ON{RESET}" if rt["fable_guard"] else f"{RED}OFF{RESET}"
        plist_txt = (
            f"{GREEN}OK ({rt['plist_mode']}){RESET}"
            if rt["plist_exists"] and not rt["plist_drifted"]
            else (
                f"{GOLD}DRIFTED ({'; '.join(rt['plist_issues'])}){RESET}"
                if rt["plist_exists"]
                else f"{DIM}not installed{RESET}"
            )
        )
        print(f"{BOLD}{ORANGE}━━━ 🖥️  {APP_BRAND.upper()} STATUS ━━━{RESET}")
        print(f"  {BOLD}Panel:{RESET}       {st_color}{rt['status'].upper()}{pid_part}{RESET}  {DIM}│{RESET}  v{rt['version']}{rt_ver}")
        print(f"  {BOLD}LaunchAgent:{RESET} {rt['label']} [{rt['launchagent_state']}]  {DIM}│{RESET}  Plist: {plist_txt}")
        print(f"  {BOLD}Updates:{RESET}     {upd_txt}")
        print(
            f"  {BOLD}Policy:{RESET}      Fable Guard {fg_txt}  {DIM}│{RESET}  "
            f"Strategy: {CYAN}{policy.get('strategy') or 'best'}{RESET} @ {policy.get('threshold', 90):.0f}%"
        )
        c_lbl = (
            f"#{active_claude.slot} {_sanitize_alias(active_claude.alias, vendor=VENDOR_CLAUDE, slot=active_claude.slot)}"
            if active_claude is not None
            else "none"
        )
        x_lbl = (
            _sanitize_alias(active_codex.alias, vendor=VENDOR_CODEX, slot=active_codex.slot)
            if active_codex is not None
            else "none"
        )
        a_lbl = getattr(agy_snap, "probe_mode", "disabled") if agy_snap is not None else "disabled"
        print(
            f"  {BOLD}Fleet:{RESET}       ✦ Claude {c_lbl} ({len(claude_rows)})  {DIM}│{RESET}  "
            f"◈ Codex {x_lbl} ({len(codex_rows)})  {DIM}│{RESET}  ✦ AGY {a_lbl}"
        )
        print(f"  {BOLD}Log:{RESET}         {DIM}{rt['log_path']}{RESET}")
        return 0

    plist_path = _launch_agents_dir() / f"{_LAUNCH_AGENT_LABEL}.plist"
    domain = _launchd_domain()

    if action in {"on", "start"}:
        if not plist_path.is_file():
            _refresh_launchers_and_plist(
                WIDGET_DIR,
                refresh_run_sh=True,
                refresh_cli=False,
                refresh_plist_if_drifted=True,
                create_plist_if_missing=True,
            )
        ok, pid, msg = _launchagent_start(plist_path)
        if ok:
            pid_s = f" (PID {pid})" if pid else ""
            print(f"{GREEN}✓ {APP_BRAND} started{pid_s}.{RESET}")
            return 0
        print(f"{RED}✗ Could not start {APP_BRAND}: {msg}{RESET}", file=sys.stderr)
        return 1

    if action in {"off", "stop"}:
        ok, msg = _launchagent_stop(_LAUNCH_AGENT_LABEL)
        if ok:
            print(f"{GREEN}✓ {APP_BRAND} stopped.{RESET}")
            return 0
        print(f"{RED}✗ Could not stop {APP_BRAND}: {msg}{RESET}", file=sys.stderr)
        return 1

    if action == "restart":
        try:
            res = subprocess.run(
                ["launchctl", "kickstart", "-k", f"{domain}/{_LAUNCH_AGENT_LABEL}"],
                capture_output=True,
                text=True,
                timeout=10.0,
            )
        except Exception as exc:
            res = SimpleNamespace(returncode=1, stderr=str(exc), stdout="")
        if getattr(res, "returncode", 1) == 0:
            print(f"{GREEN}✓ {APP_BRAND} restarted.{RESET}")
            return 0
        # Agent not loaded — fall back cleanly to `on` (bootstrap + kickstart).
        if not plist_path.is_file():
            _refresh_launchers_and_plist(
                WIDGET_DIR,
                refresh_run_sh=True,
                refresh_cli=False,
                refresh_plist_if_drifted=True,
                create_plist_if_missing=True,
            )
        ok, pid, msg = _launchagent_start(plist_path)
        if ok:
            pid_s = f" (PID {pid})" if pid else ""
            print(f"{GREEN}✓ {APP_BRAND} started{pid_s}.{RESET}")
            return 0
        print(f"{RED}✗ Could not restart {APP_BRAND}: {msg}{RESET}", file=sys.stderr)
        return 1

    if action == "reload":
        _refresh_launchers_and_plist(
            WIDGET_DIR,
            refresh_run_sh=True,
            refresh_cli=False,
            refresh_plist_if_drifted=True,
            create_plist_if_missing=True,
        )
        ok, pid, msg = _launchagent_reload(plist_path)
        if ok:
            pid_s = f" (PID {pid})" if pid else ""
            print(f"{GREEN}✓ {APP_BRAND} LaunchAgent reloaded{pid_s}.{RESET}")
            return 0
        print(f"{RED}✗ Could not reload {APP_BRAND}: {msg}{RESET}", file=sys.stderr)
        return 1

    if action in {"refresh", "wake"}:
        # Safe to execute in isolated test dirs and production; guard against signaling
        # the real user's panel only if CC_USAGE_WIDGET_NO_REVEAL=1 AND unisolated home.
        allow_force = (
            _data_home() != Path(WIDGET_HOME)
            or os.environ.get("CC_USAGE_WIDGET_NO_REVEAL") != "1"
            or os.environ.get("BELKINS_FORCE_WAKE") == "1"
        )
        woke = _notify_panel_wake(("all",), force=allow_force)
        if woke:
            print(f"{GREEN}✓ Sent live refresh wake to {APP_BRAND} (<250ms).{RESET}")
        else:
            print(f"{CYAN}· Wrote refresh wake signal (panel not currently running).{RESET}")
        return 0

    if action == "logs":
        lines_n = 50
        follow = False
        idx = 0
        while idx < len(rest):
            tok = rest[idx]
            if tok in {"-f", "--follow"}:
                follow = True
                idx += 1
            elif tok in {"-n", "--lines"}:
                if idx + 1 >= len(rest) or not rest[idx + 1].isdigit():
                    print(f"{RED}✗ {tok} requires a positive integer.{RESET}", file=sys.stderr)
                    return 2
                lines_n = max(1, min(10_000, int(rest[idx + 1])))
                idx += 2
            elif tok.startswith("-n") and tok[2:].isdigit():
                lines_n = max(1, min(10_000, int(tok[2:])))
                idx += 1
            elif tok.isdigit():
                lines_n = max(1, min(10_000, int(tok)))
                idx += 1
            else:
                print(f"{RED}✗ Unknown option for `bswap bar logs`: {tok!r}{RESET}", file=sys.stderr)
                return 2
        log_path = _widget_log_path()
        if not log_path.is_file():
            print(f"{GOLD}No panel log file found yet at {log_path}.{RESET}", file=sys.stderr)
            return 1
        if follow:
            return subprocess.run(["tail", "-n", str(lines_n), "-f", str(log_path)]).returncode
        try:
            content = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
            for ln in content[-lines_n:]:
                print(ln)
            return 0
        except OSError as exc:
            print(f"{RED}✗ Could not read {log_path}: {exc}{RESET}", file=sys.stderr)
            return 1

    if action in {"open", "dashboard"}:
        return _cmd_dashboard(rest)

    if action in {"check-update", "check_update", "updates"}:
        cache_p = _update_cache_path()
        try:
            info = updater.check_for_updates(force=True, enabled=True, cache_path=cache_p)
        except Exception as exc:
            print(f"{RED}✗ Update check failed: {exc}{RESET}", file=sys.stderr)
            return 1
        allow_force = (
            _data_home() != Path(WIDGET_HOME)
            or os.environ.get("CC_USAGE_WIDGET_NO_REVEAL") != "1"
            or os.environ.get("BELKINS_FORCE_WAKE") == "1"
        )
        _notify_panel_wake(("update",), force=allow_force)
        if getattr(info, "update_available", False) and getattr(info, "latest_version", None):
            print(
                f"{GREEN}⬆ Update available: {APP_BRAND} v{info.latest_version} "
                f"(current v{WIDGET_VERSION}) — run `bswap update`.{RESET}"
            )
        elif getattr(info, "ok", False):
            print(f"{GREEN}✓ {APP_BRAND} v{WIDGET_VERSION} is up to date.{RESET}")
        else:
            err = getattr(info, "error", None) or "offline or unreachable"
            print(f"{GOLD}! Could not check for updates ({err}).{RESET}")
        return 0

    print(
        f"{RED}✗ Unknown `bswap bar` subcommand: {action!r}{RESET}\n{_bar_help_text()}",
        file=sys.stderr,
    )
    return 2


def _cmd_dashboard(args: list[str] | None = None) -> int:
    """Regenerate fresh ``Belkins Usage Panel — Command Center`` HTML on-the-fly and open it."""
    argv = list(args or ())
    no_open = False
    out_path: Path | None = None
    idx = 0
    while idx < len(argv):
        tok = argv[idx]
        if tok in {"-h", "--help", "help"}:
            print(
                f"{BOLD}Usage:{RESET} {ORANGE}bswap dashboard [--no-open] [--path <file>]{RESET}\n"
                f"  {DIM}Regenerates fresh {APP_BRAND} Command Center HTML from local stores before opening.{RESET}"
            )
            return 0
        if tok in {"--no-open", "--build-only", "-n"}:
            no_open = True
            idx += 1
        elif tok in {"--path", "--out", "-o"}:
            if idx + 1 >= len(argv):
                print(f"{RED}✗ {tok} requires a file path.{RESET}", file=sys.stderr)
                return 2
            out_path = Path(argv[idx + 1]).expanduser()
            idx += 2
        elif tok.startswith("--path="):
            out_path = Path(tok.split("=", 1)[1]).expanduser()
            idx += 1
        else:
            print(
                f"{RED}✗ Unknown option for `bswap dashboard`: {tok!r}. "
                f"Usage: bswap dashboard [--no-open] [--path <file>]{RESET}",
                file=sys.stderr,
            )
            return 2

    from . import dashboard as dash_mod
    from . import history as history_mod

    home = _data_home()
    target = out_path if out_path is not None else (home / "dashboard.html")
    now_ts = _now_ts()

    rollups_path = home / "rollups.json"
    rollups = DailyRollupStore(path=rollups_path, keep_days=30)
    if rollups_path.is_file():
        try:
            rollups.load()
        except Exception:
            pass

    hist_path = history_mod.history_path_for(rollups_path)
    hist = history_mod.open_history(hist_path) if hist_path.is_file() else None

    claude_rows, sentinels = _collect_claude_radar_rows()
    codex_rows = _collect_codex_quota_rows(now=now_ts)
    fable_guard = _fable_guard_enabled()
    radar = None
    try:
        radar = _build_fleet_reset_radar(
            claude_rows,
            codex_rows,
            account_notes=sentinels,
            now=now_ts,
            fable_guard=fable_guard,
        )
    except Exception:
        radar = None
    agy_snap = None
    try:
        agy_snap = _load_antigravity_snapshot(live=False, respect_disabled=True, probe_gcp=False)
    except Exception:
        agy_snap = None

    sub_usd = 0.0
    try:
        sub_usd = float(_widget_settings_store().get("monthly_subscription_usd", 0) or 0)
    except Exception:
        sub_usd = 0.0

    dash_sessions: tuple[Any, ...] = ()
    ownership_rereads: int | None = None
    try:
        from . import fleet as _fleet_mod

        active_slot = next((r.slot for r in claude_rows if r.is_active), None)
        try:
            fleet_snap = _fleet_mod.collect(backup_dir=_backup_dir(), active_slot=active_slot)
            dash_sessions = tuple(getattr(fleet_snap, "sessions", ()) or ())
        except Exception:
            dash_sessions = ()
        cross_fn = getattr(_fleet_mod, "count_session_crossings", None)
        if callable(cross_fn):
            cross_res = cross_fn()
            # A scan that read no transcript returns zeros: not counted, so the section says
            # unknown rather than 0 (same rule as bswap roi and the panel, wave 4b join).
            if isinstance(cross_res, Mapping) and int(cross_res.get("files_scanned", 0) or 0) > 0:
                ownership_rereads = int(cross_res.get("account_choice_events", 0) or 0) + int(
                    cross_res.get("thinking_dropped_events", 0) or 0
                )
    except Exception:
        ownership_rereads = None

    try:
        written = dash_mod.build_dashboard(
            hist,
            rollups,
            codex_rows,
            claude_rows,
            now=now_ts,
            pricing=DEFAULT_PRICING,
            path=target,
            monthly_subscription_usd=sub_usd,
            account_notes=sentinels,
            fable_guard=fable_guard,
            reset_radar=radar,
            antigravity=agy_snap,
            sessions=dash_sessions,
            ownership_rereads=ownership_rereads,
        )
    except Exception as exc:
        print(f"{RED}✗ Could not build {APP_BRAND} Command Center: {exc}{RESET}", file=sys.stderr)
        return 1

    if no_open:
        print(f"{GREEN}✓ Generated {APP_BRAND} — Command Center:{RESET} {written}")
        return 0

    if os.environ.get("CC_USAGE_WIDGET_NO_REVEAL") != "1":
        subprocess.run(["open", str(written)], check=False)
    print(f"{GREEN}✓ Opened {APP_BRAND} — Command Center:{RESET} {written}")
    return 0


def _codex_help_text() -> str:
    return (
        f"{BOLD}Usage:{RESET} {ORANGE}bswap codex <subcommand>{RESET}  "
        f"{DIM}({APP_BRAND} Codex Fleet Manager){RESET}\n"
        f"  {ORANGE}list | status{RESET}           List tracked Codex accounts & credential status\n"
        f"  {ORANGE}switch <alias|id|slot>{RESET}  Switch active ~/.codex/auth.json atomically\n"
        f"  {ORANGE}login [alias|id]{RESET}        Launch browser Codex login & auto-adopt (alias: `add`)\n"
        f"    {DIM}--no-open / --terminal  Write 0700 .command script only, or launch in Terminal.app{RESET}\n"
        f"  {ORANGE}adopt [--replace]{RESET}       Adopt pending codex-accounts/new-*/auth.json logins\n"
        f"  {ORANGE}enable <alias|id>{RESET}       Enable a tracked Codex account\n"
        f"  {ORANGE}disable <alias|id>{RESET}      Disable a tracked Codex account\n"
        f"  {ORANGE}alias <old> <new>{RESET}       Rename a tracked Codex account's alias\n"
        f"  {ORANGE}best [--json]{RESET}           Print healthiest Codex CODEX_HOME for rotation\n"
        f"  {ORANGE}probe <alias|id>{RESET}        Run a live Codex usage probe for one account\n"
        f"  {ORANGE}probe-refresh <a|id>{RESET}    Force OAuth refresh + live Codex usage probe\n"
        f"  {ORANGE}link [--unlink]{RESET}         Link/unlink Codex account homes"
    )


def _cmd_codex(args: list[str]) -> int:
    """First-class Codex account manager with branded help, login, enable/disable, alias & live wake."""
    from . import codex_accounts as cx_mod
    from . import codex_login as cx_login

    if args and args[0].strip().lower() in {"-h", "--help", "help"}:
        print(_codex_help_text())
        return 0

    accounts_dir = _codex_accounts_dir()
    registry_path = _codex_registry_path()
    snapshots_path = _codex_snapshots_path()
    auth_path = _codex_auth_path()
    settings_path = _data_home() / "settings.json"

    if not args or args[0].strip().lower() == "status":
        args = ["list", *args[1:]]

    sub = args[0].strip().lower()
    rest = args[1:]

    if sub == "switch":
        if not rest:
            print(f"{RED}Usage: bswap codex switch <alias|account-id|slot>{RESET}", file=sys.stderr)
            return 2
        target = rest[0].strip().lower()
        registry = cx_mod.Registry(registry_path)
        entries = registry.entries()
        match = None
        for idx, entry in enumerate(entries):
            slot_str = str(idx + 1)
            neg_slot = f"-{idx + 1}"
            if (
                entry.alias.lower() == target
                or entry.account_id.lower() == target
                or entry.account_id.lower().startswith(target)
                or target in {slot_str, neg_slot}
            ):
                match = entry
                break
        if match is None:
            print(f"{RED}✗ No tracked Codex account matching {rest[0]!r}{RESET}", file=sys.stderr)
            return 1
        ok, msg = cx_mod.safe_switch_codex_auth(
            match.account_id,
            accounts_dir=accounts_dir,
            auth_path=auth_path,
        )
        if not ok:
            print(f"{RED}✗ Failed to switch Codex account: {msg}{RESET}", file=sys.stderr)
            return 1
        _notify_panel_wake(("codex",))
        label = _sanitize_alias(match.alias, vendor=VENDOR_CODEX, slot=-1, account_id=match.account_id)
        print(f"{GREEN}✓ Switched active Codex account to {BOLD}{label}{RESET}{GREEN} ({match.account_id[:8]}){RESET}")
        return 0

    if sub in {"enable", "disable"}:
        if not rest or rest[0] in {"-h", "--help"}:
            print(f"{RED}Usage: bswap codex {sub} <alias|account-id>{RESET}", file=sys.stderr)
            return 2
        ok, msg = cx_mod.set_codex_enabled(
            rest[0],
            sub == "enable",
            registry_path=registry_path,
        )
        if not ok:
            print(f"{RED}✗ {msg}{RESET}", file=sys.stderr)
            return 1
        _notify_panel_wake(("codex",))
        print(f"{GREEN}✓ {msg}{RESET}")
        return 0

    if sub == "alias":
        if len(rest) < 2 or any(a in {"-h", "--help"} for a in rest):
            print(f"{RED}Usage: bswap codex alias <old-alias|account-id> <new-alias>{RESET}", file=sys.stderr)
            return 2
        ok, msg = cx_mod.rename_codex_alias(
            rest[0],
            rest[1],
            registry_path=registry_path,
        )
        if not ok:
            print(f"{RED}✗ {msg}{RESET}", file=sys.stderr)
            return 1
        _notify_panel_wake(("codex",))
        print(f"{GREEN}✓ {msg}{RESET}")
        return 0

    if sub in {"login", "add"}:
        if any(a in {"-h", "--help"} for a in rest):
            print(f"{BOLD}Usage:{RESET} {ORANGE}bswap codex {sub} [alias|account-id] [--no-open] [--terminal]{RESET}")
            return 0
        no_open = "--no-open" in rest
        use_terminal = "--terminal" in rest
        positional = [a for a in rest if not a.startswith("-")]
        codex_bin = cx_login.resolve_codex_binary()
        if not codex_bin:
            print(
                f"{RED}✗ Codex CLI binary not found (checked PATH, /usr/local/bin, /opt/homebrew/bin, ChatGPT.app).{RESET}",
                file=sys.stderr,
            )
            return 1
        target_account_id: str | None = None
        if positional:
            q = positional[0].strip().lower()
            entries = cx_mod.Registry(registry_path).entries()
            for entry in entries:
                if (
                    entry.alias.lower() == q
                    or entry.account_id.lower() == q
                    or entry.account_id.lower().startswith(q)
                ):
                    target_account_id = entry.account_id
                    break
        script = cx_login.write_login_command(
            accounts_dir,
            python=_preferred_panel_python(WIDGET_DIR),
            codex=codex_bin,
            account_id=target_account_id,
            registry_path=registry_path,
        )
        if no_open or os.environ.get("CC_USAGE_WIDGET_NO_REVEAL") == "1":
            print(f"{GREEN}✓ Prepared Codex login script:{RESET} {script}")
            return 0
        if use_terminal:
            res = subprocess.run(["open", "-a", "Terminal", str(script)], check=False)
            if res.returncode == 0:
                print(f"{GREEN}✓ Opened Terminal for Codex login:{RESET} {script}")
            return res.returncode
        res = subprocess.run(["bash", str(script)], check=False)
        if res.returncode == 0:
            _notify_panel_wake(("codex",))
        return res.returncode

    if sub == "adopt":
        if "--replace" in rest:
            rc = cx_login.main(
                ["adopt", "--replace"],
                accounts_dir=accounts_dir,
                registry_path=registry_path,
            )
        else:
            rc = cx_mod.main(
                ["adopt"],
                accounts_dir=accounts_dir,
                registry_path=registry_path,
                auth_path=auth_path,
                snapshots_path=snapshots_path,
                settings_path=settings_path,
            )
        if rc == 0:
            _notify_panel_wake(("codex",))
        return rc

    if sub in {"list", "best", "link", "probe", "probe-refresh"}:
        rc = cx_mod.main(
            [sub, *rest],
            accounts_dir=accounts_dir,
            registry_path=registry_path,
            auth_path=auth_path,
            snapshots_path=snapshots_path,
            settings_path=settings_path,
        )
        if rc == 0 and sub in {"probe", "probe-refresh", "link"}:
            _notify_panel_wake(("codex",))
        return rc

    print(
        f"{RED}✗ Unknown `bswap codex` subcommand: {sub!r}{RESET}\n{_codex_help_text()}",
        file=sys.stderr,
    )
    return 2


REPO_GIT_URL = "https://github.com/Belkins/belkins-usage-bar.git"
REPO_TARBALL_URL = "https://github.com/Belkins/belkins-usage-bar/archive/refs/heads/main.tar.gz"
_UPGRADE_VER_ARROW_RE = re.compile(
    r"v?(\d+\.\d+(?:\.\d+)*)\s*(?:->|→)\s*v?(\d+\.\d+(?:\.\d+)*)"
)
_TARBALL_SYNC_ITEMS: tuple[str, ...] = (
    "cc_usage_widget",
    "tests",
    # The agent gate (SPEC-CAPACITY 16.2) runs from the install's tools/: an install upgraded
    # from the archive must get it, and every later fix to it, like the package itself.
    "tools",
    "install.sh",
    "uninstall.sh",
    "package.sh",
    "README.md",
    "CHANGELOG.md",
    "CONTRIBUTING.md",
    "LICENSE",
    "docs",
)


def _uv_tool_python() -> Path | None:
    """Return the ``claude-swap`` uv tool venv Python interpreter if present."""
    uv_tool_dir_env = (os.environ.get("UV_TOOL_DIR") or "").strip()
    candidates: list[Path] = []
    if uv_tool_dir_env:
        candidates.append(Path(uv_tool_dir_env).expanduser() / "claude-swap" / "bin" / "python")
    candidates.append(Path.home() / ".local" / "share" / "uv" / "tools" / "claude-swap" / "bin" / "python")
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    uv_bin = _resolve_tool_bin("uv")
    if uv_bin:
        try:
            res = spawn_run([uv_bin, "tool", "dir"], timeout=3.0, text=True)
            if getattr(res, "returncode", 1) == 0:
                tdir = str(getattr(res, "stdout", "") or "").strip()
                if tdir:
                    cand = Path(tdir).expanduser() / "claude-swap" / "bin" / "python"
                    if cand.is_file():
                        return cand
        except Exception:
            pass
    cswap_bin = _find_cswap()
    if cswap_bin is not None:
        try:
            resolved = cswap_bin.resolve()
            py = resolved.parent / "python"
            if py.is_file() and ("uv" in str(resolved).lower()):
                return py
        except OSError:
            pass
    return None


def _detect_runtime_installer(
    *,
    cswap_bin: Path | None = None,
    uv_py: Path | None = None,
) -> tuple[str, list[str]] | None:
    """Detect whether the underlying runtime was installed via ``uv`` or ``pipx`` (launchd-PATH safe)."""
    uv_bin = _resolve_tool_bin("uv")
    pipx_bin = _resolve_tool_bin("pipx")
    cswap_str = ""
    if cswap_bin is not None:
        try:
            cswap_str = str(cswap_bin.resolve()) if cswap_bin.exists() else str(cswap_bin)
        except OSError:
            cswap_str = str(cswap_bin)
    pkg_str = ""
    mod = sys.modules.get("claude_swap")
    if mod is not None:
        pkg_str = str(getattr(mod, "__file__", "") or "")
    cswap_low = cswap_str.lower()
    pkg_low = pkg_str.lower()

    if "pipx" in cswap_low and pipx_bin:
        return ("pipx", [pipx_bin, "upgrade", "claude-swap"])
    if ("uv/tools" in cswap_low or "uv\\tools" in cswap_low or uv_py is not None) and uv_bin:
        return ("uv", [uv_bin, "tool", "upgrade", "claude-swap"])
    if "pipx" in pkg_low and pipx_bin:
        return ("pipx", [pipx_bin, "upgrade", "claude-swap"])
    if ("uv/tools" in pkg_low or "uv\\tools" in pkg_low) and uv_bin:
        return ("uv", [uv_bin, "tool", "upgrade", "claude-swap"])
    if cswap_bin is not None or _installed_claude_swap_version() is not None:
        if uv_bin:
            return ("uv", [uv_bin, "tool", "upgrade", "claude-swap"])
        if pipx_bin:
            return ("pipx", [pipx_bin, "upgrade", "claude-swap"])
    return None


def _runtime_version_on_disk(
    *,
    cswap_bin: Path | None = None,
    uv_py: Path | None = None,
) -> str | None:
    """Query the installed runtime version from a fresh child process (reflects upgrades)."""
    if uv_py is not None:
        try:
            res = spawn_run(
                [
                    str(uv_py),
                    "-c",
                    "import importlib.metadata as m; print(m.version('claude-swap'))",
                ],
                timeout=5.0,
                text=True,
            )
            if getattr(res, "returncode", 1) == 0:
                ver = updater.normalize_version(str(getattr(res, "stdout", "") or "").strip())
                if ver:
                    return ver
        except Exception:
            pass
    if cswap_bin is not None:
        try:
            res = spawn_run([str(cswap_bin), "--version"], timeout=5.0, text=True)
            if getattr(res, "returncode", 1) == 0:
                out = f"{getattr(res, 'stdout', '') or ''} {getattr(res, 'stderr', '') or ''}"
                m = re.search(r"\b(\d+\.\d+(?:\.\d+)*)\b", out)
                if m:
                    return updater.normalize_version(m.group(1))
        except Exception:
            pass
    return None


def _upgrade_runtime_engine() -> None:
    """Step 2 of ``bswap update``: upgrade underlying runtime engine & verify ``rumps`` + ``AppKit``."""
    cswap_bin = _find_cswap()
    uv_py = _uv_tool_python()
    before_ver = updater.normalize_version(_installed_claude_swap_version())
    installer = _detect_runtime_installer(cswap_bin=cswap_bin, uv_py=uv_py)
    if installer is None:
        if cswap_bin is None and before_ver is None:
            print(f"  {DIM}· Runtime engine not installed (optional){RESET}")
        else:
            print(f"  {GOLD}! Runtime engine upgrade skipped (neither uv nor pipx found){RESET}")
        return

    method, upgrade_cmd = installer
    try:
        proc = spawn_run(upgrade_cmd, timeout=120.0, text=True)
    except Exception as exc:
        print(f"  {GOLD}! Runtime engine upgrade skipped ({type(exc).__name__}){RESET}")
        return

    if getattr(proc, "returncode", 1) != 0:
        err_snip = str(getattr(proc, "stderr", "") or getattr(proc, "stdout", "") or "").strip().splitlines()
        reason = sanitize_cswap_output(err_snip[-1], is_json=False) if err_snip else "command failed"
        print(f"  {GOLD}! Runtime engine upgrade skipped ({reason}){RESET}")
        return

    uv_py_after = _uv_tool_python() or uv_py
    after_ver = _runtime_version_on_disk(cswap_bin=cswap_bin, uv_py=uv_py_after)
    out_blob = f"{getattr(proc, 'stdout', '') or ''}\n{getattr(proc, 'stderr', '') or ''}"
    arrow_m = _UPGRADE_VER_ARROW_RE.search(out_blob)
    if arrow_m and (after_ver is None or (before_ver and after_ver == before_ver)):
        arrow_before = updater.normalize_version(arrow_m.group(1))
        arrow_after = updater.normalize_version(arrow_m.group(2))
        if not before_ver and arrow_before:
            before_ver = arrow_before
        if arrow_after:
            after_ver = arrow_after

    if before_ver and after_ver and before_ver != after_ver:
        print(f"  {GREEN}✓ Runtime engine upgraded: v{before_ver} -> v{after_ver}{RESET}")
    elif after_ver:
        print(f"  {GREEN}✓ Runtime engine already up to date (v{after_ver}){RESET}")
    elif before_ver:
        print(f"  {GREEN}✓ Runtime engine already up to date (v{before_ver}){RESET}")
    else:
        print(f"  {GREEN}✓ Runtime engine upgraded & up to date{RESET}")

    # Verify menu-bar runtime dependencies (`rumps` and `AppKit`) still import inside the uv tool venv.
    if method == "uv" and uv_py_after is not None:
        rumps_ok = False
        try:
            chk = spawn_run([str(uv_py_after), "-c", "import rumps, AppKit"], timeout=10.0, text=True)
            rumps_ok = getattr(chk, "returncode", 1) == 0
        except Exception:
            rumps_ok = False

        if rumps_ok:
            print(f"  {GREEN}✓ Verified menu-bar runtime dependencies (rumps) & AppKit{RESET}")
            return

        repaired = False
        uv_bin = _resolve_tool_bin("uv")
        if uv_bin:
            try:
                inst = spawn_run(
                    [uv_bin, "pip", "install", "--quiet", "--python", str(uv_py_after), "rumps"],
                    timeout=60.0,
                    text=True,
                )
                if getattr(inst, "returncode", 1) == 0:
                    rechk = spawn_run(
                        [str(uv_py_after), "-c", "import rumps, AppKit"], timeout=10.0, text=True
                    )
                    repaired = getattr(rechk, "returncode", 1) == 0
            except Exception:
                repaired = False

        if repaired:
            print(f"  {GREEN}✓ Restored menu-bar runtime dependency (rumps) in uv tool venv{RESET}")
        elif sys.platform == "darwin" and (WIDGET_DIR / "install.sh").is_file():
            try:
                reinst = spawn_run(["bash", str(WIDGET_DIR / "install.sh")], timeout=120.0, text=True)
                if getattr(reinst, "returncode", 1) == 0:
                    print(f"  {GREEN}✓ Re-synced menu-bar runtime via install.sh{RESET}")
                    return
            except Exception:
                pass
            print(
                f"  {GOLD}! Menu-bar dependency `rumps`/AppKit missing in uv tool venv — "
                f"run `{WIDGET_DIR / 'install.sh'}` to repair.{RESET}"
            )
        else:
            print(
                f"  {GOLD}! Menu-bar dependency `rumps`/AppKit missing in uv tool venv — "
                f"re-run `install.sh` to repair.{RESET}"
            )


def _clear_panel_update_cache() -> None:
    """Clear Belkins Usage Panel update-check cache after a successful update."""
    try:
        cache_p = _update_cache_path()
        if cache_p is not None:
            updater.clear_update_cache(cache_p)
        else:
            updater.clear_update_cache()
    except TypeError:
        try:
            updater.clear_update_cache()
        except Exception:
            pass
    except Exception:
        pass


def _cmd_update(args: list[str]) -> int:
    """Pull latest Belkins Usage Panel, upgrade runtime engine, refresh launchers/plist, and restart."""
    if any(a in {"-h", "--help"} for a in args):
        print(
            f"{BOLD}Usage:{RESET} {ORANGE}bswap update [--force] [--no-runtime]{RESET}  "
            f"{DIM}(aliases: upgrade, self-update){RESET}\n"
            f"  {DIM}--force / -f         Reset git checkout or download release tarball if diverged{RESET}\n"
            f"  {DIM}--no-runtime         Skip automatic runtime engine upgrade (--skip-engine){RESET}"
        )
        return 0

    force = "--force" in args or "-f" in args
    skip_runtime = "--no-runtime" in args or "--skip-engine" in args
    print(f"{BOLD}{ORANGE}⚡ Updating {APP_BRAND} & Cyber-Forge...{RESET}")
    git_dir = WIDGET_DIR / ".git"
    updated_ok = False

    # Step 1: Pull latest Belkins/belkins-usage-bar (with explicit timeouts)
    git_bin = _resolve_tool_bin("git")
    if git_dir.exists() and git_bin:
        try:
            remotes = subprocess.run(
                [git_bin, "-C", str(WIDGET_DIR), "remote"],
                capture_output=True,
                text=True,
                timeout=30.0,
            )
            remote_names = set((remotes.stdout or "").split())
            if "origin" not in remote_names:
                subprocess.run(
                    [git_bin, "-C", str(WIDGET_DIR), "remote", "add", "origin", REPO_GIT_URL],
                    check=False,
                    timeout=30.0,
                )

            fetch = subprocess.run(
                [git_bin, "-C", str(WIDGET_DIR), "fetch", "origin", "main"],
                capture_output=True,
                text=True,
                timeout=60.0,
            )
            if fetch.returncode == 0:
                if force:
                    pull = subprocess.run(
                        [git_bin, "-C", str(WIDGET_DIR), "reset", "--hard", "origin/main"],
                        capture_output=True,
                        text=True,
                        timeout=60.0,
                    )
                else:
                    pull = subprocess.run(
                        [git_bin, "-C", str(WIDGET_DIR), "pull", "--ff-only", "origin", "main"],
                        capture_output=True,
                        text=True,
                        timeout=60.0,
                    )
                    if pull.returncode != 0:
                        print(
                            f"  {GOLD}! Local git checkout has diverged or has uncommitted changes; "
                            f"skipping destructive reset (re-run with `bswap update --force` to overwrite).{RESET}"
                        )
                        return 1
                if pull.returncode == 0:
                    updated_ok = True
                    rev = subprocess.run(
                        [git_bin, "-C", str(WIDGET_DIR), "rev-parse", "--short", "HEAD"],
                        capture_output=True,
                        text=True,
                        timeout=30.0,
                    )
                    sha = (rev.stdout or "").strip()
                    print(f"  {GREEN}✓ Pulled latest {APP_BRAND} ({sha}){RESET}")
            elif not force:
                print(
                    f"  {RED}✗ Could not fetch from git remote `origin` "
                    f"(pass `--force` to download release tarball instead).{RESET}",
                    file=sys.stderr,
                )
                return 1
        except subprocess.TimeoutExpired:
            if not force:
                print(
                    f"  {RED}✗ Git update timed out (pass `--force` to download release archive instead).{RESET}",
                    file=sys.stderr,
                )
                return 1

    if not updated_ok:
        print(f"  {DIM}Fetching latest release archive from GitHub...{RESET}")
        with tempfile.TemporaryDirectory() as tmpdir:
            tar_path = Path(tmpdir) / "belkins-usage-bar.tar.gz"
            try:
                dl = subprocess.run(
                    ["curl", "-fsSL", REPO_TARBALL_URL, "-o", str(tar_path)],
                    capture_output=True,
                    text=True,
                    timeout=60.0,
                )
            except subprocess.TimeoutExpired:
                print(f"{RED}✗ Timed out downloading update from {REPO_TARBALL_URL}{RESET}", file=sys.stderr)
                return 1
            if dl.returncode != 0:
                print(f"{RED}✗ Could not download update from {REPO_TARBALL_URL}{RESET}", file=sys.stderr)
                return 1
            try:
                ex = subprocess.run(
                    ["tar", "-xzf", str(tar_path), "-C", tmpdir],
                    capture_output=True,
                    text=True,
                    timeout=60.0,
                )
            except subprocess.TimeoutExpired:
                print(f"{RED}✗ Timed out unpacking update archive.{RESET}", file=sys.stderr)
                return 1
            if ex.returncode != 0:
                print(f"{RED}✗ Failed to unpack update archive.{RESET}", file=sys.stderr)
                return 1
            extracted_dirs = [p for p in Path(tmpdir).iterdir() if p.is_dir()]
            if not extracted_dirs:
                print(f"{RED}✗ Archive was empty.{RESET}", file=sys.stderr)
                return 1
            src_root = extracted_dirs[0]
            for rel in _TARBALL_SYNC_ITEMS:
                s = src_root / rel
                d = WIDGET_DIR / rel
                if s.is_dir():
                    shutil.copytree(s, d, dirs_exist_ok=True)
                elif s.is_file():
                    shutil.copy2(s, d)
            updated_ok = True
            print(f"  {GREEN}✓ Synced latest {APP_BRAND} files from GitHub main archive{RESET}")

    # Step 2: Upgrade underlying claude-swap runtime automatically (unless skipped)
    if skip_runtime:
        print(f"  {DIM}· Skipped runtime engine upgrade (--no-runtime){RESET}")
    else:
        _upgrade_runtime_engine()

    # Step 3: Byte-compile package, refresh launchers/plist, enforce optimal policy, clear cache & reload
    try:
        subprocess.run(
            [sys.executable, "-m", "compileall", "-q", str(WIDGET_DIR / "cc_usage_widget")],
            check=False,
            timeout=60.0,
        )
    except Exception:
        pass

    _ensure_optimal_autoswitch_policy(_backup_dir())
    print(f"  {GREEN}✓ Preserved-Thinking Guard active (proactive 88% buffer · 90s busy-turn hold cap){RESET}")

    plist_updated = False
    if _allow_home_launcher_ops():
        refreshed = _refresh_launchers_and_plist(
            WIDGET_DIR,
            refresh_run_sh=True,
            refresh_cli=True,
            refresh_plist_if_drifted=True,
            create_plist_if_missing=False,
        )
        if refreshed["run_sh_updated"] or refreshed["launchers_updated"]:
            print(f"  {GREEN}✓ Refreshed run.sh & ~/.local/bin/{{bswap,belkins}} launchers{RESET}")
        plist_updated = bool(refreshed["plist_updated"])
        if plist_updated:
            print(f"  {GREEN}✓ Updated LaunchAgent plist (0600) — performing full reload{RESET}")

    _clear_panel_update_cache()

    plist_path = _launch_agents_dir() / f"{_LAUNCH_AGENT_LABEL}.plist"
    if plist_updated:
        reloaded, _pid, _msg = _launchagent_reload(plist_path)
        if reloaded:
            print(f"  {GREEN}✓ {APP_BRAND} updated & live in your macOS menu bar!{RESET}")
        else:
            print(f"  {GOLD}! Updated files & plist; run `bswap bar reload` to restart the menu bar.{RESET}")
        return 0

    uid = str(os.getuid())
    try:
        res = subprocess.run(
            ["launchctl", "kickstart", "-k", f"gui/{uid}/{_LAUNCH_AGENT_LABEL}"],
            capture_output=True,
            text=True,
            timeout=15.0,
        )
    except Exception:
        res = SimpleNamespace(returncode=1)
    if getattr(res, "returncode", 1) == 0:
        print(f"  {GREEN}✓ {APP_BRAND} updated & live in your macOS menu bar!{RESET}")
    else:
        print(f"  {GOLD}! Updated files; run `bswap bar restart` to reload the menu bar.{RESET}")
    return 0


_SAFE_REASON_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")


_LOCAL_SETTINGS_FILENAME = "settings.local.json"


def _backup_dir() -> Path:
    try:
        from claude_swap import paths

        return Path(paths.get_backup_root())
    except Exception:
        return Path.home() / ".claude-swap-backup"


def _loads_settings_json(text: str) -> Any:
    """Parse a claude-swap settings file; treat 0-byte/whitespace-only files as ``{}`` (#494)."""
    return json.loads(text.strip() or "{}")


def _cswap_settings_paths(backup_dir: Path) -> tuple[Path, Path, Path]:
    """Return ``(base_path, local_path, write_path)`` honoring ``settings.local.json`` (#494)."""
    base_path = backup_dir / "settings.json"
    local_name = _LOCAL_SETTINGS_FILENAME
    write_path: Path | None = None
    if not ("claude_swap" in sys.modules and sys.modules["claude_swap"] is None) and not (
        "claude_swap.settings" in sys.modules and sys.modules["claude_swap.settings"] is None
    ):
        try:
            import importlib

            settings_mod = importlib.import_module("claude_swap.settings")
            sp = getattr(settings_mod, "settings_path", None)
            if callable(sp):
                base_path = Path(sp(backup_dir))
            raw_local_name = getattr(settings_mod, "LOCAL_SETTINGS_FILENAME", None)
            if isinstance(raw_local_name, str) and raw_local_name.strip():
                local_name = raw_local_name.strip()
            swp = getattr(settings_mod, "settings_write_path", None)
            if callable(swp):
                write_path = Path(swp(backup_dir))
        except Exception:
            pass
    local_path = base_path.with_name(local_name)
    if write_path is None:
        write_path = local_path if os.path.lexists(local_path) else base_path
    return base_path, local_path, write_path


def _overlay_settings_dicts(base: Mapping[str, Any], local: Mapping[str, Any]) -> dict[str, Any]:
    """Overlay *local* over *base* one level under each section (matching claude-swap #494)."""
    out = dict(base)
    for key, value in local.items():
        old = out.get(key)
        if isinstance(value, Mapping) and isinstance(old, Mapping):
            out[key] = {**old, **value}
        else:
            out[key] = value
    return out


def _find_corrupt_cswap_settings_paths(backup_dir: Path) -> list[Path]:
    """Return any ``settings.json`` / ``settings.local.json`` paths that fail JSON parsing."""
    base_path, local_path, _write_path = _cswap_settings_paths(backup_dir)
    corrupt: list[Path] = []
    for candidate in (base_path, local_path):
        if not candidate.is_file():
            continue
        try:
            parsed = _loads_settings_json(candidate.read_text(encoding="utf-8"))
            if not isinstance(parsed, Mapping):
                corrupt.append(candidate)
        except Exception:
            corrupt.append(candidate)
    return corrupt


def _read_effective_cswap_settings(backup_dir: Path) -> tuple[dict[str, Any], Path, bool, bool]:
    """Read merged ``settings.json`` + ``settings.local.json`` -> ``(merged, path, exists, parse_error)``."""
    base_path, local_path, write_path = _cswap_settings_paths(backup_dir)
    merged: dict[str, Any] = {}
    file_exists = False
    parse_error = False
    for idx, candidate in enumerate((base_path, local_path)):
        if not candidate.is_file():
            continue
        file_exists = True
        try:
            parsed = _loads_settings_json(candidate.read_text(encoding="utf-8"))
        except Exception:
            parse_error = True
            continue
        if not isinstance(parsed, Mapping):
            parse_error = True
            continue
        if idx == 0:
            merged = dict(parsed)
        else:
            merged = _overlay_settings_dicts(merged, parsed)
    return merged, write_path, file_exists, parse_error


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    """Atomically write JSON to *path*, enforcing owner-only permissions (0o600)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        mode = (stat.S_IMODE(path.stat().st_mode) & 0o700) | 0o600
    except OSError:
        mode = 0o600
    data = json.dumps(payload, indent=2, sort_keys=True).encode("utf-8") + b"\n"
    tmp_path: Path | None = None
    try:
        fd, tmp_name = tempfile.mkstemp(
            dir=str(path.parent),
            prefix=f".{path.name}.",
            suffix=".tmp",
        )
        tmp_path = Path(tmp_name)
        try:
            os.fchmod(fd, mode)
        except OSError:
            pass
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink()
            except OSError:
                pass


def _widget_settings_store():
    """Return a loaded SettingsStore pointing at ``_data_home() / 'settings.json'`` without seeding disk."""
    from .state import SettingsStore

    store = SettingsStore(path=_data_home() / "settings.json")
    store.load(seed_missing=False)
    return store


def _fable_guard_enabled() -> bool:
    """Return whether ``belkins_fable_guard`` is enabled in widget settings (default True)."""
    try:
        return bool(_widget_settings_store().get("belkins_fable_guard", True))
    except Exception:
        return True


def _claude_config_path(src: Any = None) -> Path:
    """Resolve ``~/.claude.json`` (or a test/switcher-configured Claude config path)."""
    try:
        backend = getattr(src, "_backend", None)
        switcher = getattr(backend, "switcher", None)
        getter = getattr(switcher, "_get_claude_config_path", None)
        if callable(getter):
            return Path(getter())
    except Exception:
        pass
    return Path.home() / ".claude.json"


def _read_stale_credit_reason(cfg_path: Path) -> tuple[bool, str]:
    """Check whether *cfg_path* carries a stale ``cachedExtraUsageDisabledReason`` key.

    Never reads, prints, or returns credentials or any other key from the file.
    """
    if not cfg_path.is_file():
        return False, ""
    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    except Exception:
        return False, ""
    if not isinstance(raw, Mapping) or "cachedExtraUsageDisabledReason" not in raw:
        return False, ""
    val = raw.get("cachedExtraUsageDisabledReason")
    if isinstance(val, str) and _SAFE_REASON_RE.match(val.strip()):
        return True, val.strip()
    return True, "<set>"


def _clear_credit_cache_file(cfg_path: Path) -> bool:
    """Clear stale ``cachedExtraUsageDisabledReason`` from *cfg_path* atomically."""
    try:
        from . import accounts

        clear_fn = getattr(accounts, "_clear_stale_credit_cache", None)
        if callable(clear_fn):
            return bool(clear_fn(SimpleNamespace(_get_claude_config_path=lambda: cfg_path)))
    except Exception:
        pass
    if not cfg_path.is_file():
        return False
    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or "cachedExtraUsageDisabledReason" not in raw:
            return False
        raw.pop("cachedExtraUsageDisabledReason", None)
        _atomic_write_json(cfg_path, raw)
        return True
    except Exception:
        return False


def _safe_float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    f = float(value)
    return f if math.isfinite(f) else None


def _ensure_optimal_autoswitch_policy(backup_dir: Path) -> bool:
    """Ensure claude-swap's effective settings (``settings.json`` + ``settings.local.json``)
    watch all per-model limits (`model='all'`, e.g. Fable) with an 88% weekly/Fable buffer,
    30s poll interval, and 120s cooldown so multi-agent Fable runs rotate proactively before
    hitting 100% or tripping usage-credits latches. Writes via ``settings_write_path``."""
    merged, write_path, _exists, _read_err = _read_effective_cswap_settings(backup_dir)
    try:
        write_raw = (
            _loads_settings_json(write_path.read_text(encoding="utf-8"))
            if write_path.is_file()
            else {}
        )
    except Exception:
        return False
    if not isinstance(write_raw, dict):
        return False
    write_auto_raw = write_raw.get("autoswitch")
    if write_auto_raw is not None and not isinstance(write_auto_raw, Mapping):
        return False

    eff_auto_raw = merged.get("autoswitch")
    if eff_auto_raw is not None and not isinstance(eff_auto_raw, Mapping):
        return False
    eff_auto = dict(eff_auto_raw or {})
    write_auto = dict(write_auto_raw or {})
    changed = False

    mdl = eff_auto.get("model")
    if "model" not in eff_auto or mdl is None or (isinstance(mdl, str) and not mdl.strip()):
        write_auto["model"] = "all"
        changed = True

    wt = _safe_float(eff_auto.get("weeklyThreshold"))
    if wt is None or wt >= 92.0:
        write_auto["weeklyThreshold"] = 88.0
        changed = True

    hy = _safe_float(eff_auto.get("hysteresisPct"))
    if hy is None or hy < 10.0:
        write_auto["hysteresisPct"] = 10.0
        changed = True

    cd = _safe_float(eff_auto.get("cooldownSeconds"))
    if cd is None or cd >= 300.0:
        write_auto["cooldownSeconds"] = 120.0
        changed = True

    iv = _safe_float(eff_auto.get("intervalSeconds"))
    if iv is None or iv > 30.0:
        write_auto["intervalSeconds"] = 30.0
        changed = True

    if changed:
        write_raw["autoswitch"] = write_auto
        write_raw.setdefault("schemaVersion", 1)
        try:
            from claude_swap.settings import atomic_write_json

            atomic_write_json(write_path, write_raw)
            return True
        except Exception:
            try:
                _atomic_write_json(write_path, write_raw)
                return True
            except Exception:
                return False
    return False


def _fable_pct_and_reset(row: AccountRow) -> tuple[float | None, str | None]:
    """Return ``(fable_used_pct, fable_reset_label)`` for *row* (:func:`needs.fable_pct_and_reset`,
    the one spelling the panel's needs-you answer reads too)."""
    from . import needs

    return needs.fable_pct_and_reset(row)


def _format_reset_countdown(reset_label: str | None, *, now: float | None = None) -> str:
    """Format a human-readable reset countdown alongside the raw reset clock."""
    if not reset_label:
        return "—"
    hours: float | None = None
    try:
        from . import accounts

        helper = getattr(accounts, "_hours_until_reset_label", None)
        if callable(helper):
            moment = dt.datetime.now().timestamp() if now is None else float(now)
            hours = helper(reset_label, moment)
    except Exception:
        hours = None
    if hours is None or not math.isfinite(hours) or hours <= 0:
        return str(reset_label)
    total_min = max(1, int(round(hours * 60.0)))
    days, rem_min = divmod(total_min, 24 * 60)
    hrs, mins = divmod(rem_min, 60)
    if days > 0:
        cd = f"in {days}d {hrs}h"
    elif hrs > 0:
        cd = f"in {hrs}h {mins}m" if mins else f"in {hrs}h"
    else:
        cd = f"in {mins}m"
    if str(reset_label).strip().startswith("20") and "T" in str(reset_label):
        return cd
    return f"{cd} ({reset_label})"


def _resume_command(
    cwd: str,
    session_id: str,
    *,
    owner_slot: int | str | None = None,
) -> str:
    """Build a shell-safe, ready-to-paste Claude Code session recovery command."""
    sid = str(session_id or "").strip()
    cwd_clean = str(cwd or "").strip()
    slot_str = str(owner_slot).strip() if owner_slot is not None else ""
    if slot_str:
        if sid:
            resume_part = f"bswap claude {shlex.quote(slot_str)} -- --resume {shlex.quote(sid)}"
        else:
            resume_part = f"bswap claude {shlex.quote(slot_str)} -- --resume"
    else:
        resume_part = f"claude --resume {shlex.quote(sid)}" if sid else "claude --resume"
    if cwd_clean:
        return f"cd {shlex.quote(cwd_clean)} && {resume_part}"
    return resume_part


def _resolved_shims_dir() -> Path:
    """Resolve the active CLI shims directory (honoring test overrides and ``CC_USAGE_WIDGET_HOME``)."""
    if SHIMS_DIR != _INSTALL_DIR / "shims":
        return SHIMS_DIR
    if WIDGET_DIR != _INSTALL_DIR:
        return WIDGET_DIR / "shims"
    env_home = (os.environ.get("CC_USAGE_WIDGET_HOME") or "").strip()
    if env_home:
        return Path(env_home).expanduser() / "shims"
    return SHIMS_DIR


def _shim_status() -> dict[str, Any]:
    shims_dir = _resolved_shims_dir()
    claude_shim = shims_dir / "claude"
    codex_shim = shims_dir / "codex"
    c_ok = claude_shim.is_file()
    x_ok = codex_shim.is_file()
    in_path = str(shims_dir) in (os.environ.get("PATH") or "").split(":")
    return {
        "claude_installed": c_ok,
        "codex_installed": x_ok,
        "installed": c_ok and x_ok,
        "in_path": in_path,
        "shims_dir": shims_dir,
    }


def _check_launchagent_status() -> tuple[str, str]:
    """Check macOS LaunchAgent ``com.cc-usage-widget`` liveness (graceful off-macOS and in tests)."""
    if sys.platform != "darwin" and not os.environ.get("BELKINS_TEST_LAUNCHCTL"):
        return "skipped", "non-macOS platform"
    if not _allow_home_launcher_ops():
        return "skipped", "test/headless mode (CC_USAGE_WIDGET_NO_REVEAL=1)"
    if not shutil.which("launchctl") and not os.environ.get("BELKINS_TEST_LAUNCHCTL"):
        return "unavailable", "launchctl not found"
    loaded, pid, state_txt = _launchagent_print(_LAUNCH_AGENT_LABEL)
    if loaded:
        if pid is not None:
            return "running", f"{state_txt} (PID {pid})"
        return "running", state_txt
    plist = _launch_agents_dir() / f"{_LAUNCH_AGENT_LABEL}.plist"
    if plist.is_file():
        return "stopped", "plist present but agent not running — run `bswap bar restart`"
    return "stopped", "not loaded — run `install.sh` or `bswap bar on`"


def _read_autoswitch_policy(
    backup_dir: Path, src: Any = None
) -> tuple[dict[str, Any], list[str]]:
    """Inspect live ``claude-swap`` autoswitch policy (with ``settings.local.json`` overlay) and return ``(summary, warnings)``."""
    merged, s_path, file_exists, parse_error = _read_effective_cswap_settings(backup_dir)
    raw_auto: dict[str, Any] = {}
    if isinstance(merged.get("autoswitch"), Mapping):
        raw_auto = dict(merged["autoswitch"])

    enabled: bool
    if isinstance(raw_auto.get("enabled"), bool):
        enabled = bool(raw_auto["enabled"])
    elif isinstance(raw_auto.get("enabled"), (int, float)):
        enabled = bool(raw_auto["enabled"])
    else:
        en_fn = getattr(src, "autoswitch_enabled", None)
        try:
            src_enabled = bool(en_fn()) if callable(en_fn) else False
        except Exception:
            src_enabled = False
        try:
            widget_enabled = bool(_widget_settings_store().get("autoswitch_enabled", False))
        except Exception:
            widget_enabled = False
        enabled = src_enabled or widget_enabled

    threshold = _safe_float(raw_auto.get("threshold"))
    eff_threshold = 90.0 if threshold is None else threshold
    weekly_raw = _safe_float(raw_auto.get("weeklyThreshold"))
    model_raw = raw_auto.get("model")
    model_str = str(model_raw).strip() if isinstance(model_raw, str) else ""
    interval_raw = _safe_float(raw_auto.get("intervalSeconds"))
    eff_interval = 60.0 if interval_raw is None else interval_raw
    cooldown_raw = _safe_float(raw_auto.get("cooldownSeconds"))
    eff_cooldown = 300.0 if cooldown_raw is None else cooldown_raw
    hysteresis_raw = _safe_float(raw_auto.get("hysteresisPct"))
    eff_hysteresis = 10.0 if hysteresis_raw is None else hysteresis_raw
    strategy = str(raw_auto.get("strategy") or "best")

    warnings: list[str] = []
    if parse_error:
        corrupt_paths = _find_corrupt_cswap_settings_paths(backup_dir)
        if corrupt_paths:
            for cp in corrupt_paths:
                warnings.append(f"claude-swap {cp.name} at {cp} is unreadable/corrupt")
        else:
            warnings.append(f"claude-swap {s_path.name} at {s_path} is unreadable/corrupt")
    if not enabled:
        warnings.append("autoswitch.enabled is OFF — automatic Fable rotation is paused")
    if not model_str:
        warnings.append("autoswitch.model is unset — Fable/Opus/Sonnet weekly limits are NOT watched (recommend 'all')")
    if weekly_raw is None:
        warnings.append("autoswitch.weeklyThreshold is unset — recommend 88% for multi-tab Fable buffer")
    elif weekly_raw >= 92.0:
        warnings.append(
            f"autoswitch.weeklyThreshold={weekly_raw:.0f}% >= 92% — leaves too little buffer for Fable bursts (recommend 88%)"
        )
    if cooldown_raw is None or eff_cooldown >= 300.0:
        warnings.append(
            f"autoswitch.cooldownSeconds={eff_cooldown:.0f}s >= 300s — slows failover under heavy burn (recommend 120s)"
        )
    if interval_raw is None or eff_interval > 30.0:
        warnings.append(
            f"autoswitch.intervalSeconds={eff_interval:.0f}s > 30s — polls too slowly under rapid Fable burn (recommend 30s)"
        )
    if eff_hysteresis < 10.0:
        warnings.append(
            f"autoswitch.hysteresisPct={eff_hysteresis:.0f}% < 10% — risks ping-pong switching (recommend >= 10%)"
        )
    if eff_threshold >= 95.0:
        warnings.append(
            f"autoswitch.threshold={eff_threshold:.0f}% >= 95% — minimal 5h margin before wall"
        )

    summary = {
        "path": str(s_path),
        "file_exists": file_exists,
        "enabled": enabled,
        "threshold": eff_threshold,
        "weeklyThreshold": weekly_raw,
        "model": model_str or None,
        "intervalSeconds": eff_interval,
        "cooldownSeconds": eff_cooldown,
        "hysteresisPct": eff_hysteresis,
        "strategy": strategy,
    }
    return summary, warnings


def _classify_fable_slot(
    row: AccountRow,
    sentinels: Mapping[int, str],
    *,
    fable_guard: bool = True,
    weekly_threshold: float = 88.0,
) -> tuple[str, str, str]:
    """Classify a Claude slot for the Fable capability table.

    Returns ``(status_label, ansi_color, detail_text)``.
    """
    from . import accounts

    fable_pct, fable_reset = _fable_pct_and_reset(row)
    now_ts = _now_ts()
    reset_txt = _format_reset_countdown(fable_reset, now=now_ts)
    sentinel_note = sentinels.get(row.slot) or row.attention_note or ""

    if row.disabled:
        extra = f" · {sentinel_note}" if sentinel_note else ""
        if fable_pct is not None:
            free_pct = max(0.0, 100.0 - fable_pct)
            return "DISABLED", DIM, f"Fable {free_pct:.0f}% free · resets {reset_txt}{extra}"
        return "DISABLED", DIM, f"excluded from rotation{extra}"

    if sentinel_note or not row.switchable:
        reason = sentinel_note or "missing credentials/backup"
        return "RE-LOGIN NEEDED", RED, reason

    if accounts.row_lacks_fable_quota(row):
        sd_free = max(0.0, 100.0 - float(row.seven_day_pct)) if row.seven_day_pct is not None else None
        sd_str = f"7d {sd_free:.0f}% free" if sd_free is not None else "7d —"
        plan = row.plan_type or "non-Fable"
        if fable_guard:
            return (
                "NO FABLE (Team/Pro — skipped by Fable Guard)",
                GOLD,
                f"{plan} · {sd_str} · resets {_format_reset_countdown(row.seven_day_resets_at, now=now_ts)}",
            )
        return (
            "NO FABLE (Team/Pro — Fable Guard OFF!)",
            RED,
            f"{plan} · {sd_str} · risk of usage-credits latch!",
        )

    fh = float(row.five_hour_pct or 0.0)
    sd = float(row.seven_day_pct or 0.0)
    if fable_pct is not None:
        free_pct = max(0.0, 100.0 - fable_pct)
        detail = f"Fable {free_pct:.0f}% free (5h {fh:.0f}% · 7d {sd:.0f}%) · resets {reset_txt}"
        if fable_pct >= weekly_threshold or fh >= 90.0 or sd >= weekly_threshold:
            return "FABLE LOW/CAPPED", RED if fable_pct >= 99.0 or fh >= 99.0 else GOLD, detail
        return "FABLE READY", GREEN, detail

    # Unknown/minimal row (plan_type is None and no scoped_windows reported yet)
    if row.seven_day_pct is None and row.five_hour_pct is None:
        return "FABLE READY", CYAN, "awaiting first usage poll"
    sd_free = max(0.0, 100.0 - sd)
    detail = f"7d {sd_free:.0f}% free (5h {fh:.0f}%) · resets {reset_txt}"
    if fh >= 90.0 or sd >= weekly_threshold:
        return "FABLE LOW/CAPPED", GOLD, detail
    return "FABLE READY", GREEN, detail


def _slot_is_healthy_for_session(
    row: AccountRow | None,
    sentinels: Mapping[int, str],
    *,
    max_5h: float = 90.0,
    max_7d: float = 95.0,
    fleet_rows: Iterable[AccountRow] | None = None,
    fable_guard: bool | None = None,
    ignore_scoped: bool = False,
) -> bool:
    if row is None or row.disabled or not row.switchable:
        return False
    if bool(getattr(row, "plan_expired", False)):
        return False
    if row.attention_note or row.slot in sentinels:
        return False
    from . import accounts

    guard_on = _fable_guard_enabled() if fable_guard is None else bool(fable_guard)
    if guard_on:
        if accounts.row_lacks_fable_quota(row) and fleet_rows is not None:
            if accounts.fleet_has_fable_accounts(fleet_rows, sentinels=sentinels):
                return False
    fh = 0.0 if accounts._row_window_expired(row, "five_hour") else float(row.five_hour_pct or 0.0)
    wk = 0.0 if accounts._row_window_expired(row, "seven_day") else float(row.seven_day_pct or 0.0)
    scoped_max = (
        0.0
        if ignore_scoped
        else max(
            (
                float(pct)
                for name, pct in (row.scoped_windows or ())
                if pct is not None and not accounts._row_window_expired(row, name)
            ),
            default=0.0,
        )
    )
    return fh < max_5h and max(wk, scoped_max) < max_7d


def _cmd_fable_guard(args: list[str]) -> int:
    """Inspect or toggle ``belkins_fable_guard`` in widget settings and display seat classification."""
    from . import accounts

    action = (args[0].strip().lower() if args else "status")
    settings_path = _data_home() / "settings.json"
    store = _widget_settings_store()

    if action in {"on", "enable", "true", "1"}:
        store.set("belkins_fable_guard", True)
        if not settings_path.is_file():
            store.save(force=True)
        _notify_panel_wake(("settings", "accounts"))
        print(f"{GREEN}✓ Fable Guard ENABLED{RESET} {DIM}(non-Fable Team/Pro seats skipped during auto-switch, bswap best & bswap claude){RESET}")
    elif action in {"off", "disable", "false", "0"}:
        store.set("belkins_fable_guard", False)
        if not settings_path.is_file():
            store.save(force=True)
        _notify_panel_wake(("settings", "accounts"))
        print(f"{GOLD}! Fable Guard DISABLED{RESET} {DIM}(all healthy seats eligible, including non-Fable Team/Pro seats){RESET}")
    elif action not in {"status", "show", "check"}:
        print(f"{RED}Usage: bswap fable-guard [on|off|status]{RESET}", file=sys.stderr)
        return 2

    enabled = bool(store.get("belkins_fable_guard", True))
    row_list: list[AccountRow] = []
    sentinels: dict[int, str] = {}
    guard_status: dict[str, Any] | None = None
    burn_eta: float | None = None
    burn_rate: float | None = None
    try:
        src = accounts.create_account_source()
        src.refresh(force=False)
        row_list = [r for r in src.rows() if r.slot >= 0 and r.vendor == VENDOR_CLAUDE]
        sentinels = src.sentinels() if callable(getattr(src, "sentinels", None)) else {}
        gs_fn = getattr(src, "fable_guard_status", None)
        if callable(gs_fn):
            raw_gs = gs_fn()
            if isinstance(raw_gs, Mapping):
                guard_status = dict(raw_gs)
        eta_fn = getattr(src, "fable_burn_eta_minutes", None)
        if callable(eta_fn):
            burn_eta = _safe_float(eta_fn())
        rate_fn = getattr(src, "fable_burn_rate_pct_per_min", None)
        if callable(rate_fn):
            burn_rate = _safe_float(rate_fn())
        if guard_status:
            if burn_eta is None:
                burn_eta = _safe_float(guard_status.get("active_eta_min"))
            if burn_rate is None:
                burn_rate = _safe_float(guard_status.get("active_burn_pct_per_min"))
    except Exception:
        row_list = []

    state_badge = f"{GREEN}ON (PROTECTED){RESET}" if enabled else f"{GOLD}OFF{RESET}"
    print(f"\n  {BOLD}{ORANGE}🛡️  BELKINS FABLE GUARD:{RESET} {state_badge}")
    if burn_rate is not None and burn_rate > 0:
        eta_txt = f" (~{burn_eta:.0f}m to wall)" if burn_eta is not None and burn_eta > 0 else ""
        print(f"  {CYAN}⚡ Active Fable burn rate:{RESET} {burn_rate:.2f}%/min{eta_txt}")

    fable_rows = [r for r in row_list if accounts.row_has_fable_quota(r)]
    excluded_rows = [r for r in row_list if accounts.row_lacks_fable_quota(r)]
    other_rows = [r for r in row_list if r not in fable_rows and r not in excluded_rows]

    if not row_list:
        print(f"  {DIM}No live Claude accounts loaded (claude-swap unavailable or pool empty).{RESET}")
    else:
        print(f"\n  {BOLD}{GREEN}Protected Fable Seats ({len(fable_rows)}):{RESET}")
        if fable_rows:
            for r in fable_rows:
                f_pct, f_reset = _fable_pct_and_reset(r)
                free_s = f"{max(0.0, 100.0 - f_pct):.0f}% free" if f_pct is not None else "—"
                mark = f"{GREEN}●{RESET}" if r.is_active else " "
                flags = []
                if r.disabled:
                    flags.append("DISABLED")
                if r.slot in sentinels or r.attention_note:
                    flags.append("RE-LOGIN NEEDED")
                flag_txt = f"  {RED}[{', '.join(flags)}]{RESET}" if flags else ""
                plan = r.plan_type or "claude_max"
                print(
                    f"   {mark} #{r.slot:<2} {BOLD}{r.alias:<18}{RESET} ({plan})  "
                    f"Fable {free_s:<10} · resets {_format_reset_countdown(f_reset)}{flag_txt}"
                )
        else:
            print(f"    {DIM}(none detected — Fable Guard falls back cleanly to standard seats){RESET}")

        print(f"\n  {BOLD}{GOLD}Excluded Non-Fable Seats ({len(excluded_rows)}):{RESET}")
        if excluded_rows:
            fleet_has_fable = accounts.fleet_has_fable_accounts(row_list, sentinels=sentinels)
            for r in excluded_rows:
                mark = f"{GOLD}●{RESET}" if r.is_active else " "
                plan = r.plan_type or "non-Fable"
                sd_free = f"7d {max(0.0, 100.0 - r.seven_day_pct):.0f}% free" if r.seven_day_pct is not None else "7d —"
                if enabled and fleet_has_fable:
                    note = f"{GOLD}skipped by Fable Guard{RESET}"
                elif not enabled:
                    note = f"{RED}NOT skipped (Fable Guard OFF){RESET}"
                else:
                    note = f"{DIM}eligible (no healthy Fable seats in fleet){RESET}"
                print(f"   {mark} #{r.slot:<2} {BOLD}{r.alias:<18}{RESET} ({plan} · {sd_free})  → {note}")
        else:
            print(f"    {DIM}(none — every seat in your pool has Fable quota){RESET}")

        if other_rows:
            print(f"\n  {BOLD}{DIM}Unclassified / Awaiting Usage ({len(other_rows)}):{RESET}")
            for r in other_rows:
                print(f"     #{r.slot:<2} {r.alias:<18} ({r.plan_type or 'unknown plan'})")

    print(
        f"\n  {DIM}Toggle:{RESET} {ORANGE}bswap fable-guard on{RESET}  {DIM}│{RESET}  {ORANGE}bswap fable-guard off{RESET}\n"
    )
    return 0


KNOWN_AUTOSWITCH_STRATEGIES: tuple[str, ...] = (
    "best",
    "weekly-first",
    "consume-first",
    "priority-consume-first",
)

_PRIORITY_MIN = 0
_PRIORITY_MAX = 1000
_SEMVER_RE = re.compile(r"^\s*v?(\d+)\.(\d+)(?:\.(\d+))?")


def _parse_semver(version: str | None) -> tuple[int, int, int] | None:
    """Parse leading ``major.minor[.patch]`` tuple from a version string."""
    if not isinstance(version, str) or not version.strip():
        return None
    m = _SEMVER_RE.match(version)
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3) or 0))


def _installed_claude_swap_version() -> str | None:
    """Return the installed ``claude-swap`` version string, or ``None`` if unavailable."""
    if "claude_swap" in sys.modules and sys.modules["claude_swap"] is None:
        return None
    try:
        import claude_swap as _cswap_pkg

        ver = getattr(_cswap_pkg, "__version__", None)
        if isinstance(ver, str) and ver.strip():
            return ver.strip()
    except Exception:
        pass
    if os.environ.get("CC_USAGE_WIDGET_NO_REVEAL") == "1":
        return None
    cswap_bin = _find_cswap()
    if cswap_bin is None:
        return None
    try:
        res = spawn_run([str(cswap_bin), "--version"], timeout=2.0, text=True)
        if getattr(res, "returncode", 1) == 0:
            out = str(getattr(res, "stdout", "") or "") + " " + str(getattr(res, "stderr", "") or "")
            m = re.search(r"\b(\d+\.\d+(?:\.\d+)*)\b", out)
            if m:
                return m.group(1)
    except Exception:
        pass
    return None


def _is_cswap_below_120(version: str | None) -> bool:
    """Return True when *version* parses cleanly and is older than ``1.2.0``."""
    parsed = _parse_semver(version)
    return parsed is not None and parsed < (1, 2, 0)


def _is_cswap_below_130(version: str | None) -> bool:
    """Return True when *version* parses cleanly and is older than ``1.3.0``."""
    parsed = _parse_semver(version)
    return parsed is not None and parsed < (1, 3, 0)


def _supported_autoswitch_strategies() -> tuple[str, ...]:
    """Discover autoswitch strategies supported by the locally installed backend."""
    cswap_masked = "claude_swap" in sys.modules and sys.modules["claude_swap"] is None
    cswap_settings_importable = False
    if not cswap_masked:
        try:
            import importlib

            importlib.import_module("claude_swap.settings")
            cswap_settings_importable = True
        except Exception:
            cswap_settings_importable = False

    try:
        from . import accounts as _accounts_mod

        fn = getattr(_accounts_mod, "supported_autoswitch_strategies", None)
        if callable(fn):
            is_monkeypatched = getattr(fn, "__module__", "") != _accounts_mod.__name__
            if cswap_settings_importable or is_monkeypatched:
                res = fn()
                if isinstance(res, Iterable) and not isinstance(res, (str, bytes)):
                    items = tuple(str(x).strip().lower() for x in res if str(x).strip())
                    if items:
                        return items
    except Exception:
        pass

    if cswap_settings_importable:
        try:
            import importlib

            _cswap_settings = importlib.import_module("claude_swap.settings")

            raw_strats = getattr(_cswap_settings, "AUTOSWITCH_STRATEGIES", None)
            if isinstance(raw_strats, Iterable) and not isinstance(raw_strats, (str, bytes)):
                items = tuple(str(x).strip().lower() for x in raw_strats if str(x).strip())
                if items:
                    return items
            specs = getattr(_cswap_settings, "SETTING_SPECS", None)
            if isinstance(specs, Mapping):
                spec = specs.get("autoswitch.strategy")
                choices = getattr(spec, "choices", None)
                if isinstance(choices, Iterable) and not isinstance(choices, (str, bytes)):
                    items = tuple(str(x).strip().lower() for x in choices if str(x).strip())
                    if items:
                        return items
        except Exception:
            pass

    return KNOWN_AUTOSWITCH_STRATEGIES


def _read_sequence_json(backup_dir: Path) -> dict[str, Any]:
    """Read ``<backup_dir>/sequence.json`` defensively as a dict."""
    seq_path = backup_dir / "sequence.json"
    if not seq_path.is_file():
        return {}
    try:
        raw = json.loads(seq_path.read_text(encoding="utf-8", errors="replace"))
        return dict(raw) if isinstance(raw, Mapping) else {}
    except Exception:
        return {}


def _read_usage_store_accounts(backup_dir: Path) -> dict[str, Mapping[str, Any]]:
    """Read ``<backup_dir>/cache/usage.json`` accounts map defensively."""
    usage_path = backup_dir / "cache" / "usage.json"
    if not usage_path.is_file():
        return {}
    try:
        raw = json.loads(usage_path.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return {}
    if not isinstance(raw, Mapping):
        return {}
    accts = raw.get("accounts")
    if not isinstance(accts, Mapping):
        return {}
    return {str(k): v for k, v in accts.items() if isinstance(v, Mapping)}


def _parse_priority_int(raw: Any) -> int | None:
    """Strictly parse a priority integer in ``0..1000``, or return ``None``."""
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw if _PRIORITY_MIN <= raw <= _PRIORITY_MAX else None
    if isinstance(raw, str):
        s = raw.strip()
        if not s or not re.fullmatch(r"[+-]?\d+", s):
            return None
        val = int(s)
        return val if _PRIORITY_MIN <= val <= _PRIORITY_MAX else None
    return None


def _read_account_priorities(
    backup_dir: Path,
    rows: Iterable[AccountRow] = (),
) -> dict[int, int]:
    """Read per-slot priority tiers (``0..1000``, default ``0``) safely across v0.28 and v1.2+."""
    priorities: dict[int, int] = {}
    for r in rows:
        if getattr(r, "slot", -1) >= 0 and getattr(r, "vendor", VENDOR_CLAUDE) == VENDOR_CLAUDE:
            p_raw = getattr(r, "priority", 0)
            p_val = _parse_priority_int(p_raw)
            priorities[int(r.slot)] = p_val if p_val is not None else 0

    try:
        from . import accounts as _accounts_mod

        reader = getattr(_accounts_mod, "read_account_priorities", None)
        if callable(reader):
            sig = inspect.signature(reader)
            accepts_bdir = "backup_dir" in sig.parameters or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            )
            if accepts_bdir:
                ext = reader(backup_dir=backup_dir)
                if isinstance(ext, Mapping):
                    for k, v in ext.items():
                        try:
                            s_num = int(k)
                        except (TypeError, ValueError):
                            continue
                        pv = _parse_priority_int(v)
                        priorities[s_num] = pv if pv is not None else 0
    except Exception:
        pass

    seq = _read_sequence_json(backup_dir)
    raw_accounts = seq.get("accounts")
    if isinstance(raw_accounts, Mapping):
        for k, rec in raw_accounts.items():
            if not isinstance(rec, Mapping):
                continue
            try:
                slot_num = int(k)
            except (TypeError, ValueError):
                continue
            if "priority" in rec:
                pv = _parse_priority_int(rec.get("priority"))
                priorities[slot_num] = pv if pv is not None else 0
            else:
                priorities.setdefault(slot_num, 0)

    return priorities


def _write_priority_to_sequence(
    backup_dir: Path,
    slot: int,
    priority: int | None,
) -> tuple[bool, str]:
    """Atomically write or clear ``accounts[slot].priority`` in ``<backup_dir>/sequence.json``."""
    if priority is not None:
        parsed = _parse_priority_int(priority)
        if parsed is None:
            return False, f"Priority must be an integer between {_PRIORITY_MIN} and {_PRIORITY_MAX}."
        priority = parsed

    seq_path = backup_dir / "sequence.json"
    if not seq_path.is_file():
        return False, f"sequence.json not found in {backup_dir}"
    try:
        raw = json.loads(seq_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return False, f"Could not read sequence.json: {exc}"
    if not isinstance(raw, dict):
        return False, "sequence.json is not a JSON object"
    accounts_map = raw.get("accounts")
    if not isinstance(accounts_map, dict) or str(slot) not in accounts_map:
        return False, f"Slot #{slot} not found in sequence.json"
    rec = accounts_map.get(str(slot))
    if not isinstance(rec, dict):
        return False, f"Slot #{slot} record in sequence.json is invalid"

    if priority is None or priority == 0:
        rec.pop("priority", None)
    else:
        rec["priority"] = int(priority)

    try:
        from claude_swap.settings import atomic_write_json as _cswap_atomic_write

        _cswap_atomic_write(seq_path, raw)
    except Exception:
        try:
            _atomic_write_json(seq_path, raw)
        except Exception as exc:
            return False, f"Could not save sequence.json: {exc}"
    return True, ""


def _write_strategy_to_settings(backup_dir: Path, strategy: str) -> bool:
    """Atomically write ``autoswitch.strategy`` via ``settings_write_path`` (``settings.local.json`` when present)."""
    _base_path, _local_path, s_path = _cswap_settings_paths(backup_dir)
    try:
        raw = _loads_settings_json(s_path.read_text(encoding="utf-8")) if s_path.is_file() else {}
    except Exception:
        return False
    if not isinstance(raw, dict):
        return False
    auto_raw = raw.get("autoswitch")
    if auto_raw is not None and not isinstance(auto_raw, Mapping):
        return False
    auto = dict(auto_raw or {})
    auto["strategy"] = strategy
    raw["autoswitch"] = auto
    raw.setdefault("schemaVersion", 1)
    try:
        from claude_swap.settings import atomic_write_json as _cswap_atomic_write

        _cswap_atomic_write(s_path, raw)
        return True
    except Exception:
        try:
            _atomic_write_json(s_path, raw)
            return True
        except Exception:
            return False


def _collect_doctor_v12_diagnostics(
    backup_dir: Path,
    rows: list[AccountRow],
    sentinels: Mapping[int, str],
    policy: Mapping[str, Any],
) -> dict[str, Any]:
    """Collect the 5 concise ``claude-swap v1.2`` diagnostics for ``bswap doctor``."""
    # 1. Quarantined history conflicts in <backup_dir>/history-conflicts/
    conflicts_dir = backup_dir / "history-conflicts"
    conflicts_count = 0
    if conflicts_dir.is_dir():
        try:
            conflicts_count = sum(
                1 for p in conflicts_dir.rglob("*") if p.is_file() and not p.name.startswith(".")
            )
        except OSError:
            conflicts_count = 0

    seq = _read_sequence_json(backup_dir)
    seq_accounts_raw = seq.get("accounts")
    seq_accounts: dict[str, Mapping[str, Any]] = (
        {str(k): v for k, v in seq_accounts_raw.items() if isinstance(v, Mapping)}
        if isinstance(seq_accounts_raw, Mapping)
        else {}
    )
    usage_accounts = _read_usage_store_accounts(backup_dir)
    rows_by_slot: dict[int, AccountRow] = {r.slot: r for r in rows}

    def _slot_label(slot_num: int) -> str:
        r = rows_by_slot.get(slot_num)
        if r is not None:
            return _sanitize_alias(r.alias, vendor=VENDOR_CLAUDE, slot=slot_num)
        rec = seq_accounts.get(str(slot_num)) or {}
        return _sanitize_alias(rec.get("alias"), vendor=VENDOR_CLAUDE, slot=slot_num)

    # 2. Standing tls-cert & oauth_not_allowed_for_organization account errors
    tls_cert_slots: list[tuple[int, str]] = []
    org_oauth_slots: list[tuple[int, str]] = []
    seen_tls: set[int] = set()
    seen_org_oauth: set[int] = set()

    candidate_slots: set[int] = set(rows_by_slot.keys()) | set(sentinels.keys())
    for k in set(seq_accounts.keys()) | set(usage_accounts.keys()):
        try:
            candidate_slots.add(int(k))
        except (TypeError, ValueError):
            pass

    for slot_num in sorted(candidate_slots):
        err_parts: list[str] = []
        if slot_num in sentinels:
            err_parts.append(str(sentinels[slot_num]))
        row = rows_by_slot.get(slot_num)
        if row is not None and row.attention_note:
            err_parts.append(str(row.attention_note))
        u_rec = usage_accounts.get(str(slot_num))
        if isinstance(u_rec, Mapping):
            le = u_rec.get("lastError") or u_rec.get("last_error")
            if le:
                err_parts.append(str(le))
        blob = " ".join(err_parts).lower()
        if ("tls-cert" in blob or "tls_cert" in blob) and slot_num not in seen_tls:
            seen_tls.add(slot_num)
            tls_cert_slots.append((slot_num, _slot_label(slot_num)))
        if (
            "oauth_not_allowed_for_organization" in blob
            or "oauth not allowed for organization" in blob
        ) and slot_num not in seen_org_oauth:
            seen_org_oauth.add(slot_num)
            org_oauth_slots.append((slot_num, _slot_label(slot_num)))

    # 3. setup-token accounts lacking usage data -> suggest usage.headerProbe / usage.fableProbe
    header_probe_on = False
    fable_probe_on = False
    request_log_on = False
    try:
        s_raw, _s_path, _s_exists, _s_err = _read_effective_cswap_settings(backup_dir)
        u_sec = s_raw.get("usage") if isinstance(s_raw, Mapping) else None
        if isinstance(u_sec, Mapping):
            header_probe_on = bool(u_sec.get("headerProbe", False))
            fable_probe_on = bool(u_sec.get("fableProbe", False))
            request_log_on = bool(u_sec.get("requestLog", False))
    except Exception:
        pass

    rate_limited_429_slots: list[tuple[int, str]] = []
    for slot_num in sorted(candidate_slots):
        u_rec = usage_accounts.get(str(slot_num))
        if isinstance(u_rec, Mapping):
            le = str(u_rec.get("lastError") or u_rec.get("last_error") or "").lower()
            if "http-429" in le or "429" in le:
                rate_limited_429_slots.append((slot_num, _slot_label(slot_num)))

    setup_token_no_usage: list[tuple[int, str]] = []
    for slot_num in sorted(candidate_slots):
        row = rows_by_slot.get(slot_num)
        if row is not None and row.disabled:
            continue
        rec = seq_accounts.get(str(slot_num)) or {}
        if rec.get("disabled"):
            continue

        is_setup_token = False
        rec_email = str(rec.get("email") or "").strip().lower()
        if rec_email.startswith("setup-token") or rec_email.endswith("@token.local"):
            is_setup_token = True
        for key in ("authType", "credentialType", "accountType", "kind", "tokenKind"):
            val = str(rec.get(key) or "").strip().lower()
            if "setup" in val and "token" in val:
                is_setup_token = True
        if rec.get("setupToken") or rec.get("isSetupToken"):
            is_setup_token = True
        if row is not None:
            r_email = str(row.email or "").strip().lower()
            if r_email.startswith("setup-token") or r_email.endswith("@token.local"):
                is_setup_token = True
            note_l = str(row.attention_note or "").lower()
            if "setup-token" in note_l or "setup token" in note_l:
                is_setup_token = True
        sent_l = str(sentinels.get(slot_num) or "").lower()
        if "setup-token" in sent_l or "setup token" in sent_l:
            is_setup_token = True

        if not is_setup_token:
            continue

        has_usage = False
        if row is not None and (
            row.five_hour_pct is not None
            or row.seven_day_pct is not None
            or bool(row.scoped_windows)
        ):
            has_usage = True
        u_rec = usage_accounts.get(str(slot_num))
        if isinstance(u_rec, Mapping) and isinstance(u_rec.get("lastGood"), Mapping) and u_rec["lastGood"]:
            has_usage = True
        seq_usage = rec.get("usage")
        if isinstance(seq_usage, Mapping):
            fh_u = seq_usage.get("five_hour")
            sd_u = seq_usage.get("seven_day")
            if (isinstance(fh_u, Mapping) and fh_u.get("utilization") is not None) or (
                isinstance(sd_u, Mapping) and sd_u.get("utilization") is not None
            ):
                has_usage = True

        if not has_usage:
            setup_token_no_usage.append((slot_num, _slot_label(slot_num)))

    # 4. Installed claude-swap version < 1.2.0
    cswap_version = _installed_claude_swap_version()
    cswap_outdated = _is_cswap_below_120(cswap_version)

    # 5. priority-consume-first with all priorities == 0
    strategy = str(policy.get("strategy") or "best").strip().lower()
    priorities = _read_account_priorities(backup_dir, rows)
    priority_all_zero = (
        strategy == "priority-consume-first"
        and not any(p > 0 for p in priorities.values())
    )

    return {
        "history_conflicts_count": conflicts_count,
        "history_conflicts_dir": conflicts_dir,
        "tls_cert_slots": tls_cert_slots,
        "org_oauth_slots": org_oauth_slots,
        "setup_token_no_usage": setup_token_no_usage,
        "header_probe_on": header_probe_on,
        "fable_probe_on": fable_probe_on,
        "request_log_on": request_log_on,
        "rate_limited_429_slots": rate_limited_429_slots,
        "cswap_version": cswap_version,
        "cswap_outdated": cswap_outdated,
        "priority_all_zero": priority_all_zero,
        "priorities": priorities,
    }


_SENSITIVE_STATE_FILES: tuple[str, ...] = (
    "gemini_api_key.json",
    "notify.json",
    "update_check.json",
    "settings.json",
    "audit_state.json",
    "belkins_shop.json",
    "codex_accounts.json",
    "codex_quota_snapshots.json",
    "codex_scan_state.json",
    "codex_scan_state_quota.json",
    "scan_state.json",
    "scan_state_dedup.json",
    "rollups.json",
    "attribution.json",
    "notify_state.json",
    "antigravity_snapshot.json",
    "antigravity_statusline.json",
    "dashboard.html",
    "widget.lock",
    ".widget_wake.json",
    ".bswap_last_switch.json",
    "history.sqlite",
)


def _scan_state_permissions(
    home: Path,
    codex_dir: Path,
) -> tuple[list[Path], list[Path]]:
    """Return ``(bad_files, bad_dirs)`` with group/world bits (``& 0o077``), skipping symlinks."""
    bad_files: list[Path] = []
    bad_dirs: list[Path] = []
    seen_files: set[Path] = set()
    seen_dirs: set[Path] = set()

    file_candidates: list[Path] = [home / name for name in _SENSITIVE_STATE_FILES]
    for extra in (_agy_api_key_path(), _agy_snapshot_path(), _agy_statusline_path()):
        if extra not in file_candidates:
            file_candidates.append(extra)

    for cand in file_candidates:
        if cand in seen_files:
            continue
        seen_files.add(cand)
        try:
            st = cand.lstat()
        except OSError:
            continue
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            continue
        if stat.S_IMODE(st.st_mode) & 0o077:
            bad_files.append(cand)

    logs_dir = home / "logs"
    for d in (logs_dir, codex_dir):
        if d in seen_dirs:
            continue
        seen_dirs.add(d)
        try:
            st = d.lstat()
        except OSError:
            continue
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            continue
        if stat.S_IMODE(st.st_mode) & 0o077:
            bad_dirs.append(d)

    if codex_dir.is_dir() and not codex_dir.is_symlink():
        try:
            children = sorted(codex_dir.iterdir())
        except OSError:
            children = []
        for child in children:
            try:
                cst = child.lstat()
            except OSError:
                continue
            if stat.S_ISLNK(cst.st_mode) or not stat.S_ISDIR(cst.st_mode):
                continue
            if stat.S_IMODE(cst.st_mode) & 0o077:
                bad_dirs.append(child)
            auth = child / "auth.json"
            try:
                ast = auth.lstat()
            except OSError:
                continue
            if not stat.S_ISLNK(ast.st_mode) and stat.S_ISREG(ast.st_mode):
                if stat.S_IMODE(ast.st_mode) & 0o077:
                    bad_files.append(auth)

    return bad_files, bad_dirs


def _tighten_state_permissions(bad_files: Iterable[Path], bad_dirs: Iterable[Path]) -> tuple[int, int]:
    """Tighten non-symlink *bad_files* to ``0o600`` and *bad_dirs* to ``0o700``."""
    files_fixed = 0
    dirs_fixed = 0
    for d in bad_dirs:
        try:
            st = d.lstat()
            if not stat.S_ISLNK(st.st_mode) and stat.S_ISDIR(st.st_mode):
                os.chmod(d, 0o700)
                dirs_fixed += 1
        except OSError:
            continue
    for f in bad_files:
        try:
            st = f.lstat()
            if not stat.S_ISLNK(st.st_mode) and stat.S_ISREG(st.st_mode):
                os.chmod(f, 0o600)
                files_fixed += 1
        except OSError:
            continue
    return files_fixed, dirs_fixed


def _scan_stale_tmp_orphans(
    home: Path,
    codex_dir: Path,
    *,
    now: float | None = None,
) -> dict[str, list[Path]]:
    """Find aged top-level temp orphans, Codex rotation temps, and stale login scripts."""
    from . import __main__ as main_mod
    from . import codex_accounts as cx_mod
    from . import codex_login as cx_login

    now_ts = _now_ts() if now is None else float(now)
    top_orphans: list[Path] = []
    codex_rotation_tmps: list[Path] = []
    codex_old_commands: list[Path] = []

    if home.is_dir():
        try:
            for item in sorted(home.iterdir()):
                if main_mod._TMP_ORPHAN_RE.match(item.name) is None:
                    continue
                try:
                    st = item.lstat()
                    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                        continue
                    if (now_ts - st.st_mtime) > 86_400.0:
                        top_orphans.append(item)
                except OSError:
                    continue
        except OSError:
            pass

    if codex_dir.is_dir() and not codex_dir.is_symlink():
        try:
            for child in sorted(codex_dir.iterdir()):
                try:
                    cst = child.lstat()
                except OSError:
                    continue
                if stat.S_ISLNK(cst.st_mode):
                    continue
                if (
                    child.name.startswith(cx_login.COMMAND_PREFIX)
                    and child.name.endswith(cx_login.COMMAND_SUFFIX)
                    and stat.S_ISREG(cst.st_mode)
                    and (now_ts - cst.st_mtime) > cx_login.COMMAND_MAX_AGE_SECONDS
                ):
                    codex_old_commands.append(child)
                elif stat.S_ISDIR(cst.st_mode):
                    try:
                        for sub in sorted(child.iterdir()):
                            if not sub.name.startswith("auth.json.tmp."):
                                continue
                            sst = sub.lstat()
                            if stat.S_ISLNK(sst.st_mode) or not stat.S_ISREG(sst.st_mode):
                                continue
                            if (now_ts - sst.st_mtime) > cx_mod.ROTATION_ORPHAN_MAX_AGE_SECONDS:
                                codex_rotation_tmps.append(sub)
                    except OSError:
                        continue
        except OSError:
            pass

    return {
        "top_orphans": top_orphans,
        "codex_rotation_tmps": codex_rotation_tmps,
        "codex_old_commands": codex_old_commands,
    }


def _detect_rival_actors() -> list[str]:
    """Detect running rival ``cswap`` autoswitch/menubar processes (test seam)."""
    if os.environ.get("CC_USAGE_WIDGET_NO_REVEAL") == "1" and not os.environ.get("BELKINS_TEST_RIVALS"):
        return []
    try:
        from . import __main__ as main_mod

        raw = main_mod._detect_rival_engines()
        if isinstance(raw, Iterable) and not isinstance(raw, (str, bytes)):
            return [str(x) for x in raw if str(x).strip()]
    except Exception:
        pass
    return []


def _check_runtime_venv_health() -> dict[str, Any]:
    """Verify runtime Python (>= 3.12) and ``rumps`` + ``AppKit`` availability."""
    info: dict[str, Any] = {
        "checked": False,
        "python": None,
        "version_ok": True,
        "rumps_appkit_ok": True,
        "error": "",
    }
    if not _allow_home_launcher_ops() and os.environ.get("BELKINS_CHECK_RUNTIME_VENV") != "1":
        return info
    py_path = _uv_tool_python()
    if py_path is None:
        local_py = WIDGET_DIR / ".venv" / "bin" / "python"
        if local_py.is_file():
            py_path = local_py
    if py_path is None:
        return info

    info["checked"] = True
    info["python"] = str(py_path)
    if not py_path.is_file() or not os.access(py_path, os.X_OK):
        info["version_ok"] = False
        info["rumps_appkit_ok"] = False
        info["error"] = f"runtime Python missing or not executable: {py_path}"
        return info
    try:
        vchk = spawn_run(
            [str(py_path), "-c", "import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)"],
            timeout=5.0,
            text=True,
        )
        if getattr(vchk, "returncode", 1) != 0:
            info["version_ok"] = False
            info["error"] = f"runtime Python at {py_path} is older than 3.12"
            return info
        rchk = spawn_run(
            [str(py_path), "-c", "import rumps, AppKit"],
            timeout=10.0,
            text=True,
        )
        if getattr(rchk, "returncode", 1) != 0:
            info["rumps_appkit_ok"] = False
            info["error"] = f"rumps/AppKit import failed in {py_path}"
    except Exception as exc:
        info["rumps_appkit_ok"] = False
        info["error"] = f"runtime check failed ({type(exc).__name__})"
    return info


def _inspect_agy_key_health() -> dict[str, Any]:
    """Inspect ``gemini_api_key.json`` permissions, symlink safety, and JSON validity."""
    from . import antigravity as agy_mod

    key_path = _agy_api_key_path()
    status = agy_mod.gemini_api_key_status(path=key_path)
    bad_perms = False
    is_symlink = False
    malformed = False
    try:
        st = key_path.lstat()
        if stat.S_ISLNK(st.st_mode):
            is_symlink = True
        elif stat.S_ISREG(st.st_mode):
            if stat.S_IMODE(st.st_mode) & 0o077:
                bad_perms = True
            try:
                parsed = json.loads(key_path.read_text(encoding="utf-8", errors="replace"))
                if not isinstance(parsed, Mapping):
                    malformed = True
            except Exception:
                malformed = True
    except OSError:
        pass
    err_txt = str(status.get("error") or "")
    if "insecure" in err_txt.lower() or "0600" in err_txt:
        bad_perms = True
    return {
        "path": str(key_path),
        "configured": bool(status.get("configured", False)),
        "source": str(status.get("source") or "none"),
        "bad_perms": bad_perms,
        "is_symlink": is_symlink,
        "malformed": malformed,
        "error": err_txt,
    }


SWIFTBAR_PLUGIN_NAME = "claude-capacity.10s.sh"
"""The earlier capacity plugin's file in SwiftBar's plugin folder (its installer's ``NAME``)."""
_SWIFTBAR_PREFS = "Library/Preferences/com.ameba.SwiftBar.plist"
_SWIFTBAR_DEFAULT_DIR = ".swiftbar"


def _swiftbar_plugin_view(home: Path | None = None) -> dict[str, Any]:
    """``{"installed", "file"}``: whether the earlier SwiftBar plugin is installed, and the
    plugin's own file name (``None`` when it is not).

    The folder is SwiftBar's ``PluginDirectory`` (read from its preferences file, never by
    running ``defaults``) or ``~/.swiftbar``, as the plugin's installer chose it. No folder
    and no remove command is returned: a plugin folder can be anywhere a person chose (a
    client's project folder, say), and the doctor's line and JSON would print it (review D1).
    SwiftBar's own menu opens its plugin folder, so the file's name is all the person needs."""
    base = Path.home() if home is None else home
    folders: list[Path] = []
    try:
        with open(base / _SWIFTBAR_PREFS, "rb") as handle:
            prefs = plistlib.load(handle)
        chosen = prefs.get("PluginDirectory") if isinstance(prefs, dict) else None
        if isinstance(chosen, str) and chosen.strip():
            folders.append(Path(chosen.strip()).expanduser())
    except Exception:
        pass
    folders.append(base / _SWIFTBAR_DEFAULT_DIR)
    for folder in folders:
        plugin = folder / SWIFTBAR_PLUGIN_NAME
        try:
            present = os.path.lexists(plugin)
        except (OSError, ValueError):
            present = False
        if present:
            return {"installed": True, "file": SWIFTBAR_PLUGIN_NAME}
    return {"installed": False, "file": None}


def _swiftbar_plugin_line(view: Mapping[str, Any]) -> str:
    """The doctor's one line for an installed plugin: its file name and where to remove it
    from, in words. No path: see :func:`_swiftbar_plugin_view`."""
    name = str(view.get("file") or SWIFTBAR_PLUGIN_NAME)
    return (
        "The earlier SwiftBar capacity plugin is still installed; the panel's Capacity replaces it. "
        f"Remove {name} from SwiftBar's plugin folder (SwiftBar's menu opens it)."
    )


_OWNERSHIP_KINDS = (
    ("account_shifted", "account_shifted", "moved to another account"),
    ("asking", "awaiting_account_choice", "asking which account to use"),
    ("thinking_dropped", "thinking_dropped", "without their thinking"),
)
"""(JSON key, the fleet row's flag, the words) for each ownership trouble ``bswap doctor``
counts as an issue (SPEC 18.4)."""


def _doctor_ownership_kinds(sessions: Iterable[Any]) -> dict[str, dict[str, Any]]:
    """``{kind: {"count", "slots"}}`` for each kind: how many sessions carry the flag and the
    slots they run on (known slots only, sorted, each once). Counts and numbers, no names."""
    rows = list(sessions or ())
    out: dict[str, dict[str, Any]] = {}
    for key, flag, _words in _OWNERSHIP_KINDS:
        hit = [r for r in rows if bool(getattr(r, flag, False))]
        slots = sorted({int(r.slot) for r in hit if isinstance(getattr(r, "slot", None), int)
                        and not isinstance(r.slot, bool)})
        out[key] = {"count": len(hit), "slots": slots}
    return out


def _doctor_ownership_lines(kinds: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """One line per kind that has sessions, e.g. ``2 sessions moved to another account (slots
    #2, #3)``. Each line is also one issue."""
    lines: list[str] = []
    for key, _flag, words in _OWNERSHIP_KINDS:
        info = kinds.get(key) or {}
        count = int(info.get("count") or 0)
        if count <= 0:
            continue
        slots = list(info.get("slots") or ())
        where = ""
        if slots:
            where = f" (slot{'' if len(slots) == 1 else 's'} " + ", ".join(f"#{n}" for n in slots) + ")"
        noun = "session" if count == 1 else "sessions"
        if key == "asking":
            verb = "is" if count == 1 else "are"
            lines.append(f"{count} {noun} {verb} {words}{where}")
        elif key == "thinking_dropped":
            verb = "is" if count == 1 else "are"
            lines.append(f"{count} {noun} {verb} running {words}{where}")
        else:
            lines.append(f"{count} {noun} {words}{where}")
    return lines


def _cmd_doctor(args: list[str]) -> int:
    """End-to-end Fable 5.2, Fleet, Security & LaunchAgent diagnostic report and `--fix` auto-healer."""
    from . import __main__ as main_mod
    from . import accounts, fleet
    from . import codex_accounts as cx_mod
    from . import codex_login as cx_login

    if any(a in {"-h", "--help", "help"} for a in args):
        print(
            f"{BOLD}Usage:{RESET} {ORANGE}bswap doctor [--fix] [--json] [--strict]{RESET}\n"
            f"  {DIM}--fix / fix  Auto-heal policy, credit cache, Fable Guard, plist/launchers, rival agent, perms, tmp orphans & Codex pending logins{RESET}\n"
            f"  {DIM}--json / -j  Emit secret-free, ANSI-free JSON diagnostic report{RESET}\n"
            f"  {DIM}--strict     Exit with code 1 if any diagnostic issues remain{RESET}"
        )
        return 0

    do_fix = "--fix" in args or "fix" in args
    as_json = "--json" in args or "-j" in args
    strict = "--strict" in args
    bdir = _backup_dir()
    home = _data_home()
    codex_dir = _codex_accounts_dir()
    codex_reg = _codex_registry_path()
    now_ts = _now_ts()

    src: Any = None
    source_error: str | None = None
    row_list: list[AccountRow] = []
    sentinels: dict[int, str] = {}
    active: AccountRow | None = None
    try:
        src = accounts.create_account_source()
        src.refresh(force=False)
        row_list = [r for r in src.rows() if r.slot >= 0 and r.vendor == VENDOR_CLAUDE]
        sentinels = src.sentinels() if callable(getattr(src, "sentinels", None)) else {}
        active = src.active()
        source_error = getattr(src, "last_error", None)
    except Exception as exc:
        source_error = str(exc)

    cfg_path = _claude_config_path(src)
    home_ops_allowed = _allow_home_launcher_ops()

    # Apply auto-healing fixes BEFORE final diagnostic read so the report reflects healed state.
    fixes_applied: list[str] = []
    if do_fix:
        if _ensure_optimal_autoswitch_policy(bdir):
            fixes_applied.append(
                "Updated claude-swap autoswitch policy (model=all, weeklyThreshold=88%, cooldownSeconds=120s, intervalSeconds=30s, hysteresisPct=10%)"
            )
        if _clear_credit_cache_file(cfg_path):
            fixes_applied.append(
                f"Cleared stale cachedExtraUsageDisabledReason from {cfg_path.name}"
            )
        store = _widget_settings_store()
        if not bool(store.get("belkins_fable_guard", True)):
            store.set("belkins_fable_guard", True)
            fixes_applied.append("Enabled belkins_fable_guard=True in widget settings.json")

        # 4. State & credential permissions (0o600 files / 0o700 dirs, skip symlinks)
        pre_bad_files, pre_bad_dirs = _scan_state_permissions(home, codex_dir)
        if pre_bad_files or pre_bad_dirs:
            f_cnt, d_cnt = _tighten_state_permissions(pre_bad_files, pre_bad_dirs)
            if f_cnt or d_cnt:
                parts = []
                if f_cnt:
                    parts.append(f"{f_cnt} file(s) -> 0600")
                if d_cnt:
                    parts.append(f"{d_cnt} dir(s) -> 0700")
                fixes_applied.append(f"Tightened state/credential permissions ({', '.join(parts)})")

        # 5. Stale temp orphans sweep
        pre_orphans = _scan_stale_tmp_orphans(home, codex_dir, now=now_ts)
        if pre_orphans["top_orphans"]:
            main_mod._sweep_tmp_orphans(home=home)
            fixes_applied.append(f"Swept {len(pre_orphans['top_orphans'])} stale temp orphan(s) in {home.name}")
        if pre_orphans["codex_rotation_tmps"]:
            swept_rot = cx_mod.sweep_rotation_orphans(codex_dir, now=now_ts)
            if swept_rot:
                fixes_applied.append(f"Swept {swept_rot} stale Codex rotation temp file(s)")
        if pre_orphans["codex_old_commands"]:
            cx_login._prune_old_commands(codex_dir, now_ts)
            fixes_applied.append(f"Pruned {len(pre_orphans['codex_old_commands'])} stale Codex login script(s)")

        # 6. Pending settled Codex new-*/auth.json auto-adopt
        if codex_dir.is_dir() and cx_login.has_pending(codex_dir):
            try:
                adopted = cx_login.adopt_pending(
                    codex_dir,
                    cx_mod.Registry(codex_reg),
                    replace=True,
                    min_age_seconds=cx_login.ADOPT_SETTLE_SECONDS,
                    clock=lambda: now_ts,
                )
                n_adopted = len(adopted.added) + len(adopted.replaced)
                if n_adopted > 0:
                    fixes_applied.append(
                        f"Adopted {n_adopted} pending Codex login(s) ({len(adopted.added)} new, {len(adopted.replaced)} replaced)"
                    )
            except Exception:
                pass

        # 7. LaunchAgent plist/launcher drift + rival LaunchAgent bootout (only when safe)
        if home_ops_allowed:
            plist_path = _launch_agents_dir() / f"{_LAUNCH_AGENT_LABEL}.plist"
            pre_plist = _inspect_panel_plist(plist_path, WIDGET_DIR)
            pre_launchers = _inspect_launchers(WIDGET_DIR)
            need_cli_refresh = pre_launchers["stale_bswap"] or pre_launchers["stale_belkins"]
            need_plist_refresh = pre_plist["exists"] and (pre_plist["drifted"] or pre_plist["bad_mode"])
            if need_cli_refresh or need_plist_refresh:
                refreshed = _refresh_launchers_and_plist(
                    WIDGET_DIR,
                    refresh_run_sh=need_plist_refresh or (WIDGET_DIR / "run.sh").is_file(),
                    refresh_cli=need_cli_refresh,
                    refresh_plist_if_drifted=need_plist_refresh,
                    create_plist_if_missing=False,
                )
                if refreshed["launchers_updated"] or refreshed["run_sh_updated"]:
                    fixes_applied.append("Refreshed Belkins CLI launchers (~/.local/bin/{bswap,belkins}) & run.sh")
                if refreshed["plist_updated"]:
                    fixes_applied.append("Repaired LaunchAgent plist (0600, ExitTimeOut=20, ThrottleInterval=60)")
                    _launchagent_reload(plist_path)
            else:
                la_pre, _la_d = _check_launchagent_status()
                if la_pre == "stopped" and plist_path.is_file():
                    ok_start, _pid_s, _msg_s = _launchagent_start(plist_path, wait_s=1.0)
                    if ok_start:
                        fixes_applied.append("Started stopped com.cc-usage-widget LaunchAgent")

            rival_plist = _launch_agents_dir() / f"{_RIVAL_LAUNCH_AGENT_LABEL}.plist"
            if rival_plist.is_file() and not rival_plist.is_symlink():
                _launchagent_stop(_RIVAL_LAUNCH_AGENT_LABEL, wait_s=1.5)
                disabled_path = rival_plist.with_name(f"{rival_plist.name}.disabled")
                try:
                    os.replace(rival_plist, disabled_path)
                    fixes_applied.append(
                        f"Booted out & disabled rival LaunchAgent {_RIVAL_LAUNCH_AGENT_LABEL} "
                        f"(undo: mv {shlex.quote(str(disabled_path))} {shlex.quote(str(rival_plist))})"
                    )
                except OSError:
                    fixes_applied.append(f"Booted out rival LaunchAgent {_RIVAL_LAUNCH_AGENT_LABEL}")

        # 8. Runtime venv rumps/AppKit repair
        pre_venv = _check_runtime_venv_health()
        if pre_venv["checked"] and pre_venv["version_ok"] and not pre_venv["rumps_appkit_ok"]:
            uv_bin = _resolve_tool_bin("uv")
            py_s = pre_venv["python"]
            if uv_bin and py_s:
                try:
                    inst = spawn_run(
                        [uv_bin, "pip", "install", "--quiet", "--python", str(py_s), "rumps"],
                        timeout=60.0,
                        text=True,
                    )
                    if getattr(inst, "returncode", 1) == 0:
                        rechk = spawn_run([str(py_s), "-c", "import rumps, AppKit"], timeout=10.0, text=True)
                        if getattr(rechk, "returncode", 1) == 0:
                            fixes_applied.append("Repaired menu-bar runtime dependencies (rumps + AppKit) in venv")
                except Exception:
                    pass

        _notify_panel_wake(("settings", "accounts", "codex", "antigravity"))

    # Collect post-fix diagnostic state
    fable_guard = _fable_guard_enabled()
    policy, policy_warnings = _read_autoswitch_policy(bdir, src)
    effective_wk = float(policy["weeklyThreshold"]) if policy["weeklyThreshold"] is not None else 88.0
    v12_diag = _collect_doctor_v12_diagnostics(bdir, row_list, sentinels, policy)

    guard_status: dict[str, Any] | None = None
    burn_eta: float | None = None
    burn_rate: float | None = None
    if src is not None:
        try:
            gs_fn = getattr(src, "fable_guard_status", None)
            if callable(gs_fn):
                raw_gs = gs_fn()
                if isinstance(raw_gs, Mapping):
                    guard_status = dict(raw_gs)
        except Exception:
            guard_status = None
        try:
            eta_fn = getattr(src, "fable_burn_eta_minutes", None)
            if callable(eta_fn):
                burn_eta = _safe_float(eta_fn())
        except Exception:
            burn_eta = None
        try:
            rate_fn = getattr(src, "fable_burn_rate_pct_per_min", None)
            if callable(rate_fn):
                burn_rate = _safe_float(rate_fn())
        except Exception:
            burn_rate = None
        if guard_status:
            if burn_eta is None:
                burn_eta = _safe_float(guard_status.get("active_eta_min"))
            if burn_rate is None:
                burn_rate = _safe_float(guard_status.get("active_burn_pct_per_min"))

    active_slot = active.slot if active else None
    identities = fleet.account_identities(bdir)
    try:
        snap = _safe_fleet(fleet.collect(backup_dir=bdir, active_slot=active_slot))
    except Exception:
        snap = fleet.FleetSnapshot()

    stale_credit, stale_reason = _read_stale_credit_reason(cfg_path)
    la_state, la_detail = _check_launchagent_status()
    shims = _shim_status()
    from . import hooks as _hooks_mod

    claude_ver = _hooks_mod.claude_code_version()
    from . import accounts as _accounts_gate

    dialog_off_supported = _accounts_gate.account_dialog_off_supported(claude_ver)
    dialog_off_enabled = _account_dialog_off_enabled()
    hooks_info = _hooks_mod.hooks_status(widget_home=home)
    readiness = _hooks_mod.setup_readiness(
        home=Path.home(),
        widget_home=home,
        settings=_widget_settings_store().as_dict(),
        strategy=str(policy.get("strategy") or "best"),
        claude_version=claude_ver,
        shims_dir=_resolved_shims_dir(),
        backup_dir=bdir,
        shim_installed=bool(shims["installed"]),
        hooks_installed=bool(hooks_info["installed"]),
    )
    codex_rows = _collect_codex_quota_rows(now=now_ts)
    codex_relogin_rows = [
        r
        for r in codex_rows
        if (
            getattr(r, "attention_kind", "") == "warn"
            or any(
                k in str(getattr(r, "attention_note", "") or "").lower()
                for k in ("relogin", "401", "unreadable", "expired")
            )
        )
    ]
    codex_pending = cx_login.has_pending(codex_dir) if codex_dir.is_dir() else False
    agy_health = _inspect_agy_key_health()
    bad_files, bad_dirs = _scan_state_permissions(home, codex_dir)
    orphans = _scan_stale_tmp_orphans(home, codex_dir, now=now_ts)
    plist_info = (
        _inspect_panel_plist(
            _launch_agents_dir() / f"{_LAUNCH_AGENT_LABEL}.plist",
            WIDGET_DIR,
            tls_cert_standing=bool(v12_diag["tls_cert_slots"]),
        )
        if home_ops_allowed
        else {"exists": False, "drifted": False, "issues": [], "path": "", "mode": None}
    )
    launchers_info = (
        _inspect_launchers(WIDGET_DIR)
        if home_ops_allowed
        else {"in_path": True, "stale_bswap": False, "stale_belkins": False, "reasons": [], "bin_dir": str(_local_bin_dir())}
    )
    rival_plist_present = (
        (_launch_agents_dir() / f"{_RIVAL_LAUNCH_AGENT_LABEL}.plist").is_file()
        if home_ops_allowed
        else False
    )
    rival_actors = _detect_rival_actors()
    venv_health = _check_runtime_venv_health()
    upd_info = _read_cached_update_info()
    # Capacity: one quick pass over the fleet rows already read above (the section prints no CPU share).
    cap_view = _capacity_machine_view(sessions=snap.sessions, quick=True)
    # SPEC-CAPACITY 19.1: the MCP finding from the same pass. A line, never an issue.
    cap_view["mcp_finding"] = _capacity_mcp_finding(
        _capacity_mcp_cost(cap_view.get("snap"), snap.sessions, cap_view["settings"])
    ) if cap_view["enabled"] else ""

    issues: list[str] = list(policy_warnings)
    if not fable_guard:
        issues.append("belkins_fable_guard is OFF — non-Fable Team/Pro seats may be selected during rotation")
    if v12_diag["priority_all_zero"]:
        issues.append(
            "autoswitch.strategy is 'priority-consume-first' with all account priorities at 0 — set tiers with `bswap priority <slot> <tier>`"
        )
    if stale_credit:
        issues.append(f"Stale cachedExtraUsageDisabledReason={stale_reason} in {cfg_path.name}")
    if v12_diag["history_conflicts_count"] > 0:
        issues.append(
            f"{v12_diag['history_conflicts_count']} quarantined transcript conflict(s) in {v12_diag['history_conflicts_dir']}"
        )
    if v12_diag["tls_cert_slots"]:
        issues.append("Standing tls-cert error on Claude account(s)")
    if v12_diag["org_oauth_slots"]:
        issues.append("Standing oauth_not_allowed_for_organization error on Claude account(s)")
    if la_state == "stopped":
        issues.append(f"LaunchAgent com.cc-usage-widget is stopped ({la_detail})")
    for p_issue in plist_info.get("issues", []):
        issues.append(p_issue)
    if home_ops_allowed and (launchers_info["stale_bswap"] or launchers_info["stale_belkins"]):
        issues.append(f"Launcher drift: {'; '.join(launchers_info['reasons'])}")
    if home_ops_allowed and not launchers_info["in_path"]:
        issues.append(f"{launchers_info['bin_dir']} is missing from PATH")
    if rival_plist_present:
        issues.append(f"Rival LaunchAgent {_RIVAL_LAUNCH_AGENT_LABEL}.plist is present (run `bswap doctor --fix`)")
    if rival_actors:
        issues.append(f"Running rival cswap actor(s): {', '.join(rival_actors)}")
    if bad_files or bad_dirs:
        issues.append(
            f"Insecure permissions (& 0o077) on {len(bad_files)} file(s) and {len(bad_dirs)} dir(s) (run `bswap doctor --fix`)"
        )
    orphan_total = (
        len(orphans["top_orphans"])
        + len(orphans["codex_rotation_tmps"])
        + len(orphans["codex_old_commands"])
    )
    if orphan_total > 0:
        issues.append(f"{orphan_total} stale temp/login orphan file(s) found (run `bswap doctor --fix`)")
    if codex_relogin_rows:
        aliases_s = ", ".join(
            _sanitize_alias(r.alias, vendor=VENDOR_CODEX, slot=r.slot) for r in codex_relogin_rows
        )
        issues.append(f"Codex account(s) need re-login ({aliases_s}) — run `bswap codex login <alias>`")
    if codex_pending:
        issues.append("Pending Codex login(s) in codex-accounts/new-* waiting for adoption (`bswap doctor --fix`)")
    if agy_health["is_symlink"]:
        issues.append("gemini_api_key.json is a symlink (refused for security)")
    if agy_health["malformed"]:
        issues.append("gemini_api_key.json contains malformed JSON (re-save with `bswap agy key set`)")
    if agy_health["bad_perms"]:
        issues.append("gemini_api_key.json has overly permissive mode (expected 0600)")
    if venv_health["checked"] and (not venv_health["version_ok"] or not venv_health["rumps_appkit_ok"]):
        issues.append(venv_health["error"] or "Runtime venv health check failed")
    issues.extend(cap_view["issues"])

    doctor_radar = None
    try:
        doctor_radar = _build_fleet_reset_radar(
            row_list,
            codex_rows,
            account_notes=sentinels,
            now=now_ts,
            fable_guard=fable_guard,
        )
    except Exception:
        doctor_radar = None

    # Compute session findings for both JSON and text output
    session_records: list[dict[str, Any]] = []
    rows_by_slot = {r.slot: r for r in row_list}
    for s in snap.sessions:
        is_latched = bool(getattr(s, "latched_credits", False))
        is_limited = bool(getattr(s, "hit_rate_limit", False))
        sess_id = str(getattr(s, "session_id", "") or "").strip()
        cwd_p = Path(s.cwd) if s.cwd else Path.cwd()
        short_w = cwd_p.name or s.cwd or "(unknown)"
        org_shifted = bool(getattr(s, "org_shifted", False))
        if (not s.pinned) and (not org_shifted) and s.owner_slot is None and identities and s.cwd:
            try:
                _owner, org_shifted = fleet.detect_workspace_owner_slot(
                    cwd_p, identities, current_slot=s.slot, pid=s.pid
                )
            except Exception:
                org_shifted = False
        cur_row = rows_by_slot.get(s.slot) if s.slot is not None else None
        safe_cur_alias = (
            _sanitize_alias(cur_row.alias, vendor=VENDOR_CLAUDE, slot=cur_row.slot)
            if cur_row is not None
            else ""
        )
        if is_latched:
            issues.append(f"PID {s.pid} ({short_w}) tripped Claude Code usage-credits latch")
        elif is_limited:
            issues.append(f"PID {s.pid} ({short_w}) hit rate limit")
        elif (not s.pinned) and org_shifted:
            issues.append(f"PID {s.pid} ({short_w}) is org-shifted")
        session_records.append(
            {
                "pid": int(s.pid),
                "workspace": short_w,
                "cwd": str(s.cwd or ""),
                # SPEC-CAPACITY 13.8: an empty status is not "idle" (the registry said nothing).
                "status": str(s.status or ""),
                "slot": s.slot,
                "alias": safe_cur_alias,
                "pinned": bool(s.pinned),
                "org_shifted": bool(org_shifted),
                "latched_credits": is_latched,
                "hit_rate_limit": is_limited,
                "session_id": sess_id,
                "recovery_cmd": (
                    _resume_command(
                        s.cwd,
                        sess_id,
                        owner_slot=getattr(s, "owner_account_slot", None) or s.owner_slot,
                    )
                    if is_latched
                    else None
                ),
            }
        )

    # SPEC 18.4: sessions that moved account, ask for one, or lost their thinking are issues,
    # one line per kind, with counts and slot numbers only.
    ownership_kinds = _doctor_ownership_kinds(snap.sessions)
    issues.extend(_doctor_ownership_lines(ownership_kinds))
    swiftbar = _swiftbar_plugin_view()

    if as_json:
        claude_fleet_json = []
        slot_prios = v12_diag["priorities"]
        for r in row_list:
            status_lbl, _col, detail = _classify_fable_slot(
                r, sentinels, fable_guard=fable_guard, weekly_threshold=effective_wk
            )
            claude_fleet_json.append(
                {
                    "slot": int(r.slot),
                    "alias": _sanitize_alias(r.alias, vendor=VENDOR_CLAUDE, slot=r.slot),
                    "is_active": bool(r.is_active),
                    "disabled": bool(r.disabled),
                    "priority": int(slot_prios.get(r.slot, 0)),
                    "status": status_lbl,
                    "detail": _scrub_emails(detail),
                }
            )
        payload = {
            "brand": APP_BRAND,
            "version": WIDGET_VERSION,
            "runtime_version": v12_diag["cswap_version"],
            "ok": len(issues) == 0,
            "issues_count": len(issues),
            "issues": [_scrub_emails(i) for i in issues],
            "fixes_applied": [_scrub_emails(f) for f in fixes_applied],
            "policy": {
                k: v for k, v in policy.items()
            },
            "fable_guard": bool(fable_guard),
            "claude_fleet": claude_fleet_json,
            "codex": {
                "total": len(codex_rows),
                "needs_relogin": [
                    {
                        "alias": _sanitize_alias(r.alias, vendor=VENDOR_CODEX, slot=r.slot),
                        "note": _scrub_emails(str(getattr(r, "attention_note", "") or "")),
                        "hint": f"bswap codex login {_sanitize_alias(r.alias, vendor=VENDOR_CODEX, slot=r.slot)}",
                    }
                    for r in codex_relogin_rows
                ],
                "pending_adopt": bool(codex_pending),
            },
            "antigravity": {
                "key_configured": agy_health["configured"],
                "key_source": agy_health["source"],
                "key_bad_perms": agy_health["bad_perms"],
                "key_is_symlink": agy_health["is_symlink"],
                "key_malformed": agy_health["malformed"],
            },
            "sessions": [
                {
                    "pid": rec["pid"],
                    "workspace": rec["workspace"],
                    "status": rec["status"],
                    "slot": rec["slot"],
                    "alias": rec["alias"],
                    "pinned": rec["pinned"],
                    "org_shifted": rec["org_shifted"],
                    "latched_credits": rec["latched_credits"],
                    "hit_rate_limit": rec["hit_rate_limit"],
                }
                for rec in session_records
            ],
            "shims": {
                "installed": bool(shims["installed"]),
                "in_path": bool(shims["in_path"]),
            },
            "ownership": {
                "claude_code_version": claude_ver,
                "account_dialog_off_supported": bool(dialog_off_supported),
                "account_dialog_off": bool(dialog_off_enabled),
                "live_followers": sum(1 for rec in session_records if not rec["pinned"]),
                "recommend_shim": bool(
                    sum(1 for rec in session_records if not rec["pinned"]) > 0
                    and not shims["installed"]
                    and not dialog_off_enabled
                ),
                "hooks": {
                    "installed": bool(hooks_info["installed"]),
                    "events": list(hooks_info["events"]),
                    "marks_path": hooks_info["marks_path"],
                },
                **{kind: {"count": info["count"], "slots": list(info["slots"])}
                   for kind, info in ownership_kinds.items()},
            },
            "swiftbar_plugin": {"installed": swiftbar["installed"], "file": swiftbar["file"]},
            "credit_cache": {
                "stale": bool(stale_credit),
                "reason": stale_reason if stale_credit else None,
            },
            "launchagent": {
                "label": _LAUNCH_AGENT_LABEL,
                "state": la_state,
                "detail": la_detail,
                "plist_exists": bool(plist_info.get("exists")),
                "plist_mode": oct(plist_info["mode"]) if plist_info.get("mode") is not None else None,
                "plist_drifted": bool(plist_info.get("drifted")),
                "plist_issues": list(plist_info.get("issues", [])),
            },
            "launchers": {
                "in_path": bool(launchers_info["in_path"]),
                "stale_bswap": bool(launchers_info["stale_bswap"]),
                "stale_belkins": bool(launchers_info["stale_belkins"]),
            },
            "rival_launchagent": {
                "plist_present": bool(rival_plist_present),
                "running_actors": list(rival_actors),
            },
            "permissions": {
                "bad_files_count": len(bad_files),
                "bad_dirs_count": len(bad_dirs),
                "bad_files": [p.name for p in bad_files],
                "bad_dirs": [p.name for p in bad_dirs],
            },
            "temp_orphans": {
                "total": orphan_total,
                "top_level": len(orphans["top_orphans"]),
                "codex_rotation": len(orphans["codex_rotation_tmps"]),
                "codex_commands": len(orphans["codex_old_commands"]),
            },
            "runtime_venv": {
                "checked": bool(venv_health["checked"]),
                "version_ok": bool(venv_health["version_ok"]),
                "rumps_appkit_ok": bool(venv_health["rumps_appkit_ok"]),
                "error": venv_health["error"] or None,
            },
            "v12_diagnostics": {
                "history_conflicts_count": int(v12_diag["history_conflicts_count"]),
                "tls_cert_slots": [s for s, _a in v12_diag["tls_cert_slots"]],
                "org_oauth_slots": [s for s, _a in v12_diag["org_oauth_slots"]],
                "setup_token_no_usage": [s for s, _a in v12_diag["setup_token_no_usage"]],
                "cswap_version": v12_diag["cswap_version"],
                "cswap_below_120": bool(v12_diag["cswap_outdated"]),
                "cswap_below_130": _is_cswap_below_130(v12_diag["cswap_version"]),
                "priority_all_zero": bool(v12_diag["priority_all_zero"]),
            },
            "update_available": bool(getattr(upd_info, "update_available", False)) if upd_info else False,
            "latest_version": getattr(upd_info, "latest_version", None) if (upd_info and getattr(upd_info, "update_available", False)) else None,
            "setup_readiness": readiness,
            "reset_radar": _radar_to_json(doctor_radar, now_ts=now_ts) if doctor_radar is not None else None,
            "machine": _capacity_doctor_json(cap_view),
        }
        print(json.dumps(payload, indent=2))
        return 1 if (strict and issues) else 0

    _print_banner()
    print(f"{BOLD}{ORANGE}━━━ 🩺 BELKINS FABLE & AUTO-SWITCH DOCTOR ━━━{RESET}\n")

    if do_fix:
        print(f"  {BOLD}{GREEN}Auto-Heal (--fix):{RESET}")
        if fixes_applied:
            for item in fixes_applied:
                print(f"    {GREEN}✓{RESET} {item}")
        else:
            print(f"    {GREEN}✓{RESET} Nothing needed fixing — all auto-healable settings are already optimal.")
        print()

    # Section 1: Autoswitch Policy
    print(f"  {BOLD}{CYAN}1. Auto-Switch Policy ({policy['path']}){RESET}")
    en_txt = f"{GREEN}ON{RESET}" if policy["enabled"] else f"{GOLD}OFF{RESET}"
    mdl_txt = f"{GREEN}{policy['model']}{RESET}" if policy["model"] else f"{RED}unset{RESET}"
    wk_val = policy["weeklyThreshold"]
    wk_txt = (
        f"{RED}unset{RESET}"
        if wk_val is None
        else (f"{RED}{wk_val:.0f}%{RESET}" if wk_val >= 92.0 else f"{GREEN}{wk_val:.0f}%{RESET}")
    )
    iv_val = policy["intervalSeconds"]
    iv_txt = f"{RED}{iv_val:.0f}s{RESET}" if iv_val > 30.0 else f"{GREEN}{iv_val:.0f}s{RESET}"
    cd_val = policy["cooldownSeconds"]
    cd_txt = f"{RED}{cd_val:.0f}s{RESET}" if cd_val >= 300.0 else f"{GREEN}{cd_val:.0f}s{RESET}"
    hy_val = policy["hysteresisPct"]
    hy_txt = f"{RED}{hy_val:.0f}%{RESET}" if hy_val < 10.0 else f"{GREEN}{hy_val:.0f}%{RESET}"
    fg_txt = f"{GREEN}ON{RESET}" if fable_guard else f"{RED}OFF{RESET}"
    strat_txt = f"{CYAN}{policy['strategy']}{RESET}"

    print(
        f"     enabled={en_txt}  │  strategy={strat_txt}  │  threshold={policy['threshold']:.0f}%  │  weeklyThreshold={wk_txt}  │  model={mdl_txt}"
    )
    print(
        f"     intervalSeconds={iv_txt}  │  cooldownSeconds={cd_txt}  │  hysteresisPct={hy_txt}  │  Fable Guard={fg_txt}"
    )
    if burn_rate is not None and burn_rate > 0:
        eta_s = f" (~{burn_eta:.0f}m to wall)" if burn_eta is not None and burn_eta > 0 else ""
        print(f"     {CYAN}⚡ Live Fable burn:{RESET} {burn_rate:.2f}%/min{eta_s}")
    for warn in policy_warnings:
        print(f"     {GOLD}⚠ {warn}{RESET}")
    if v12_diag["priority_all_zero"]:
        print(
            f"     {GOLD}⚠ autoswitch.strategy is 'priority-consume-first' but all accounts have priority 0 — "
            f"run `bswap priority <slot> <tier>` to assign priority tiers{RESET}"
        )
    if not fable_guard:
        print(f"     {RED}⚠ belkins_fable_guard is OFF — run `bswap doctor --fix` or `bswap fable-guard on`{RESET}")
    if not policy_warnings and fable_guard and not v12_diag["priority_all_zero"]:
        print(f"     {GREEN}✓ Optimal Fable-safe auto-switch policy active{RESET}")
    print()

    # Section 2: Fleet Fable Capability Table
    print(f"  {BOLD}{CYAN}2. Fleet Fable Capability Table{RESET}")
    if not row_list:
        msg = source_error or "no Claude accounts registered or claude-swap unavailable"
        print(f"     {DIM}No live Claude accounts available ({msg}).{RESET}")
    else:
        ready_cnt = 0
        low_cnt = 0
        no_fable_cnt = 0
        slot_prios = v12_diag["priorities"]
        for r in row_list:
            status_lbl, color, detail = _classify_fable_slot(
                r, sentinels, fable_guard=fable_guard, weekly_threshold=effective_wk
            )
            if status_lbl == "FABLE READY":
                ready_cnt += 1
            elif status_lbl == "FABLE LOW/CAPPED":
                low_cnt += 1
            elif status_lbl.startswith("NO FABLE"):
                no_fable_cnt += 1
            active_mark = f"{GREEN}●{RESET}" if r.is_active else " "
            safe_alias = _sanitize_alias(r.alias, vendor=VENDOR_CLAUDE, slot=r.slot)
            p_tier = slot_prios.get(r.slot, 0)
            prio_tag = f" {CYAN}[P{p_tier}]{RESET}" if p_tier > 0 else ""
            print(
                f"    {active_mark} #{r.slot:<2} {BOLD}{safe_alias:<18}{RESET}{prio_tag} "
                f"{color}[{status_lbl}]{RESET}  {DIM}{detail}{RESET}"
            )
        print(
            f"     {DIM}Summary: {ready_cnt} FABLE READY · {low_cnt} FABLE LOW/CAPPED · {no_fable_cnt} NO FABLE{RESET}"
        )
    print()

    # Section 3: Live Claude Session Health & Shims
    print(f"  {BOLD}{CYAN}3. Live Claude Session Health & Shims{RESET}")
    if not session_records:
        print(f"     {DIM}No live interactive Claude Code sessions detected.{RESET}")
    else:
        for rec in session_records:
            cur_lbl = f"#{rec['slot']} ({rec['alias']})" if rec["alias"] else f"#{rec['slot']}"
            if rec["latched_credits"]:
                badge = f"{RED}⚡ LATCHED (credits){RESET}"
            elif rec["hit_rate_limit"]:
                badge = f"{RED}⏱ RATE LIMITED{RESET}"
            elif rec["pinned"]:
                badge = f"{CYAN}📌 PINNED{RESET}"
            elif rec["org_shifted"]:
                badge = f"{GOLD}⚠ ORG SHIFTED{RESET}"
            else:
                badge = f"{GREEN}● HEALTHY{RESET}"
            print(
                f"     PID {rec['pid']:<6} {BOLD}{rec['workspace']:<18}{RESET} "
                f"[{(rec['status'] or '—'):<7}] {badge}  slot={cur_lbl}"
            )
            if rec["recovery_cmd"]:
                print(
                    f"        {GOLD}↳ Recovery (run /exit then paste):{RESET} {ORANGE}{rec['recovery_cmd']}{RESET}"
                )

    live_followers = sum(1 for rec in session_records if not rec["pinned"])
    shim_badge = (
        f"{GREEN}INSTALLED{RESET}" if shims["installed"] else f"{DIM}NOT INSTALLED{RESET}"
    )
    path_badge = (
        f"{GREEN}ACTIVE on PATH{RESET}" if shims["in_path"] else f"{GOLD}not on PATH{RESET}"
    )
    print(f"     bswap shim: {shim_badge} ({path_badge})  │  live followers: {live_followers}")
    if live_followers > 0 and not shims["installed"] and not dialog_off_enabled:
        print(
            f"       {GOLD}Tip: {live_followers} live follower(s) active with account_dialog_off OFF — "
            f"run `bswap shim on` for automatic per-session isolation{RESET}"
        )
    elif not shims["installed"]:
        print(f"       {DIM}Tip: run `bswap shim on` for automatic per-session org isolation{RESET}")
    for line in _doctor_ownership_lines(ownership_kinds):
        print(f"     {GOLD}⚠ {line}{RESET}")

    hooks_badge = (
        f"{GREEN}INSTALLED{RESET} ({', '.join(hooks_info['events'])})"
        if hooks_info["installed"]
        else f"{DIM}NOT INSTALLED{RESET}"
    )
    print(f"     bswap hooks: {hooks_badge}")
    if not hooks_info["installed"]:
        print(f"       {DIM}Tip: run `bswap hooks on` for PreCompact & SessionStart(compact) visibility{RESET}")

    cc_ver_lbl = claude_ver or "not found"
    sup_lbl = (
        f"{GREEN}supported{RESET}"
        if dialog_off_supported
        else f"{GOLD}requires >= {_hooks_mod.MIN_CLAUDE_CODE_VERSION_ACCOUNT_DIALOG_OFF}{RESET}"
    )
    opt_lbl = f"{GOLD}ON (opt-in){RESET}" if dialog_off_enabled else f"{GREEN}OFF (default){RESET}"
    print(
        f"     Claude Code: {cc_ver_lbl}  │  CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG: {sup_lbl}  │  opt-in: {opt_lbl}"
    )
    if readiness["ready"]:
        print(
            f"     {GREEN}✓ Setup readiness: {readiness['score']}/{readiness['total']} recommended protections active{RESET}"
        )
    else:
        n_miss = len(readiness["missing"])
        noun = "protection" if n_miss == 1 else "protections"
        print(
            f"     {GOLD}Setup readiness: {readiness['score']}/{readiness['total']}{RESET} "
            f"{DIM}(missing: {', '.join(readiness['missing'])}){RESET}"
        )
        print(
            f"       {GOLD}Run 'bswap setup' to enable {n_miss} recommended {noun}{RESET}"
        )
    cdx_on = bool(readiness.get("optional", {}).get("codex_autoswitch"))
    print(f"     Codex auto-switch: {GREEN + 'ON' if cdx_on else DIM + 'OFF'}{RESET} {DIM}(optional){RESET}")
    print()

    # Section 4: Credit Cache, Runtime & Panel LaunchAgent
    print(f"  {BOLD}{CYAN}4. Credit Cache, Runtime & Panel LaunchAgent{RESET}")
    if stale_credit:
        print(
            f"     {RED}⚠ ~/.claude.json cachedExtraUsageDisabledReason={stale_reason}{RESET} "
            f"{DIM}(run `bswap doctor --fix` to clear){RESET}"
        )
    else:
        print(f"     {GREEN}✓ ~/.claude.json cachedExtraUsageDisabledReason: clean{RESET}")

    # v1.2 Check 1: history-conflicts/
    if v12_diag["history_conflicts_count"] > 0:
        print(
            f"     {GOLD}⚠ History conflicts: {v12_diag['history_conflicts_count']} quarantined transcript(s) in "
            f"{v12_diag['history_conflicts_dir']}{RESET} {DIM}(review or remove resolved copies){RESET}"
        )

    # v1.2 Check 2: tls-cert & oauth_not_allowed_for_organization
    if v12_diag["tls_cert_slots"]:
        slots_s = ", ".join(f"#{s} ({a})" for s, a in v12_diag["tls_cert_slots"])
        print(
            f"     {RED}⚠ TLS certificate error (tls-cert) on {slots_s}{RESET} "
            f"{DIM}— set SSL_CERT_FILE / corporate CA bundle and re-run install.sh (or check system truststore){RESET}"
        )
    if v12_diag["org_oauth_slots"]:
        slots_s = ", ".join(f"#{s} ({a})" for s, a in v12_diag["org_oauth_slots"])
        print(
            f"     {RED}⚠ Org OAuth blocked (oauth_not_allowed_for_organization) on {slots_s}{RESET} "
            f"{DIM}— ask your Claude org admin to allow OAuth usage polling or run `bswap disable <slot>`{RESET}"
        )

    # v1.2 Check 3: setup-token accounts lacking usage data
    if v12_diag["setup_token_no_usage"]:
        slots_s = ", ".join(f"#{s} ({a})" for s, a in v12_diag["setup_token_no_usage"])
        suggestions: list[str] = []
        if not v12_diag["header_probe_on"]:
            suggestions.append("bswap config set usage.headerProbe true")
        if not v12_diag["fable_probe_on"]:
            suggestions.append("bswap config set usage.fableProbe true")
        hint = " / ".join(suggestions) if suggestions else "usage.headerProbe / usage.fableProbe already enabled"
        print(
            f"     {GOLD}ℹ setup-token account(s) without usage data ({slots_s}){RESET} "
            f"{DIM}— opt in with: {hint}{RESET}"
        )

    # v1.2/v1.3 Check 4: claude-swap version (< 1.2.0 and < 1.3.0) + 429 requestLog tip
    cswap_ver = v12_diag["cswap_version"]
    cswap_ver_tuple = _parse_semver(cswap_ver)
    if v12_diag["cswap_outdated"]:
        print(
            f"     {GOLD}⚠ claude-swap v{cswap_ver} installed (< 1.2.0){RESET} "
            f"{DIM}— run `bswap update` (or `uv tool upgrade claude-swap`) for login-loss hardening, priority tiers & weekly-first rotation{RESET}"
        )
    elif cswap_ver and _is_cswap_below_130(cswap_ver):
        print(
            f"     {GOLD}ℹ claude-swap v{cswap_ver} installed (< 1.3.0){RESET} "
            f"{DIM}— run `bswap update` for non-disruptive `bswap login` & 40% threshold floor{RESET}"
        )
    elif cswap_ver:
        print(f"     {GREEN}✓ claude-swap v{cswap_ver}{RESET}")

    if (
        v12_diag.get("rate_limited_429_slots")
        and not v12_diag.get("request_log_on")
        and (cswap_ver_tuple is None or cswap_ver_tuple >= (1, 3, 0))
    ):
        slots_s = ", ".join(f"#{s} ({a})" for s, a in v12_diag["rate_limited_429_slots"])
        print(
            f"     {GOLD}ℹ HTTP 429 usage-poll throttling on {slots_s}{RESET} "
            f"{DIM}— tip: run `bswap config set usage.requestLog true` to capture paste-safe request IDs{RESET}"
        )

    if venv_health["checked"]:
        if venv_health["version_ok"] and venv_health["rumps_appkit_ok"]:
            print(f"     {GREEN}✓ Menu-bar runtime venv: Python >= 3.12 · rumps & AppKit OK{RESET}")
        else:
            print(
                f"     {RED}⚠ Menu-bar runtime venv: {venv_health['error']}{RESET} "
                f"{DIM}(run `bswap doctor --fix` or `install.sh`){RESET}"
            )

    la_color = GREEN if la_state == "running" else (DIM if la_state == "skipped" else GOLD)
    la_icon = "✓" if la_state == "running" else ("·" if la_state == "skipped" else "⚠")
    print(f"     {la_color}{la_icon} LaunchAgent (com.cc-usage-widget): {la_state} — {la_detail}{RESET}")
    for p_issue in plist_info.get("issues", []):
        print(f"     {GOLD}⚠ {p_issue}{RESET}")
    if home_ops_allowed and (launchers_info["stale_bswap"] or launchers_info["stale_belkins"]):
        print(f"     {GOLD}⚠ CLI launchers drifted: {'; '.join(launchers_info['reasons'])} (run `bswap doctor --fix`){RESET}")
    if home_ops_allowed and not launchers_info["in_path"]:
        print(
            f"     {GOLD}ℹ {launchers_info['bin_dir']} is not on PATH — add `export PATH=\"$HOME/.local/bin:$PATH\"` to ~/.zshrc{RESET}"
        )
    if rival_plist_present:
        print(
            f"     {RED}⚠ Rival LaunchAgent {_RIVAL_LAUNCH_AGENT_LABEL}.plist detected — run `bswap doctor --fix` to unload{RESET}"
        )
    if rival_actors:
        print(f"     {GOLD}⚠ Running rival cswap actor(s): {', '.join(rival_actors)}{RESET}")

    if bad_files or bad_dirs:
        print(
            f"     {RED}⚠ Permissions: {len(bad_files)} file(s) and {len(bad_dirs)} dir(s) readable by group/others "
            f"(run `bswap doctor --fix` to tighten to 0600/0700){RESET}"
        )
    if orphan_total > 0:
        print(
            f"     {GOLD}⚠ Temp orphans: {orphan_total} stale temp/login file(s) (run `bswap doctor --fix` to sweep){RESET}"
        )
    if codex_relogin_rows:
        for r in codex_relogin_rows:
            a_lbl = _sanitize_alias(r.alias, vendor=VENDOR_CODEX, slot=r.slot)
            note = _scrub_emails(str(getattr(r, "attention_note", "") or "relogin"))
            print(
                f"     {RED}⚠ Codex account `{a_lbl}` ({note}) — run `bswap codex login {a_lbl}`{RESET}"
            )
    if codex_pending:
        print(f"     {GOLD}ℹ Pending Codex login(s) in codex-accounts/new-* — run `bswap doctor --fix` or `bswap codex adopt --replace`{RESET}")
    if agy_health["is_symlink"] or agy_health["malformed"] or agy_health["bad_perms"]:
        reasons = []
        if agy_health["is_symlink"]:
            reasons.append("symlink refused")
        if agy_health["malformed"]:
            reasons.append("malformed JSON")
        if agy_health["bad_perms"]:
            reasons.append("mode != 0600")
        print(f"     {RED}⚠ Antigravity key ({agy_health['path']}): {', '.join(reasons)}{RESET}")
    if upd_info is not None and getattr(upd_info, "update_available", False) and getattr(upd_info, "latest_version", None):
        print(
            f"     {CYAN}⬆ Update available: {APP_BRAND} v{upd_info.latest_version} — run `bswap update`{RESET}"
        )

    if doctor_radar is not None:
        print(_format_doctor_radar_line(doctor_radar))
    print()

    # Section 5: Machine (Capacity), and one line for worktrees (SPEC-CAPACITY 14; never an issue)
    _print_capacity_doctor_section(cap_view)
    if swiftbar["installed"]:
        # Not an issue: the plugin still works. Two "+N" figures computed two ways disagree,
        # so the panel's replaces it (SPEC-CAPACITY 8).
        print(f"     {DIM}{_swiftbar_plugin_line(swiftbar)}{RESET}")
    _print_worktrees_doctor_line(_worktrees_doctor_view())
    print()

    # Final verdict
    if issues:
        fix_hint = "" if do_fix else f"  Run {ORANGE}bswap doctor --fix{RESET} to auto-heal policy, permissions, LaunchAgent & Fable Guard."
        print(f"  {GOLD}⚠ Doctor found {len(issues)} item(s) needing attention.{RESET}{fix_hint}\n")
    else:
        print(f"  {GREEN}✓ All Fable 5.2 & Auto-Switch health checks passed!{RESET}\n")
    return 1 if (strict and issues) else 0


def _cmd_best(args: list[str]) -> int:
    """Switch to the healthiest Claude account honoring Fable Guard, same-org affinity & perishable quota."""
    from . import accounts, fleet

    dry_run = "--dry-run" in args or "-n" in args
    bdir = _backup_dir()
    fable_guard = _fable_guard_enabled()

    src: Any = None
    row_list: list[AccountRow] = []
    sentinels: dict[int, str] = {}
    active: AccountRow | None = None
    try:
        src = accounts.create_account_source()
        src.refresh(force=False)
        row_list = [r for r in src.rows() if r.slot >= 0 and r.vendor == VENDOR_CLAUDE]
        sentinels = src.sentinels() if callable(getattr(src, "sentinels", None)) else {}
        active = src.active()
    except Exception:
        row_list = []

    if not row_list:
        accounts.record_cli_switch_marker(bdir, "*")
        return _run_cswap(["switch", "--strategy", "best", *args], show_banner=True)

    identities = fleet.account_identities(bdir)
    active_slot = active.slot if active else None

    # Determine same-org preference: workspace thinking org first, else active seat's org.
    prefer_org: str | None = None
    if identities:
        try:
            owner_slot, _shifted = fleet.detect_workspace_owner_slot(
                Path.cwd(), identities, current_slot=active_slot
            )
            if owner_slot is not None:
                prefer_org = identities.get(owner_slot, ("", ""))[1] or None
        except Exception:
            prefer_org = None
        if not prefer_org and active_slot is not None:
            prefer_org = identities.get(active_slot, ("", ""))[1] or None

    # Parse watched per-model limits
    models: tuple[str, ...] = ("all",)
    try:
        mdl_fn = getattr(src, "autoswitch_model", None)
        raw_mdl = str(mdl_fn() or "").strip() if callable(mdl_fn) else "all"
        if raw_mdl:
            models = tuple(m.strip() for m in raw_mdl.split(",") if m.strip()) or ("all",)
        else:
            models = ()
    except Exception:
        models = ("all",)

    fleet_has_fable = accounts.fleet_has_fable_accounts(row_list, sentinels=sentinels)
    enforce_fable = fable_guard and fleet_has_fable

    candidate_pool = (
        [r for r in row_list if not accounts.row_lacks_fable_quota(r)]
        if enforce_fable
        else list(row_list)
    )
    best_row = accounts.harvest_best_slot(
        candidate_pool,
        sentinels=sentinels,
        identities=identities,
        prefer_org=prefer_org,
        models=models,
        require_fable_if_fleet_has_it=enforce_fable,
        allow_scoped_fallback=False,
    )
    used_scoped_fallback = False
    if best_row is None:
        fallback_row = accounts.harvest_best_slot(
            candidate_pool,
            sentinels=sentinels,
            identities=identities,
            prefer_org=prefer_org,
            models=models,
            require_fable_if_fleet_has_it=enforce_fable,
            allow_scoped_fallback=True,
        )
        other_general_ready = any(
            (active is None or r.slot != active.slot)
            and r.slot >= 0
            and not r.disabled
            and r.switchable
            and not bool(getattr(r, "plan_expired", False))
            and not r.attention_note
            and r.slot not in sentinels
            and (
                0.0
                if accounts._row_window_expired(r, "five_hour")
                else float(r.five_hour_pct or 0.0)
            )
            < 100.0
            and (
                0.0
                if accounts._row_window_expired(r, "seven_day")
                else float(r.seven_day_pct or 0.0)
            )
            < 100.0
            for r in candidate_pool
        )
        # Engage 5h/7d fallback when another switchable seat has 5h/7d room
        # (either switching to it, or confirming active is already best among peers).
        if fallback_row is not None and (
            active is None or fallback_row.slot != active.slot or other_general_ready
        ):
            best_row = fallback_row
            used_scoped_fallback = True

    # Identify any healthy non-Fable seat(s) with higher 7d headroom skipped by Fable Guard.
    skipped_non_fable: list[AccountRow] = []
    if enforce_fable:
        best_wk_used = 100.0
        if best_row is not None:
            f_pct, _ = _fable_pct_and_reset(best_row)
            sd_pct = float(best_row.seven_day_pct or 0.0)
            best_wk_used = sd_pct if used_scoped_fallback else max(sd_pct, f_pct if f_pct is not None else 0.0)
        unfiltered = accounts.harvest_best_slot(
            row_list,
            sentinels=sentinels,
            identities=identities,
            prefer_org=prefer_org,
            models=models,
            require_fable_if_fleet_has_it=False,
            allow_scoped_fallback=used_scoped_fallback,
        )
        for r in row_list:
            if not accounts.row_lacks_fable_quota(r):
                continue
            if r.disabled or not r.switchable or r.attention_note or r.slot in sentinels:
                continue
            r_sd = float(r.seven_day_pct or 0.0)
            r_fh = float(r.five_hour_pct or 0.0)
            if r_fh >= 100.0 or r_sd >= 100.0:
                continue
            if best_row is None or r_sd < best_wk_used or (unfiltered is not None and unfiltered.slot == r.slot):
                skipped_non_fable.append(r)

    _print_banner()
    if skipped_non_fable:
        parts = []
        for sr in skipped_non_fable:
            sd_free = max(0.0, 100.0 - float(sr.seven_day_pct or 0.0))
            parts.append(f"#{sr.slot} {sr.alias} ({sr.plan_type or 'non-Fable'} · 7d {sd_free:.0f}% free)")
        print(
            f"  {GOLD}🛡️  Fable Guard skipped higher-7d non-Fable seat(s):{RESET} {', '.join(parts)} "
            f"{DIM}(no included Fable allowance){RESET}"
        )

    if best_row is None:
        if enforce_fable:
            print(
                f"  {RED}✗ No healthy Fable-capable Claude account available.{RESET} "
                f"{DIM}(Non-Fable seats skipped by Fable Guard; run `bswap fable-guard off` or `bswap <slot>` to override.){RESET}",
                file=sys.stderr,
            )
        else:
            print(f"  {RED}✗ No healthy Claude account available to switch to.{RESET}", file=sys.stderr)
        return 1

    f_pct, f_reset = _fable_pct_and_reset(best_row)
    if used_scoped_fallback:
        quota_desc = (
            f"7d {max(0.0, 100.0 - float(best_row.seven_day_pct or 0.0)):.0f}% free · "
            f"5h {float(best_row.five_hour_pct or 0.0):.0f}% (5h/7d fallback — Fable 100% fleet-wide)"
        )
    else:
        quota_desc = (
            f"Fable {max(0.0, 100.0 - f_pct):.0f}% free · 5h {float(best_row.five_hour_pct or 0.0):.0f}%"
            if f_pct is not None
            else f"7d {max(0.0, 100.0 - float(best_row.seven_day_pct or 0.0)):.0f}% free · 5h {float(best_row.five_hour_pct or 0.0):.0f}%"
        )
    reasons: list[str] = []
    if prefer_org and identities.get(best_row.slot, ("", ""))[1] == prefer_org:
        reasons.append("same-org")
    try:
        hrs_left = accounts._hours_until_reset_label(
            best_row.seven_day_resets_at, dt.datetime.now().timestamp()
        )
        rem_wk = max(0.0, 100.0 - float(best_row.seven_day_pct or 0.0))
        if hrs_left is not None and 0.0 < hrs_left <= 48.0 and rem_wk >= 15.0:
            reasons.append("perishable-quota priority")
    except Exception:
        pass
    reason_suffix = f" ({', '.join(reasons)})" if reasons else ""

    if active is not None and best_row.slot == active.slot:
        print(
            f"  {GREEN}✓ Already on the best {'Fable-capable ' if enforce_fable else ''}account: "
            f"Slot #{best_row.slot} ({best_row.alias}){RESET}  {DIM}[{quota_desc}]{reason_suffix}{RESET}"
        )
        return 0

    if dry_run:
        print(
            f"  {CYAN}→ Would switch to Slot #{best_row.slot} ({best_row.alias}){RESET}  "
            f"{DIM}[{quota_desc}]{reason_suffix}{RESET}"
        )
        return 0

    accounts.record_cli_switch_marker(bdir, str(best_row.slot))
    ok = bool(src.switch_to(str(best_row.slot)))
    if not ok:
        err = getattr(src, "last_error", None) or "switch failed"
        print(f"  {RED}✗ Failed to switch to Slot #{best_row.slot} ({best_row.alias}): {err}{RESET}", file=sys.stderr)
        return 1

    _notify_panel_wake(("accounts",))
    print(
        f"  {GREEN}✓ Switched to Slot #{best_row.slot} ({best_row.alias}){RESET}  "
        f"{DIM}[{quota_desc}]{reason_suffix}{RESET}"
    )
    return 0


def _cmd_sessions(args: list[str]) -> int:
    """Inspect active Claude Code sessions, their Preserved-Thinking organization owner, and optionally auto-fix/pin."""
    from . import accounts, fleet

    do_fix = "--fix" in args or "fix" in args
    bdir = _backup_dir()
    fable_guard = _fable_guard_enabled()

    # Read-only inspection never mutates settings.json; only --fix / fix-thinking writes policy.
    policy_updated = _ensure_optimal_autoswitch_policy(bdir) if do_fix else False
    identities = fleet.account_identities(bdir)
    src = accounts.create_account_source()
    src.refresh(force=False)
    row_list = list(src.rows())
    rows = {r.slot: r for r in row_list}
    sentinels = src.sentinels() if callable(getattr(src, "sentinels", None)) else {}
    active = src.active()
    active_slot = active.slot if active else None
    fleet_has_fable = accounts.fleet_has_fable_accounts(row_list, sentinels=sentinels)
    enforce_fable = fable_guard and fleet_has_fable

    snap = _safe_fleet(fleet.collect(backup_dir=bdir, active_slot=active_slot))
    _print_banner()
    print(f"  {BOLD}{ORANGE}🛡️  BELKINS PRESERVED-THINKING & SESSION QUALITY DIAGNOSTIC{RESET}")
    if policy_updated:
        print(
            f"  {GREEN}✓ Upgraded autoswitch policy: model → all (Fable/Opus/Sonnet), "
            f"weeklyThreshold → 88.0%, cooldown → 120s, interval → 30s, hysteresis → 10.0%{RESET}"
        )
    else:
        print(f"  {GREEN}✓ Thinking Guard: ACTIVE (concurrency-scaled busy hold · all per-model windows tracked){RESET}")
    print()

    if not snap.sessions:
        print(f"  {DIM}No live interactive Claude Code sessions detected.{RESET}")
        return 0

    # (session, owner slot, mismatch, asking, thinking dropped, owner was guessed)
    resolved_owners: list[tuple[Any, int | None, bool, bool, bool, bool]] = []
    for s in snap.sessions:
        cwd_p = Path(s.cwd) if s.cwd else Path.cwd()
        is_asking = bool(getattr(s, "awaiting_account_choice", False))
        is_thinking_dropped = bool(getattr(s, "thinking_dropped", False))
        acct_shifted = bool(getattr(s, "account_shifted", False))
        owner_guessed = False
        if s.pinned:
            owner_slot = s.slot
            mismatch = False
        else:
            owner_slot = getattr(s, "owner_account_slot", None)
            if owner_slot is None:
                owner_slot = s.owner_slot
            mismatch = bool(s.org_shifted or acct_shifted)
            if owner_slot is None and identities:
                owner_slot, det_mismatch = fleet.detect_workspace_owner_slot(
                    cwd_p, identities, current_slot=s.slot, pid=s.pid
                )
                owner_guessed = owner_slot is not None
                mismatch = mismatch or det_mismatch
        resolved_owners.append((s, owner_slot, mismatch, is_asking, is_thinking_dropped, owner_guessed))

    # Restore moves the global login, so it is gated by fleet's ONE "every follower has the
    # same owner" rule (the panel's too): recorded owners only, never the newest-transcript
    # guess above (which only labels a row, marked as a guess, and writes nothing), sdk-*
    # helpers excluded, and a session record that could not be read counts as a follower of
    # unknown owner.
    follower_owner_counts = fleet.followers_by_owner(
        snap.sessions, unreadable=fleet.unreadable_records(getattr(snap, "notes", ()) or ())
    )
    total_followers = sum(follower_owner_counts.values())
    if total_followers > 0:
        parts: list[str] = []
        for idx_p, (o_slot, cnt) in enumerate(
            sorted(
                follower_owner_counts.items(),
                key=lambda kv: (-kv[1], kv[0] if kv[0] is not None else 10**9),
            )
        ):
            o_lbl = f"#{o_slot}" if o_slot is not None else "unknown"
            if idx_p == 0:
                word = "follower" if cnt == 1 else "followers"
                parts.append(f"{cnt} {word} on {o_lbl}")
            else:
                parts.append(f"{cnt} on {o_lbl}")
        print(f"  {BOLD}Followers:{RESET} {' · '.join(parts)}")
        print()

    # The sessions on screen by id, for "copied from" (SPEC 18.4): a parent that is not listed
    # here is not named, since its name could not be checked against a live row.
    listed_by_id = {
        str(getattr(s, "session_id", "") or "").strip(): s
        for s in snap.sessions
        if str(getattr(s, "session_id", "") or "").strip()
    }

    known_follower_owners = {k for k in follower_owner_counts if k is not None}
    unanimous_follower_owner: int | None = (
        next(iter(known_follower_owners))
        if total_followers > 0 and len(known_follower_owners) == 1 and None not in follower_owner_counts
        else None
    )
    mixed_follower_owners = total_followers > 0 and unanimous_follower_owner is None

    org_weights: dict[str, int] = {}
    mismatch_count = 0
    latched_sessions: list[tuple[Any, str, int | None]] = []
    skipped_non_fable_owners: set[int] = set()
    pinned_workspaces: set[str] = set()
    guessed_workspaces: set[str] = set()
    pin_max_pct, _pin_min_eta = _pinned_admission_limits()
    for s, owner_slot, mismatch, is_asking, is_thinking_dropped, owner_guessed in resolved_owners:
        cwd_p = Path(s.cwd) if s.cwd else Path.cwd()
        short_w = cwd_p.name or s.cwd
        is_latched = bool(getattr(s, "latched_credits", False))
        is_rate_limited = bool(getattr(s, "hit_rate_limit", False))
        sess_id = str(getattr(s, "session_id", "") or "").strip()

        owner_row = rows.get(owner_slot) if owner_slot is not None else None
        owner_lbl = f"#{owner_slot} ({owner_row.alias})" if owner_row else (f"#{owner_slot}" if owner_slot else "unknown")
        if owner_guessed:
            # From the newest transcript in the folder, which may be another session's.
            owner_lbl = f"{owner_lbl} {DIM}(guess){RESET}"
        cur_row = rows.get(s.slot) if s.slot is not None else None
        cur_lbl = f"#{s.slot} ({cur_row.alias})" if cur_row else f"#{s.slot}"
        if mismatch:
            mismatch_count += 1
        if fleet.is_interactive_follower(s) and owner_slot is not None:
            owner_org = identities.get(owner_slot, ("", ""))[1]
            if owner_org:
                weight = 3 if (s.status or "").lower() == "busy" else 1
                org_weights[owner_org] = org_weights.get(owner_org, 0) + weight

        extra_badges: list[str] = []
        if is_asking:
            extra_badges.append(f"{GOLD}ASKING{RESET}")
        if is_thinking_dropped:
            extra_badges.append(f"{RED}THINKING{RESET}")

        if is_latched:
            mode_badge = f"{RED}⚡ LATCHED (credits){RESET}"
            rec_cmd = _resume_command(s.cwd, sess_id, owner_slot=owner_slot)
            latched_sessions.append((s, rec_cmd, owner_slot))
        elif is_rate_limited:
            mode_badge = f"{RED}⏱ RATE LIMITED{RESET}"
        elif s.pinned:
            mode_badge = f"{CYAN}📌 PINNED{RESET}"
        elif is_asking:
            mode_badge = f"{GOLD}⚠ ASKING{RESET}"
            extra_badges = [b for b in extra_badges if "ASKING" not in b]
        elif is_thinking_dropped:
            mode_badge = f"{RED}⚠ THINKING{RESET}"
            extra_badges = [b for b in extra_badges if "THINKING" not in b]
        elif mismatch:
            mode_badge = f"{GOLD}⚠ ORG SHIFTED{RESET}"
        else:
            mode_badge = f"{GREEN}● MATCHED{RESET}"
        extra_str = ("  " + " ".join(extra_badges)) if extra_badges else ""
        # A status the session did not report is a dash, never "idle": idle is a reading, and
        # a session that said nothing may be busy (SPEC 18.4, the honesty rule).
        status_word = str(s.status or "").strip() or "-"
        print(f"  PID {s.pid:<6} {BOLD}{short_w:<18}{RESET} [{status_word:<7}] {mode_badge}{extra_str}  cur={cur_lbl}  owner={owner_lbl}")
        parent_name = _sessions_parent_name(s, listed_by_id)
        if parent_name:
            print(f"    {DIM}copied from {parent_name}{RESET}")
        if is_latched:
            alt_pool = [
                r for r in row_list
                if r.slot != owner_slot and (not enforce_fable or not accounts.row_lacks_fable_quota(r))
            ]
            best_alt = accounts.harvest_best_slot(
                alt_pool,
                sentinels=sentinels,
                identities=identities,
                require_fable_if_fleet_has_it=enforce_fable,
                allow_scoped_fallback=True,
            )
            print(f"    {GOLD}↳ Run /exit then resume:{RESET} {ORANGE}{rec_cmd}{RESET}")
            _print_latched_recovery_options(
                session_id=sess_id,
                owner_slot=owner_slot,
                owner_row=owner_row,
                best_alt=best_alt,
                max_pct=pin_max_pct,
            )

        if (not s.pinned) and owner_slot is not None and enforce_fable and owner_row is not None and accounts.row_lacks_fable_quota(owner_row):
            skipped_non_fable_owners.add(owner_slot)

        # A guessed owner is never pinned: the mapping would lock every later `bswap claude`
        # in this folder to whichever organization wrote the folder's newest transcript
        # (re-read CONSIDER, 5 Dec 2026).
        if (
            do_fix
            and (not s.pinned)
            and owner_slot is not None
            and not owner_guessed
            and s.cwd
            and "/private/tmp/" not in s.cwd
        ):
            if enforce_fable and owner_row is not None and accounts.row_lacks_fable_quota(owner_row):
                skipped_non_fable_owners.add(owner_slot)
            else:
                ident = identities.get(owner_slot)
                if ident and s.cwd not in pinned_workspaces:
                    try:
                        fleet.set_mapping(bdir, s.cwd, ident[0], ident[1])
                        pinned_workspaces.add(s.cwd)
                    except Exception:
                        pass
        elif do_fix and (not s.pinned) and owner_guessed and s.cwd:
            guessed_workspaces.add(s.cwd)

    if pinned_workspaces:
        print(f"\n  {GREEN}✓ Pinned {len(pinned_workspaces)} workspace(s) to their current thinking organization for future `bswap claude` launches.{RESET}")
    unpinned_guesses = guessed_workspaces - pinned_workspaces
    if unpinned_guesses:
        print(
            f"  {DIM}Not pinned: {len(unpinned_guesses)} workspace(s) whose owner is only a guess from the "
            f"newest transcript there (marked guess above).{RESET}"
        )

    best_owner: AccountRow | None = None
    active_org = identities.get(active_slot, ("", ""))[1] if active_slot is not None else ""
    scoped_fallback_active = bool(
        accounts.fleet_exhausted_scoped_models(
            row_list,
            sentinels=sentinels,
            require_fable_if_fleet_has_it=enforce_fable,
        )
    )
    # Offer/execute global-login restore ONLY when all live followers unanimously share one owner
    # (never stranding followers started under another owner!).
    if unanimous_follower_owner is not None:
        u_row = rows.get(unanimous_follower_owner)
        if u_row is not None:
            if enforce_fable and accounts.row_lacks_fable_quota(u_row):
                skipped_non_fable_owners.add(u_row.slot)
            elif _slot_is_healthy_for_session(
                u_row,
                sentinels,
                fleet_rows=row_list,
                fable_guard=fable_guard,
                ignore_scoped=scoped_fallback_active,
            ):
                best_owner = u_row
    elif not mixed_follower_owners:
        for cand_org, _cnt in sorted(org_weights.items(), key=lambda kv: kv[1], reverse=True):
            if cand_org == active_org and _slot_is_healthy_for_session(
                active,
                sentinels,
                fleet_rows=row_list,
                fable_guard=fable_guard,
                ignore_scoped=scoped_fallback_active,
            ):
                best_owner = active
                break
            same_org_rows = [
                r for r in row_list
                if identities.get(r.slot, ("", ""))[1] == cand_org
                and _slot_is_healthy_for_session(
                    r,
                    sentinels,
                    fleet_rows=row_list,
                    fable_guard=fable_guard,
                    ignore_scoped=scoped_fallback_active,
                )
            ]
            if enforce_fable:
                same_org_rows = [r for r in same_org_rows if not accounts.row_lacks_fable_quota(r)]
                for r in row_list:
                    if identities.get(r.slot, ("", ""))[1] == cand_org and accounts.row_lacks_fable_quota(r):
                        skipped_non_fable_owners.add(r.slot)
            cand = accounts.harvest_best_slot(
                same_org_rows,
                sentinels=sentinels,
                identities=identities,
                prefer_org=cand_org,
                require_fable_if_fleet_has_it=enforce_fable,
                allow_scoped_fallback=True,
            )
            if cand is not None and not (enforce_fable and accounts.row_lacks_fable_quota(cand)):
                best_owner = cand
                break

    if skipped_non_fable_owners:
        names = ", ".join(
            f"#{s} ({rows[s].alias})" if s in rows else f"#{s}" for s in sorted(skipped_non_fable_owners)
        )
        print(
            f"\n  {GOLD}🛡️  Fable Guard skipped restoring onto non-Fable seat(s): {names}{RESET} "
            f"{DIM}(no included Fable allowance){RESET}"
        )

    if mixed_follower_owners:
        print(
            f"\n  {GOLD}ℹ Restore held:{RESET} live followers span multiple owners, or an owner is unknown — moving global login would strand other followers. "
            f"Use {ORANGE}bswap shim on{RESET} or {ORANGE}bswap handoff <session>{RESET}."
        )
        if do_fix and (policy_updated or pinned_workspaces):
            _notify_panel_wake(("accounts", "settings"))
    elif best_owner is not None and best_owner.slot != active_slot:
        print()
        if do_fix:
            accounts.record_cli_switch_marker(bdir, str(best_owner.slot))
            src.switch_to(str(best_owner.slot))
            _notify_panel_wake(("accounts", "settings"))
            print(
                f"  {GREEN}✓ Restored global login to Slot #{best_owner.slot} ({best_owner.alias}) "
                f"so your active sessions regain their Preserved Thinking & Prompt Cache!{RESET}"
            )
        else:
            print(
                f"  {GOLD}💡 Tip:{RESET} [Restore #{best_owner.slot}] Run {ORANGE}bswap fix-thinking{RESET} to restore Slot #{best_owner.slot} ({best_owner.alias}) "
                f"and pin workspaces, or launch future terminals with {ORANGE}bswap claude{RESET} for 100% org isolation."
            )
    elif do_fix and (policy_updated or pinned_workspaces):
        _notify_panel_wake(("accounts", "settings"))
    elif mismatch_count > 0:
        if skipped_non_fable_owners:
            print(
                f"  {DIM}💡 Keeping Fable-safe global login Slot #{active_slot} ({active.alias if active else ''}); "
                f"launch separate workspaces with `{ORANGE}bswap claude{DIM}` for org isolation.{RESET}"
            )
        else:
            print(
                f"\n  {GREEN}✓ Global login Slot #{active_slot} ({active.alias if active else ''}) already matches your dominant busy sessions!{RESET}\n"
                f"  {DIM}💡 Launch separate workspaces with `{ORANGE}bswap claude{DIM}` so each project stays locked to its own slot.{RESET}"
            )
    elif not latched_sessions:
        print(f"\n  {GREEN}✓ All active sessions match their thinking organization!{RESET}")

    if latched_sessions:
        print(
            f"\n  {RED}⚡ {len(latched_sessions)} session(s) tripped Claude Code's usage-credits latch — "
            f"choose one of the two recovery options above.{RESET}"
        )
    return 0


def _sessions_parent_name(row: Any, listed_by_id: Mapping[str, Any]) -> str:
    """The name of the session *row* was copied from, when that session is among the listed
    ones: its own name, else its folder's name (the name this list prints for it). ``""``
    when the row carries no parent (``SessionRow.parent_session_id``, read with a default
    since another lane adds it), the parent is the row itself, or it is not listed."""
    parent_id = str(getattr(row, "parent_session_id", "") or "").strip()
    own_id = str(getattr(row, "session_id", "") or "").strip()
    if not parent_id or parent_id == own_id:
        return ""
    parent = listed_by_id.get(parent_id)
    if parent is None:
        return ""
    name = str(getattr(parent, "name", "") or "").strip()
    if name:
        return name
    cwd = str(getattr(parent, "cwd", "") or "")
    return Path(cwd).name if cwd else ""


def _pinned_admission_limits() -> tuple[float, float]:
    """Return ``(pinned_admission_max_pct, pinned_admission_min_eta_min)`` from widget settings."""
    from .contracts import SETTINGS_DEFAULTS, normalize_settings

    try:
        raw = _widget_settings_store().as_dict()
    except Exception:
        raw = {}
    norm = normalize_settings(raw)
    return (
        float(norm.get("pinned_admission_max_pct", SETTINGS_DEFAULTS["pinned_admission_max_pct"])),
        float(norm.get("pinned_admission_min_eta_min", SETTINGS_DEFAULTS["pinned_admission_min_eta_min"])),
    )


def _account_dialog_off_enabled() -> bool:
    """Whether the opt-in ``account_dialog_off`` setting is on (default False).

    Read only through SettingsStore, whose ``normalize_settings`` refuses a
    hand-edited ``"false"`` string; a store that cannot be read is OFF, because
    this opt-in loosens a guard and must never be assumed on."""
    try:
        return _widget_settings_store().get("account_dialog_off") is True
    except Exception:
        return False


def _set_account_dialog_off(enabled: bool) -> None:
    """Persist ``account_dialog_off`` through SettingsStore (its lock and normalization)."""
    settings_path = _data_home() / "settings.json"
    store = _widget_settings_store()
    store.set("account_dialog_off", bool(enabled))
    if not settings_path.is_file():
        store.save(force=True)


def _slot_burn_eta_minutes(src: Any, slot: int) -> float | None:
    """Read per-slot EWMA Fable burn ETA (minutes) from *src* without raising."""
    eta_fn = getattr(src, "fable_burn_eta_minutes", None)
    if not callable(eta_fn):
        return None
    try:
        val = eta_fn(slot)
    except TypeError:
        try:
            val = eta_fn()
        except Exception:
            return None
    except Exception:
        return None
    return _safe_float(val)


def _parse_claude_session_resume_flags(
    claude_args: list[str],
) -> tuple[list[str], bool, str | None, bool, bool]:
    """Parse ``--resume`` / ``-r`` / ``--continue`` / ``-c`` / ``--fork-session`` and strip ``--cross-account``.

    Returns ``(forwarded_args, is_resume, resume_target, is_fork, cross_account)``.
    """
    forwarded: list[str] = []
    is_resume = False
    resume_target: str | None = None
    is_fork = False
    cross_account = False

    idx = 0
    total = len(claude_args)
    while idx < total:
        tok = claude_args[idx]
        if tok == "--cross-account":
            cross_account = True
            idx += 1
            continue
        forwarded.append(tok)
        if tok in {"--resume", "-r"}:
            is_resume = True
            if idx + 1 < total and not claude_args[idx + 1].startswith("-"):
                val = claude_args[idx + 1].strip()
                if val:
                    resume_target = val
                forwarded.append(claude_args[idx + 1])
                idx += 2
                continue
        elif tok.startswith("--resume="):
            is_resume = True
            val = tok.split("=", 1)[1].strip()
            if val:
                resume_target = val
        elif tok.startswith("-r="):
            is_resume = True
            val = tok.split("=", 1)[1].strip()
            if val:
                resume_target = val
        elif tok in {"--continue", "-c"}:
            is_resume = True
        elif tok == "--fork-session":
            is_fork = True
            is_resume = True
        idx += 1

    return forwarded, is_resume, resume_target, is_fork, cross_account


def _load_full_identities(
    backup_dir: Path | None,
    identities: Mapping[int, Sequence[str]],
) -> dict[int, tuple[str, str, str]]:
    """Merge ``fleet.account_full_identities`` (3-tuple ``(email, org, uuid)``) with 2-tuple *identities*."""
    from . import fleet

    raw_full = fleet.account_full_identities(backup_dir)
    merged: dict[int, tuple[str, str, str]] = {}
    for slot, ident in identities.items():
        email, org, acct = _identity_triple(ident)
        if not acct and slot in raw_full:
            cand_email, cand_org, cand_acct = _identity_triple(raw_full[slot])
            if (cand_email, cand_org) == (email, org):
                acct = cand_acct
        merged[int(slot)] = (email, org, acct)
    for slot, triple in raw_full.items():
        if int(slot) not in merged and len(triple) >= 2:
            merged[int(slot)] = _identity_triple(triple)
    return merged


def _identity_triple(ident: Sequence[Any]) -> tuple[str, str, str]:
    """``(email, org, accountUuid)`` from a 2- or 3-element identity, ``""`` for a missing part."""
    parts = [str(ident[i] or "") if len(ident) > i else "" for i in range(3)]
    return parts[0], parts[1], parts[2]


def _resolve_resume_owner_slot(
    cwd: Path,
    identities: Mapping[int, Sequence[str]],
    *,
    active_slot: int | None,
    resume_target: str | None,
    full_identities: Mapping[int, Sequence[str]] | None = None,
) -> int | None:
    """Resolve the exact owning account slot for a ``--resume`` / ``--continue`` / ``--fork-session`` target."""
    from . import fleet

    target = (resume_target or "").strip()
    merged: dict[int, tuple[str, str, str]] = {
        int(slot): _identity_triple(ident) for slot, ident in identities.items()
    }
    if full_identities is not None:
        for slot, ident in full_identities.items():
            email, org, acct = _identity_triple(ident)
            prev = merged.get(int(slot))
            if prev is None:
                merged[int(slot)] = (email, org, acct)
            elif acct and not prev[2]:
                merged[int(slot)] = (prev[0] or email, prev[1] or org, acct)
    elif merged and not any(v[2] for v in merged.values()):
        merged = _load_full_identities(_backup_dir(), merged)

    org_to_slots: dict[str, list[int]] = {}
    acct_uuids: dict[int, str] = {}
    for slot in sorted(merged):
        _email, org, acct = merged[slot]
        if org:
            org_to_slots.setdefault(org, []).append(slot)
        if acct:
            acct_uuids[slot] = acct

    # 1. Direct transcript file path (`--resume /path/to/<uuid>.jsonl`)
    if target and (target.endswith(".jsonl") or os.sep in target):
        cand_path = Path(target).expanduser()
        if cand_path.is_file():
            org, owner_acct = fleet.detect_jsonl_owner(cand_path, want_account=bool(acct_uuids))
            if owner_acct is not None and acct_uuids:
                # fleet's own account matcher (no public twin): the same rule the panel uses.
                acct_slot = fleet._slot_for_account(
                    owner_acct,
                    merged,
                    acct_uuids,
                    current_slot=active_slot,
                )
                if acct_slot is not None:
                    return acct_slot
            if org and org in org_to_slots:
                cur_org = merged.get(active_slot, ("", "", ""))[1] if active_slot is not None else ""
                if active_slot is not None and cur_org == org:
                    return active_slot
                return org_to_slots[org][0]
        if target.endswith(".jsonl"):
            target = cand_path.stem

    # 2. Live session name lookup (`--resume obsidian-2d` -> sessionId)
    resolved_sid: str | None = target or None
    if target:
        try:
            recs, _ = fleet.read_registry(fleet.sessions_dir())
            for rec in recs:
                if str(rec.get("name") or "").strip() == target:
                    sid = str(rec.get("sessionId") or "").strip()
                    if sid:
                        resolved_sid = sid
                        break
        except Exception:
            pass

    owner_slot, _org_shifted, owner_account_slot, _acct_shifted = fleet.detect_workspace_owner(
        cwd,
        merged,
        current_slot=active_slot,
        session_id=resolved_sid,
        account_uuids=acct_uuids,
    )
    if owner_account_slot is not None:
        return owner_account_slot
    return owner_slot


def _owner_reset_display(row: AccountRow | None, *, max_pct: float = DEFAULT_PINNED_ADMISSION_MAX_PCT) -> str:
    """Format the most relevant reset countdown for an unhealthy/spent owner slot.

    Which window and which clock is :func:`needs.reset_clock`, the one rule the panel's
    needs-you answer reads for a session stopped at a limit (SPEC-CAPACITY 17.1, rule 4);
    only the countdown beside the clock is the command line's own."""
    if row is None:
        return "reset time unknown"
    from . import needs

    window, label = needs.reset_clock(row, max_pct=max_pct)
    if not label:
        return "reset time unknown"
    countdown = _format_reset_countdown(label, now=_now_ts())
    return f"{window} resets {countdown}" if window else f"resets {countdown}"


@dataclass
class _AdmissionContext:
    """What the pinned-admission gate reads, built once per command.

    ``bswap claude`` and ``bswap handoff`` share it (and handoff launches through
    :func:`_cmd_claude_session`), so a handoff successor passes the same gate and
    prints the same warnings a ``bswap claude N`` launch does."""

    src: Any
    bdir: Path
    fable_guard: bool
    pin_max_pct: float
    pin_min_eta: float
    identities: dict[int, tuple[str, ...]]
    full_identities: dict[int, tuple[str, str, str]]
    row_list: list[AccountRow]
    rows: dict[int, AccountRow]
    sentinels: Mapping[int, str]
    active: AccountRow | None
    active_slot: int | None
    enforce_fable: bool
    scoped_fallback_active: bool

    def admission_reason(self, row: AccountRow | None, *, check_fable_guard: bool = True) -> str | None:
        """Why *row* fails pinned admission, or ``None`` when it is admitted."""
        from . import accounts

        eta = _slot_burn_eta_minutes(self.src, row.slot) if row is not None else None
        return accounts.pinned_admission_rejection(
            row,
            sentinels=self.sentinels,
            fleet_rows=self.row_list,
            fable_guard=self.fable_guard if check_fable_guard else False,
            max_pct=self.pin_max_pct,
            min_eta_min=self.pin_min_eta,
            burn_eta_min=eta,
            ignore_scoped=self.scoped_fallback_active,
        )

    def limit_owner(self, row: AccountRow | None) -> Any:
        """Whether *row* can serve a session stopped at a limit now (:func:`needs.limit_owner`,
        the one rule the panel's needs-you answer uses): its ``rejection`` is exactly
        :meth:`admission_reason`'s."""
        from . import needs

        return needs.limit_owner(
            row,
            notes=self.sentinels,
            fleet_rows=self.row_list,
            fable_guard=self.fable_guard,
            max_pct=self.pin_max_pct,
            min_eta_min=self.pin_min_eta,
            burn_eta_min=_slot_burn_eta_minutes(self.src, row.slot) if row is not None else None,
            ignore_scoped=self.scoped_fallback_active,
        )


def _build_admission_context() -> _AdmissionContext:
    """Read accounts, identities and admission limits once for a launch."""
    from . import accounts, fleet

    bdir = _backup_dir()
    fable_guard = _fable_guard_enabled()
    pin_max_pct, pin_min_eta = _pinned_admission_limits()
    identities = fleet.account_identities(bdir)
    full_identities = _load_full_identities(bdir, identities)
    src = accounts.create_account_source()
    src.refresh(force=False)
    row_list = list(src.rows())
    sentinels = src.sentinels() if callable(getattr(src, "sentinels", None)) else {}
    active = src.active()
    enforce_fable = fable_guard and accounts.fleet_has_fable_accounts(row_list, sentinels=sentinels)
    return _AdmissionContext(
        src=src,
        bdir=bdir,
        fable_guard=fable_guard,
        pin_max_pct=pin_max_pct,
        pin_min_eta=pin_min_eta,
        identities=identities,
        full_identities=full_identities,
        row_list=row_list,
        rows={r.slot: r for r in row_list},
        sentinels=sentinels,
        active=active,
        active_slot=active.slot if active else None,
        enforce_fable=enforce_fable,
        scoped_fallback_active=bool(
            accounts.fleet_exhausted_scoped_models(
                row_list,
                sentinels=sentinels,
                require_fable_if_fleet_has_it=enforce_fable,
            )
        ),
    )


def _cmd_claude_session(
    args: list[str],
    *,
    ctx: _AdmissionContext | None = None,
    cwd: Path | None = None,
) -> int:
    """Launch Claude Code inside an isolated per-account profile (`cswap run --share-history`) locked to the workspace's thinking org.

    *ctx* lets ``bswap handoff`` pass the admission context it already built, and *cwd* the
    folder the successor starts in (the handed-off session's); the caller's own working
    folder is never changed."""
    launch_dir = cwd
    from . import accounts, fleet

    cswap_bin = _find_cswap()
    if cswap_bin is None:
        print(
            f"{RED}{APP_BRAND} runtime (`cswap`) not found. Install with: uv tool install claude-swap{RESET}",
            file=sys.stderr,
        )
        return 1

    if ctx is None:
        ctx = _build_admission_context()
    bdir = ctx.bdir
    fable_guard = ctx.fable_guard
    pin_max_pct, pin_min_eta = ctx.pin_max_pct, ctx.pin_min_eta
    identities = ctx.identities
    full_identities = ctx.full_identities
    src = ctx.src
    row_list = ctx.row_list
    rows = ctx.rows
    sentinels = ctx.sentinels
    active = ctx.active
    active_slot = ctx.active_slot
    enforce_fable = ctx.enforce_fable
    scoped_fallback_active = ctx.scoped_fallback_active
    _admission_reason = ctx.admission_reason

    explicit_target = False
    target_slot: str | None = None
    share_history = True
    cross_account = False
    raw_args = list(args)
    if raw_args and raw_args[0] == "--":
        claude_args = raw_args[1:]
    else:
        claude_args = []
        idx = 0
        while idx < len(raw_args):
            tok = raw_args[idx]
            if tok == "--":
                claude_args.extend(raw_args[idx + 1 :])
                break
            if tok == "--no-share-history":
                share_history = False
                idx += 1
                continue
            if tok == "--share-history":
                share_history = True
                idx += 1
                continue
            if tok == "--cross-account":
                cross_account = True
                idx += 1
                continue
            if not explicit_target and not claude_args and not tok.startswith("-"):
                matched_alias = next((r for r in row_list if r.alias.lower() == tok.lower()), None)
                if tok.isdigit() or matched_alias is not None:
                    target_slot = str(matched_alias.slot) if matched_alias is not None else tok
                    explicit_target = True
                    idx += 1
                    continue
            claude_args.append(tok)
            idx += 1

    claude_args, is_resume, resume_target, _is_fork, args_cross_account = _parse_claude_session_resume_flags(
        claude_args
    )
    cross_account = cross_account or args_cross_account

    if explicit_target and target_slot is not None:
        exp_row = rows.get(int(target_slot)) if target_slot.isdigit() else None
        if exp_row is not None and enforce_fable and accounts.row_lacks_fable_quota(exp_row):
            print(
                f"{GOLD}⚠ Warning: Slot #{exp_row.slot} ({exp_row.alias}) lacks included Fable quota "
                f"— proceeding per explicit slot argument.{RESET}"
            )
        elif exp_row is not None:
            exp_reason = _admission_reason(exp_row)
            if exp_reason is not None:
                print(
                    f"{GOLD}⚠ Warning: Slot #{exp_row.slot} ({exp_row.alias}) exceeds pinned admission "
                    f"({exp_reason}) — proceeding per explicit slot argument.{RESET}"
                )

    cwd = Path(launch_dir) if launch_dir is not None else Path.cwd()
    prefer_org: str | None = None
    pinned_target = False
    org_pin_forced = False
    resume_owner_forced = False

    # 0. Owner-routed `--resume` / `-r` / `--continue` / `-c` / `--fork-session`
    if is_resume:
        resume_owner_slot = _resolve_resume_owner_slot(
            cwd,
            identities,
            active_slot=active_slot,
            resume_target=resume_target,
            full_identities=full_identities,
        )
        if resume_owner_slot is not None:
            owner_row = rows.get(resume_owner_slot)
            owner_reason = _admission_reason(owner_row)
            fable_guard_only_skip = (
                owner_row is not None
                and enforce_fable
                and accounts.row_lacks_fable_quota(owner_row)
                and _admission_reason(owner_row, check_fable_guard=False) is None
            )

            def _pick_cross_account_best(exclude_slot: int) -> AccountRow | None:
                cands = [
                    r for r in row_list
                    if r.slot != exclude_slot and _admission_reason(r) is None
                ]
                chosen_alt = accounts.harvest_best_slot(
                    cands,
                    sentinels=sentinels,
                    identities=identities,
                    require_fable_if_fleet_has_it=enforce_fable,
                    allow_scoped_fallback=True,
                )
                if chosen_alt is not None:
                    return chosen_alt
                fallback_pool = [
                    r for r in row_list
                    if r.slot != exclude_slot and (not enforce_fable or not accounts.row_lacks_fable_quota(r))
                ]
                return accounts.harvest_best_slot(
                    fallback_pool,
                    sentinels=sentinels,
                    identities=identities,
                    require_fable_if_fleet_has_it=enforce_fable,
                    allow_scoped_fallback=True,
                )

            def _print_cross_account_refusal(
                reason_text: str,
                suggested_slot_str: str,
            ) -> None:
                owner_alias = owner_row.alias if owner_row is not None else f"slot-{resume_owner_slot}"
                reset_txt = _owner_reset_display(owner_row, max_pct=pin_max_pct)
                handoff_arg = shlex.quote(resume_target) if resume_target else "<session>"
                resume_flag_str = (
                    f"--resume {shlex.quote(resume_target)}"
                    if resume_target
                    else ("--continue" if any(t in {"--continue", "-c"} for t in claude_args) else "--resume")
                )
                cross_cmd = f"bswap claude {suggested_slot_str} --cross-account -- {resume_flag_str}"
                print(
                    f"{RED}⛔ Refusing cross-account resume: owner Slot #{resume_owner_slot} ({owner_alias}) "
                    f"is unavailable ({reason_text}).{RESET}"
                )
                if fable_guard_only_skip:
                    print(
                        f"  {CYAN}• Resume on the owner anyway (no included Fable quota):{RESET} "
                        f"{ORANGE}bswap claude {resume_owner_slot} -- {resume_flag_str}{RESET}"
                    )
                print(f"  {GOLD}• Owner reset:{RESET} {reset_txt}")
                print(f"  {CYAN}• Handoff cleanly:{RESET} {ORANGE}bswap handoff {handoff_arg}{RESET}")
                print(
                    f"  {GOLD}• Explicit cross-account continuation:{RESET} {ORANGE}{cross_cmd}{RESET}\n"
                    f"    {DIM}(Cost: one \"Copy to ... and continue\" prompt, full transcript reread, "
                    f"and Fable/Mythos reasoning regenerated){RESET}"
                )

            # A Fable-Guard skip of the owner is a cross-account resume like any other: it brings on
            # the "Copy to ... and continue" prompt (and, across orgs, a thinking drop), so it needs
            # --cross-account and gets the same warning (review SHOULD 4).
            if explicit_target and target_slot is not None:
                if target_slot == str(resume_owner_slot):
                    resume_owner_forced = True
                else:
                    if not cross_account:
                        refusal_reason = owner_reason or "requested different slot than session owner"
                        _print_cross_account_refusal(refusal_reason, target_slot)
                        return 1
                    print(
                        f"{GOLD}⚠ Cross-account resume on Slot #{target_slot} "
                        f"(session owner is Slot #{resume_owner_slot}; expects one \"Copy to ... and continue\" "
                        f"prompt, full reread, and Fable/Mythos reasoning regenerated).{RESET}"
                    )
            elif owner_reason is None and owner_row is not None:
                target_slot = str(owner_row.slot)
                resume_owner_forced = True
                prefer_org = identities.get(owner_row.slot, ("", ""))[1] or None
                print(
                    f"{GREEN}🛡️  Resuming on owner Slot #{owner_row.slot} ({owner_row.alias}){RESET} "
                    f"{DIM}(matches session owner){RESET}"
                )
            else:
                best_alt = _pick_cross_account_best(resume_owner_slot)
                best_slot_str = str(best_alt.slot) if best_alt is not None else "<slot>"
                if not cross_account:
                    _print_cross_account_refusal(owner_reason or "owner slot unavailable", best_slot_str)
                    return 1
                if best_alt is not None:
                    target_slot = str(best_alt.slot)
                    print(
                        f"{GOLD}⚠ Cross-account resume on Slot #{best_alt.slot} ({best_alt.alias}) "
                        f"(owner Slot #{resume_owner_slot} unavailable: {owner_reason}; expects one "
                        f"\"Copy to ... and continue\" prompt, full reread, and Fable/Mythos reasoning regenerated).{RESET}"
                    )

    if target_slot is None:
        # 1. Honour directory pin or transcript organization owner when admissible & Fable-safe
        mappings = fleet.load_mappings(bdir, identities)
        mapped = fleet._mapping_for(str(cwd), mappings)
        if mapped is not None and mapped.slot is not None:
            mapped_row = rows.get(mapped.slot)
            mapped_reason = _admission_reason(mapped_row)
            if mapped_reason is None and mapped_row is not None:
                target_slot = str(mapped_row.slot)
                pinned_target = True
                print(
                    f"{GREEN}🛡️  Locked to Pinned Slot #{mapped_row.slot} ({mapped_row.alias}){RESET} "
                    f"{DIM}(directory mapping){RESET}"
                )
            elif enforce_fable and mapped_row is not None and accounts.row_lacks_fable_quota(mapped_row):
                print(
                    f"{GOLD}🛡️  Fable Guard skipped pinned non-Fable Slot #{mapped_row.slot} ({mapped_row.alias}){RESET} "
                    f"{DIM}(selecting Fable-capable seat instead){RESET}"
                )
            elif mapped_row is not None and mapped_reason is not None:
                print(
                    f"{GOLD}🛡️  Skipped pinned Slot #{mapped_row.slot} ({mapped_row.alias}): {mapped_reason}{RESET} "
                    f"{DIM}(selecting another admissible seat instead){RESET}"
                )
        if target_slot is None:
            owner_slot, _shifted = fleet.detect_workspace_owner_slot(
                cwd, identities, current_slot=active_slot
            )
            if owner_slot is not None:
                prefer_org = identities.get(owner_slot, ("", ""))[1] or None
                same_org_candidates = [
                    r for r in row_list
                    if prefer_org and identities.get(r.slot, ("", ""))[1] == prefer_org
                    and _admission_reason(r) is None
                ]
                if enforce_fable:
                    same_org_candidates = [
                        r for r in same_org_candidates if not accounts.row_lacks_fable_quota(r)
                    ]
                chosen_org_row = accounts.harvest_best_slot(
                    same_org_candidates,
                    sentinels=sentinels,
                    identities=identities,
                    prefer_org=prefer_org,
                    require_fable_if_fleet_has_it=enforce_fable,
                    allow_scoped_fallback=True,
                )
                if chosen_org_row is not None:
                    target_slot = str(chosen_org_row.slot)
                    org_pin_forced = True
                    print(
                        f"{GREEN}🛡️  Locked to Slot #{chosen_org_row.slot} ({chosen_org_row.alias}){RESET} "
                        f"{DIM}(matches this workspace's Preserved Thinking organization){RESET}"
                    )

    if target_slot is None:
        # 2. Pick healthiest admissible Fable-safe slot via Perishable-Quota & Org-Aware Harvester
        pool = (
            [r for r in row_list if not accounts.row_lacks_fable_quota(r)]
            if enforce_fable
            else list(row_list)
        )
        admissible_pool = [r for r in pool if _admission_reason(r) is None]
        chosen = accounts.harvest_best_slot(
            admissible_pool,
            sentinels=sentinels,
            identities=identities,
            prefer_org=prefer_org,
            require_fable_if_fleet_has_it=enforce_fable,
            allow_scoped_fallback=True,
        )
        if chosen is not None:
            target_slot = str(chosen.slot)
            print(
                f"{GREEN}🛡️  Launching isolated session on Slot #{chosen.slot} ({chosen.alias}){RESET} "
                f"{DIM}(perishable-quota & org-aware selection){RESET}"
            )
        else:
            chosen_over = accounts.harvest_best_slot(
                pool,
                sentinels=sentinels,
                identities=identities,
                prefer_org=prefer_org,
                require_fable_if_fleet_has_it=enforce_fable,
                allow_scoped_fallback=True,
            )
            if chosen_over is not None:
                target_slot = str(chosen_over.slot)
                over_reason = _admission_reason(chosen_over)
                print(
                    f"{GOLD}⚠ No seat met pinned admission ({pin_max_pct:g}% / {pin_min_eta:g}m ETA) "
                    f"— launching on healthiest available Slot #{chosen_over.slot} ({chosen_over.alias})"
                    f"{f' ({over_reason})' if over_reason else ''}.{RESET}"
                )
            else:
                fallback_slot: int | None = active_slot
                if enforce_fable:
                    active_row = rows.get(active_slot) if active_slot is not None else None
                    if active_row is None or accounts.row_lacks_fable_quota(active_row):
                        fable_fallbacks = [
                            r for r in row_list
                            if r.slot >= 0
                            and not r.disabled
                            and r.switchable
                            and not r.attention_note
                            and r.slot not in sentinels
                            and accounts.row_has_fable_quota(r)
                        ]
                        if fable_fallbacks:
                            fable_fallbacks.sort(
                                key=lambda r: (
                                    _fable_pct_and_reset(r)[0] if _fable_pct_and_reset(r)[0] is not None else 100.0,
                                    float(r.five_hour_pct or 0.0),
                                )
                            )
                            fallback_slot = fable_fallbacks[0].slot
                if fallback_slot is None:
                    # No seat qualifies and no default login is known. A hard-coded slot 1
                    # may not exist, may be disabled or spent (re-read CONSIDER, 5 Dec 2026):
                    # refuse, as `bswap handoff` does, and let the person name a seat.
                    print(
                        f"{RED}⛔ No seat qualifies for a new session and no default login is known, "
                        f"so nothing was launched.{RESET}\n"
                        f"  {DIM}Choose one yourself with `bswap claude <N>` (it warns why the seat "
                        f"was refused), or wait for a reset.{RESET}"
                    )
                    return 1
                target_slot = str(fallback_slot)

    dialog_off = _dialog_off_state()

    # Guarantee true CLAUDE_CONFIG_DIR isolation without breaking live default-profile followers:
    # `cswap run N` falls back to unisolated `~/.claude` if N is currently the active default login.
    # NEVER move the default login while ANY live default-profile interactive session (busy, idle,
    # etc.) exists, and count a record or a registry we could not read as one. The one exception
    # is the opt-in `account_dialog_off`, and only when every live follower is KNOWN to suppress
    # the account dialog and the standby is in the followers' own organization
    # (`_rotation_under_followers_refusal`).
    if active_slot is not None and target_slot == str(active_slot):
        other_healthy = [
            r for r in row_list
            if r.slot != active_slot
            and _slot_is_healthy_for_session(
                r,
                sentinels,
                max_5h=95.0,
                max_7d=99.0,
                fleet_rows=row_list,
                fable_guard=fable_guard,
                ignore_scoped=scoped_fallback_active,
            )
        ]
        if enforce_fable:
            other_healthy = [r for r in other_healthy if not accounts.row_lacks_fable_quota(r)]
        other_admissible = [r for r in other_healthy if _admission_reason(r) is None]
        registry_read = True
        try:
            default_recs, default_unreadable = fleet.read_registry(fleet.sessions_dir())
        except Exception:
            default_recs, default_unreadable, registry_read = (), 0, False
        default_live = len(default_recs)
        followers_present = default_live > 0 or default_unreadable > 0 or not registry_read
        followers_txt = _live_followers_phrase(default_live, default_unreadable, registry_read)

        standby_pool = other_healthy
        same_org: str | None = None
        refusal: str | None = None
        if followers_present:
            refusal = _rotation_under_followers_refusal(
                default_recs,
                unreadable=default_unreadable,
                registry_read=registry_read,
                dialog_off=dialog_off,
            )
            if refusal is None:
                same_org = str(identities.get(active_slot, ("", ""))[1] or "") or None
                if same_org is None:
                    refusal = "the default login's organization is unknown"
                else:
                    standby_pool = [
                        r for r in other_healthy if identities.get(r.slot, ("", ""))[1] == same_org
                    ]
                    if not standby_pool:
                        refusal = (
                            "no healthy standby in the followers' organization "
                            "(moving across organizations drops their thinking)"
                        )

        if other_healthy and refusal is None:
            standby = accounts.harvest_best_slot(
                standby_pool,
                sentinels=sentinels,
                identities=identities,
                prefer_org=same_org,
                require_fable_if_fleet_has_it=enforce_fable,
                allow_scoped_fallback=True,
            )
            if standby is not None:
                accounts.record_cli_switch_marker(bdir, str(standby.slot))
                src.switch_to(str(standby.slot))
                _notify_panel_wake(("accounts",))
                if followers_present:
                    print(
                        f"{GOLD}ℹ Moved the default login to Slot #{standby.slot} ({standby.alias}) under "
                        f"{followers_txt}: every one was started with CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG and "
                        f"the standby is in their organization (account_dialog_off).{RESET}"
                    )
        elif followers_present:
            if dialog_off[0] and refusal:
                print(f"{DIM}ℹ Not moving the default login under live followers: {refusal}.{RESET}")
            forced_on_active = (
                explicit_target
                or pinned_target
                or org_pin_forced
                or resume_owner_forced
                or bool(prefer_org)
            )
            diverted = False
            if not forced_on_active and other_admissible:
                alt = accounts.harvest_best_slot(
                    other_admissible,
                    sentinels=sentinels,
                    identities=identities,
                    require_fable_if_fleet_has_it=enforce_fable,
                    allow_scoped_fallback=True,
                )
                if alt is not None:
                    target_slot = str(alt.slot)
                    diverted = True
                    print(
                        f"{CYAN}🛡️  Keeping default login Slot #{active_slot} undisturbed "
                        f"({followers_txt}) — launching isolated on Slot #{alt.slot} ({alt.alias}).{RESET}"
                    )
            if not diverted:
                act_alias = active.alias if active is not None else f"slot-{active_slot}"
                print(
                    f"{GOLD}ℹ Slot #{active_slot} ({act_alias}) has {followers_txt} on the default profile "
                    f"— launching unisolated (follows default login; not moving default login).{RESET}"
                )

    history_flag = "--share-history" if share_history else "--no-share-history"
    run_cmd = [str(cswap_bin), "run", target_slot, history_flag]
    if claude_args:
        run_cmd.extend(["--", *claude_args])
    child_env = _claude_child_env(dialog_off)
    kwargs: dict[str, Any] = {} if child_env is None else {"env": child_env}
    if launch_dir is not None:
        # The handoff successor starts in the handed-off session's folder (SPEC 18.4).
        kwargs["cwd"] = str(launch_dir)
    return subprocess.run(run_cmd, **kwargs).returncode


_DIALOG_OFF_ENV = "CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG"
"""The variable's name, for messages and the child environment; what proves a
follower will not ask is :func:`accounts.follower_dialog_off`, the panel's rule too."""


def _dialog_off_state() -> tuple[bool, str | None]:
    """``(opted in, installed Claude Code version)``, probing ``claude --version``
    at most once per launch and only when opted in (review CONSIDER 10)."""
    if not _account_dialog_off_enabled():
        return False, None
    from . import hooks

    return True, hooks.claude_code_version()


def _process_env_value(pid: int, key: str) -> str | None:
    """ONE named variable of a live process's start-up environment, or ``None`` when
    it is absent or could not be read. Read through :mod:`procs`; never shown or logged."""
    from . import procs

    table = procs.default_table()
    if table is None:
        return None
    return table.env_value(int(pid), key)


def _live_followers_phrase(live: int, unreadable: int, registry_read: bool) -> str:
    """The follower count as a person reads it; an unread registry is said, never shown as 0."""
    if not registry_read:
        return "live followers that could not be counted (the session registry could not be read)"
    text = f"{live} live follower(s)"
    if unreadable:
        text += f" and {unreadable} unreadable session record(s), counted as followers"
    return text


def _rotation_under_followers_refusal(
    records: Sequence[Mapping[str, Any]],
    *,
    unreadable: int,
    registry_read: bool,
    dialog_off: tuple[bool, str | None],
    env_value: Callable[[int, str], str | None] | None = None,
) -> str | None:
    """Why the default login may NOT move under these live default-profile sessions,
    or ``None`` when every one of them is known not to ask which account to use.

    ``CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG`` acts only inside a process started with it
    (E8), so the opt-in setting alone proves nothing about a follower someone started
    with plain ``claude``. A follower counts as not asking only when its own start-up
    environment carries the variable AND its registry ``version`` honours it; a
    record without a version, a pid whose environment could not be read, an
    unreadable record and an unread registry all count as asking. ``sdk-*`` helpers
    run in subprocess mode, where Claude Code shows no dialog (E8), so they are not
    followers (:func:`accounts.count_live_followers`). The organization check is the
    caller's: this answers only "will anyone be asked"."""
    from . import accounts

    enabled, installed_version = dialog_off
    if not registry_read:
        return "the session registry could not be read"
    if unreadable:
        return f"{unreadable} session record(s) could not be read"
    if not enabled:
        return "account_dialog_off is off"
    if not accounts.account_dialog_off_supported(installed_version):
        return f"the installed Claude Code does not honour {_DIALOG_OFF_ENV}"
    read_env = env_value or _process_env_value
    asking = 0
    for rec in records:
        if not isinstance(rec, Mapping):
            asking += 1
            continue
        if accounts.count_live_followers((rec,)) == 0:
            continue
        if not accounts.follower_dialog_off(rec, read_env):
            asking += 1
    if asking:
        return f"{asking} live follower(s) not known to have been started with {_DIALOG_OFF_ENV}"
    return None


def _claude_child_env(dialog_off: tuple[bool, str | None] | None = None) -> dict[str, str] | None:
    """An env exporting ``CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG=1`` when opted in and the
    installed Claude Code honours it, else ``None``. *dialog_off* is the launch's one
    :func:`_dialog_off_state` probe; ``None`` probes here."""
    from . import accounts

    enabled, installed_version = dialog_off if dialog_off is not None else _dialog_off_state()
    if not enabled or not accounts.account_dialog_off_supported(installed_version):
        return None
    env = dict(os.environ)
    env[_DIALOG_OFF_ENV] = "1"
    return env


SHIMS_DIR = WIDGET_DIR / "shims"


def _cmd_shim(args: list[str]) -> int:
    """Manage opt-in CLI wrapper shims (`claude` & `codex`) in `<WIDGET_DIR>/shims`."""
    action = (args[0].lower() if args else "status").strip()
    shims_dir = _resolved_shims_dir()
    claude_shim = shims_dir / "claude"
    codex_shim = shims_dir / "codex"
    path_export = f'export PATH="{shims_dir}:$PATH"'

    if action in {"off", "remove", "uninstall", "disable"}:
        for p in (claude_shim, codex_shim):
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass
        print(f"{GREEN}✓ Removed Belkins CLI shims from {shims_dir}{RESET}")
        # The panel shows whether the shims are on: tell it now, as the other changing commands do.
        _notify_panel_wake(("settings",))
        return 0

    if action in {"on", "install", "enable"}:
        shims_dir.mkdir(mode=0o755, parents=True, exist_ok=True)
        bswap_py = _preferred_panel_python(WIDGET_DIR)
        q_shim = shlex.quote(str(shims_dir))
        q_widget = shlex.quote(str(WIDGET_DIR))
        q_py = shlex.quote(str(bswap_py))
        py_resolve_lines = [
            f"WIDGET_DIR={q_widget}",
            f"PY={q_py}",
            'if [ ! -x "$PY" ]; then',
            '  UV_BIN=""',
            "  if command -v uv >/dev/null 2>&1; then",
            '    UV_BIN="$(command -v uv)"',
            "  else",
            '    for _cand in "$HOME/.local/bin/uv" "/opt/homebrew/bin/uv" "/usr/local/bin/uv" "$HOME/.cargo/bin/uv"; do',
            '      if [ -x "$_cand" ]; then UV_BIN="$_cand"; break; fi',
            "    done",
            "  fi",
            '  TOOLS_DIR=""',
            '  if [ -n "$UV_BIN" ]; then TOOLS_DIR="$("$UV_BIN" tool dir 2>/dev/null || true)"; fi',
            '  if [ -z "$TOOLS_DIR" ]; then TOOLS_DIR="${UV_TOOL_DIR:-$HOME/.local/share/uv/tools}"; fi',
            '  if [ -n "$TOOLS_DIR" ] && [ -x "$TOOLS_DIR/claude-swap/bin/python" ]; then',
            '    PY="$TOOLS_DIR/claude-swap/bin/python"',
            "  else",
            '    PY="python3"',
            "  fi",
            "fi",
        ]
        claude_body = "\n".join(
            [
                "#!/bin/bash",
                f"# {APP_BRAND} — isolated Fable-safe org-locked Claude wrapper shim",
                f"SHIM_DIR={q_shim}",
                'find_real() {',
                '  local IFS=":"',
                '  for dir in $PATH; do',
                '    [ -z "$dir" ] || [ "$dir" = "$SHIM_DIR" ] && continue',
                '    if [ -x "$dir/$1" ]; then echo "$dir/$1"; return 0; fi',
                '  done',
                '  return 1',
                '}',
                'REAL_CLAUDE="$(find_real claude)" || { echo "claude binary not found on PATH" >&2; exit 127; }',
                'if [ "${BSWAP_SHIM_ACTIVE:-0}" = "1" ] || [ -n "${CLAUDE_CONFIG_DIR:-}" ]; then',
                '  exec "$REAL_CLAUDE" "$@"',
                'fi',
                'case "${1:-}" in',
                '  auth|login|logout|mcp|update|--version|-v|--help|-h|doctor)',
                '    exec "$REAL_CLAUDE" "$@"',
                '    ;;',
                'esac',
                *py_resolve_lines,
                'export BSWAP_SHIM_ACTIVE=1',
                'PYTHONSAFEPATH=1 PYTHONPATH="$WIDGET_DIR${PYTHONPATH:+:$PYTHONPATH}" exec "$PY" -m cc_usage_widget.bswap_cli claude -- "$@"',
                "",
            ]
        )
        codex_body = "\n".join(
            [
                "#!/bin/bash",
                f"# {APP_BRAND} — quota-aware Codex wrapper shim",
                f"SHIM_DIR={q_shim}",
                'find_real() {',
                '  local IFS=":"',
                '  for dir in $PATH; do',
                '    [ -z "$dir" ] || [ "$dir" = "$SHIM_DIR" ] && continue',
                '    if [ -x "$dir/$1" ]; then echo "$dir/$1"; return 0; fi',
                '  done',
                '  return 1',
                '}',
                'REAL_CODEX="$(find_real codex)" || { echo "codex binary not found on PATH" >&2; exit 127; }',
                'case "${1:-}" in',
                '  login|logout|--version|-V|--help|-h)',
                '    exec "$REAL_CODEX" "$@"',
                '    ;;',
                'esac',
                *py_resolve_lines,
                'if [ -z "${CODEX_HOME:-}" ]; then',
                '  BEST_HOME="$(PYTHONSAFEPATH=1 PYTHONPATH="$WIDGET_DIR${PYTHONPATH:+:$PYTHONPATH}" "$PY" -m cc_usage_widget.codex_accounts best 2>/dev/null)"',
                '  if [ -n "$BEST_HOME" ] && [ -d "$BEST_HOME" ]; then',
                '    export CODEX_HOME="$BEST_HOME"',
                '  fi',
                'fi',
                'exec "$REAL_CODEX" "$@"',
                "",
            ]
        )
        for path, content in ((claude_shim, claude_body), (codex_shim, codex_body)):
            _atomic_write_text_mode(path, content, 0o755)
        print(f"{GREEN}✓ Installed Belkins wrapper shims in {shims_dir}:{RESET}")
        print(f"  • {BOLD}claude{RESET} → auto-isolates sessions via `bswap claude` (Fable-safe, recursion-safe)")
        print(f"  • {BOLD}codex{RESET}  → routes `CODEX_HOME` to healthiest seat via `codex_accounts best`")
        print(f"\n  {GOLD}Add to ~/.zshrc to activate:{RESET}\n    {ORANGE}{path_export}{RESET}")
        _notify_panel_wake(("settings",))
        return 0

    st = _shim_status()
    installed = bool(st["installed"])
    in_path = bool(st["in_path"])
    print(
        f"  {BOLD}Belkins Shims:{RESET} "
        f"{GREEN + 'INSTALLED' if installed else DIM + 'NOT INSTALLED'}{RESET}  "
        f"({GREEN + 'ACTIVE on PATH' if in_path else GOLD + 'not prepended to PATH'}{RESET})"
    )
    print(f"  {DIM}Enable:{RESET} {ORANGE}bswap shim on{RESET}   {DIM}│  Disable:{RESET} {ORANGE}bswap shim off{RESET}")
    if installed and not in_path:
        print(f"  {DIM}Shell:{RESET}  {ORANGE}{path_export}{RESET}")
    return 0


def _cmd_hooks(args: list[str], *, settings_path: Path | None = None) -> int:
    """Manage opt-in Claude Code PreCompact, SessionStart & Memory Gate hooks in ``~/.claude/settings.json``."""
    from . import hooks

    home = _data_home()
    with_memory_gate = False
    positional: list[str] = []
    for arg in args:
        low = arg.strip().lower()
        if low in {"-h", "--help", "help"}:
            print(
                f"{BOLD}Usage:{RESET} {ORANGE}bswap hooks [on|off|status] [--with-memory-gate]{RESET}\n"
                f"  {DIM}Installs/removes pure-POSIX PreCompact & SessionStart(compact) hooks in ~/.claude/settings.json.{RESET}\n"
                f"  {DIM}--with-memory-gate  Also install/remove the PreToolUse (Agent|Task|Workflow) memory gate hook.{RESET}\n"
                f"  {DIM}Marks file: {hooks.marks_file_path(home)} (0600, bounded 200 lines).{RESET}"
            )
            return 0
        if low == "--with-memory-gate":
            with_memory_gate = True
        elif low.startswith("-"):
            print(f"{RED}Usage: bswap hooks [on|off|status] [--with-memory-gate]{RESET}", file=sys.stderr)
            return 2
        else:
            positional.append(low)

    if len(positional) > 1:
        print(f"{RED}Usage: bswap hooks [on|off|status] [--with-memory-gate]{RESET}", file=sys.stderr)
        return 2
    action = positional[0] if positional else "status"

    if action in {"on", "install", "enable"}:
        try:
            st = hooks.install_hooks(settings_path=settings_path, widget_home=home)
            mg_st = (
                hooks.install_memory_gate(settings_path=settings_path, widget_home=home)
                if with_memory_gate
                else None
            )
        except Exception as exc:
            print(f"{RED}✗ Failed to install hooks: {exc}{RESET}", file=sys.stderr)
            return 1
        _notify_panel_wake(("settings", "accounts"))
        events_s = ", ".join(st["events"]) or "none"
        verb = "Installed" if st.get("changed") else "Already installed"
        print(f"{GREEN}✓ {verb} Belkins Claude Code hooks ({events_s}){RESET}")
        if mg_st is not None:
            mg_verb = "Installed" if mg_st.get("changed") else "Already installed"
            print(
                f"{GREEN}✓ {mg_verb} Belkins Memory Gate hook ({hooks.MEMORY_GATE_MATCHER}){RESET}"
            )
        print(f"  {DIM}Settings:{RESET} {st['settings_path']}")
        if st.get("backup_path"):
            print(f"  {DIM}Backup:{RESET}   {st['backup_path']}")
        print(f"  {DIM}Marks:{RESET}    {st['marks_path']} {DIM}(0600, bounded){RESET}")
        return 0

    if action in {"off", "remove", "uninstall", "disable"}:
        try:
            mg_st = (
                hooks.uninstall_memory_gate(settings_path=settings_path, widget_home=home)
                if with_memory_gate
                else None
            )
            st = hooks.uninstall_hooks(settings_path=settings_path, widget_home=home)
        except Exception as exc:
            print(f"{RED}✗ Failed to remove hooks: {exc}{RESET}", file=sys.stderr)
            return 1
        _notify_panel_wake(("settings", "accounts"))
        if st.get("changed"):
            extra = " (restored byte-identical original)" if st.get("restored_exact") else ""
            print(f"{GREEN}✓ Removed Belkins Claude Code hooks{extra}{RESET}")
        else:
            print(f"{DIM}Belkins Claude Code hooks were not installed.{RESET}")
        if mg_st is not None:
            if mg_st.get("changed"):
                extra_mg = (
                    " (restored byte-identical original)"
                    if mg_st.get("restored_exact")
                    else ""
                )
                print(f"{GREEN}✓ Removed Belkins Memory Gate hook{extra_mg}{RESET}")
            else:
                print(f"{DIM}Belkins Memory Gate hook was not installed.{RESET}")
        return 0

    if action not in {"status", "show", "check"}:
        print(f"{RED}Usage: bswap hooks [on|off|status] [--with-memory-gate]{RESET}", file=sys.stderr)
        return 2

    st = hooks.hooks_status(settings_path=settings_path, widget_home=home)
    mg = hooks.memory_gate_status(settings_path=settings_path, widget_home=home)
    installed = bool(st["installed"])
    events_s = ", ".join(st["events"]) if st["events"] else "none"
    print(
        f"  {BOLD}Belkins Hooks:{RESET} "
        f"{GREEN + 'INSTALLED' if installed else DIM + 'NOT INSTALLED'}{RESET}  "
        f"{DIM}(events: {events_s}){RESET}"
    )
    if installed and st.get("older"):
        print(f"  {GOLD}Older hook text: run `bswap hooks on` to replace it with this build's.{RESET}")
    mg_installed = bool(mg["installed"])
    mg_missing = mg_installed and not bool(mg["script_exists"])
    mg_state = (
        f"{GOLD}INSTALLED (script missing){RESET}"
        if mg_missing
        else (f"{GREEN}INSTALLED{RESET} {DIM}({hooks.MEMORY_GATE_MATCHER}){RESET}" if mg_installed else f"{DIM}NOT INSTALLED{RESET}")
    )
    print(f"  {BOLD}Memory Gate:{RESET}   {mg_state}")
    print(f"  {DIM}Settings:{RESET} {st['settings_path']}")
    print(f"  {DIM}Marks:{RESET}    {st['marks_path']}")
    print(
        f"  {DIM}Enable:{RESET} {ORANGE}bswap hooks on --with-memory-gate{RESET}   "
        f"{DIM}│  Disable:{RESET} {ORANGE}bswap hooks off --with-memory-gate{RESET}"
    )
    return 0


_SETUP_RECOMMENDED_CSWAP_VERSION = "1.5.0"
_SETUP_VALID_STRATEGIES: tuple[str, ...] = (
    "weekly-first",
    "consume-first",
    "best",
    "priority-consume-first",
)
_SETUP_STRATEGY_ALIASES: Mapping[str, str] = {
    "weekly": "weekly-first",
    "week": "weekly-first",
    "consume": "consume-first",
    "harvest": "consume-first",
    "priority": "priority-consume-first",
    "prio": "priority-consume-first",
}


def _inspect_handoff_skill_state(skills_root: Path | None = None) -> str:
    """Read-only status of the opt-in ``/handoff`` skill: ``missing``, ``unchanged``, ``update``, or ``custom``."""
    import hashlib

    base = skills_root or (Path.home() / ".claude" / "skills")
    target = base / "handoff" / "SKILL.md"
    if not target.is_symlink() and not target.exists():
        return "missing"
    try:
        raw = target.read_bytes()
        current = raw.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return "custom"
    if current == _HANDOFF_SKILL_MD:
        return "unchanged"
    if (
        not target.is_symlink()
        and target.is_file()
        and hashlib.sha256(raw).hexdigest() in _HANDOFF_SKILL_MD_EARLIER_SHA256
    ):
        return "update"
    return "custom"


def _read_setup_strategy(bdir: Path) -> str:
    """Read current claude-swap ``autoswitch.strategy`` safely (default ``'best'``)."""
    from . import accounts

    reader = getattr(accounts, "read_autoswitch_strategy", None)
    if callable(reader):
        try:
            sig = inspect.signature(reader)
            accepts_bdir = "backup_dir" in sig.parameters or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            )
            val = str((reader(backup_dir=bdir) if accepts_bdir else reader()) or "").strip().lower()
            if val:
                return val
        except Exception:
            pass
    try:
        raw_s, _sp, _ex, _err = _read_effective_cswap_settings(bdir)
        if isinstance(raw_s, Mapping) and isinstance(raw_s.get("autoswitch"), Mapping):
            val = str(raw_s["autoswitch"].get("strategy") or "").strip().lower()
            if val:
                return val
    except Exception:
        pass
    return "best"


def _apply_setup_strategy(bdir: Path, wanted: str) -> tuple[bool, str]:
    """Set ``autoswitch.strategy`` via ``accounts.set_autoswitch_strategy`` with bare-Python fallback."""
    from . import accounts

    ok = False
    err_msg = ""
    mod_setter = getattr(accounts, "set_autoswitch_strategy", None)
    if callable(mod_setter):
        try:
            sig = inspect.signature(mod_setter)
            accepts_bdir = "backup_dir" in sig.parameters or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            )
            res = mod_setter(wanted, backup_dir=bdir) if accepts_bdir else mod_setter(wanted)
            if isinstance(res, tuple) and len(res) >= 2:
                ok, err_msg = bool(res[0]), str(res[1] or "")
            else:
                ok = bool(res)
        except Exception as exc:
            ok, err_msg = False, str(exc)

    if not ok:
        # When claude-swap is not installed (e.g. bare python3 / fresh host), persist cleanly via stdlib helper.
        # When an old claude-swap (< 1.2.0) IS installed and refused the strategy, surface the upgrade message.
        cswap_ver = _installed_claude_swap_version()
        if cswap_ver is None or not _is_cswap_below_120(cswap_ver):
            if _write_strategy_to_settings(bdir, wanted):
                return True, ""
    return ok, err_msg


def _collect_setup_relogin_seats(src: Any, now_ts: float) -> dict[str, list[dict[str, Any]]]:
    """Collect Claude & Codex seats needing browser re-login (slot/alias only, zero emails/paths)."""
    claude_need: list[dict[str, Any]] = []
    if src is not None:
        try:
            sentinels = src.sentinels() if callable(getattr(src, "sentinels", None)) else {}
            for r in src.rows():
                if r.slot < 0 or r.vendor != VENDOR_CLAUDE or r.disabled:
                    continue
                note = sentinels.get(r.slot) or getattr(r, "attention_note", "") or ""
                if note or not r.switchable:
                    alias = _sanitize_alias(r.alias, vendor=VENDOR_CLAUDE, slot=r.slot)
                    reason = _scrub_emails(str(note or "missing credentials"))
                    claude_need.append(
                        {
                            "slot": int(r.slot),
                            "alias": alias,
                            "reason": reason,
                            "hint": f"bswap login {r.slot}",
                        }
                    )
        except Exception:
            pass

    codex_need: list[dict[str, Any]] = []
    try:
        for r in _collect_codex_quota_rows(now=now_ts):
            note_raw = str(getattr(r, "attention_note", "") or "")
            if getattr(r, "attention_kind", "") == "warn" or any(
                k in note_raw.lower() for k in ("relogin", "401", "unreadable", "expired")
            ):
                alias = _sanitize_alias(r.alias, vendor=VENDOR_CODEX, slot=r.slot)
                codex_need.append(
                    {
                        "alias": alias,
                        "reason": _scrub_emails(note_raw or "relogin"),
                        "hint": f"bswap codex login {alias}",
                    }
                )
    except Exception:
        pass

    return {"claude": claude_need, "codex": codex_need}


def _cmd_setup(
    args: list[str],
    *,
    settings_path: Path | None = None,
    skills_root: Path | None = None,
    confirm: Callable[[str], bool] | None = None,
) -> int:
    """One-command guided onboarding configuring shims, hooks, memory gate, handoff & strategy.

    Codex auto-switch is opt-in: it changes only with ``--with-codex-auto`` / ``--no-codex-auto`` or a
    yes to its own question. In a terminal the plan is printed before any question is asked."""
    from . import accounts, hooks

    want_apply = False
    dry_run = False
    as_json = False
    wanted_strategy = "weekly-first"
    with_memory_gate = True
    with_dialog_off = False
    explicit_no_dialog_off = False
    with_codex_auto: bool | None = None  # None: left as it is (opt-in, not in the recommended set)
    skip_runtime_update = False

    idx = 0
    while idx < len(args):
        arg = args[idx]
        low = arg.strip().lower()
        if low in {"-h", "--help", "help"}:
            print(
                f"{BOLD}Usage:{RESET} {ORANGE}bswap setup [options]{RESET}\n"
                f"  {DIM}One-command guided setup for individual & Belkins team onboarding.{RESET}\n"
                f"  {DIM}--apply / --yes            Apply recommended protections non-interactively{RESET}\n"
                f"  {DIM}--dry-run                  Show checklist & planned actions without modifying files{RESET}\n"
                f"  {DIM}--json                     Machine-readable JSON output (zero ANSI/emails/tokens/paths){RESET}\n"
                f"  {DIM}--strategy <name>          weekly-first (default) | consume-first | best{RESET}\n"
                f"  {DIM}--with-memory-gate         Install Agent|Task|Workflow memory gate hook (default: ON){RESET}\n"
                f"  {DIM}--no-memory-gate           Skip installing the memory gate hook{RESET}\n"
                f"  {DIM}--with-codex-auto          Turn on Codex auto-switch (default: unchanged){RESET}\n"
                f"  {DIM}--no-codex-auto            Turn off Codex auto-switch (default: unchanged){RESET}\n"
                f"  {DIM}--with-dialog-off          Opt into account_dialog_off (requires Claude Code >= {hooks.MIN_CLAUDE_CODE_VERSION_ACCOUNT_DIALOG_OFF}){RESET}\n"
                f"  {DIM}--no-dialog-off            Keep/set account_dialog_off OFF (default){RESET}\n"
                f"  {DIM}--skip-runtime-update      Skip claude-swap runtime version check/upgrade{RESET}"
            )
            return 0
        if low in {"--apply", "--yes", "-y"}:
            want_apply = True
        elif low in {"--dry-run", "-n"}:
            dry_run = True
        elif low in {"--json", "-j"}:
            as_json = True
        elif low == "--with-memory-gate":
            with_memory_gate = True
        elif low == "--no-memory-gate":
            with_memory_gate = False
        elif low == "--with-dialog-off":
            with_dialog_off = True
            explicit_no_dialog_off = False
        elif low == "--no-dialog-off":
            with_dialog_off = False
            explicit_no_dialog_off = True
        elif low == "--with-codex-auto":
            with_codex_auto = True
        elif low == "--no-codex-auto":
            with_codex_auto = False
        elif low == "--skip-runtime-update":
            skip_runtime_update = True
        elif low == "--strategy" or low.startswith("--strategy="):
            if low == "--strategy":
                idx += 1
                if idx >= len(args):
                    print(f"{RED}✗ --strategy requires a value (weekly-first|consume-first|best){RESET}", file=sys.stderr)
                    return 2
                raw_strat = args[idx].strip().lower()
            else:
                raw_strat = arg.split("=", 1)[1].strip().lower()
            raw_strat = _SETUP_STRATEGY_ALIASES.get(raw_strat, raw_strat)
            if raw_strat not in _SETUP_VALID_STRATEGIES:
                print(
                    f"{RED}✗ Invalid strategy {raw_strat!r}. Choose from: weekly-first, consume-first, best{RESET}",
                    file=sys.stderr,
                )
                return 2
            wanted_strategy = raw_strat
        else:
            print(
                f"{RED}✗ Unknown option for `bswap setup`: {arg!r}. Run `bswap setup --help` for usage.{RESET}",
                file=sys.stderr,
            )
            return 2
        idx += 1

    user_home = Path.home()
    w_home = _data_home()
    bdir = _backup_dir()
    shims_dir = _resolved_shims_dir()
    s_path = settings_path or hooks.default_settings_path()
    eff_skills_root = skills_root or (user_home / ".claude" / "skills")
    now_ts = _now_ts()

    store = _widget_settings_store()
    claude_ver = hooks.claude_code_version()
    dialog_off_supported = bool(accounts.account_dialog_off_supported(claude_ver))
    cur_strategy = _read_setup_strategy(bdir)
    shims_before = _shim_status()
    hooks_before = hooks.hooks_status(settings_path=s_path, widget_home=w_home)
    mg_before = hooks.memory_gate_status(settings_path=s_path, widget_home=w_home)
    skill_before = _inspect_handoff_skill_state(eff_skills_root)

    src: Any = None
    try:
        src = accounts.create_account_source()
        src.refresh(force=False)
    except Exception:
        src = None
    cfg_path = _claude_config_path(src)
    stale_credit, stale_reason = _read_stale_credit_reason(cfg_path)
    cswap_ver_before = None if skip_runtime_update else _installed_claude_swap_version()
    cswap_parsed = _parse_semver(cswap_ver_before)
    cswap_target = _parse_semver(_SETUP_RECOMMENDED_CSWAP_VERSION)
    cswap_needs_upgrade = bool(
        not skip_runtime_update
        and cswap_ver_before is not None
        and cswap_parsed is not None
        and cswap_target is not None
        and cswap_parsed < cswap_target
    )

    before_readiness = hooks.setup_readiness(
        home=user_home,
        widget_home=w_home,
        settings=store.as_dict(),
        strategy=cur_strategy,
        claude_version=claude_ver,
        shims_dir=shims_dir,
        backup_dir=bdir,
        shim_installed=bool(shims_before["installed"]),
        hooks_installed=bool(hooks_before["installed"]),
    )
    # Keep custom settings_path / skills_root reflected accurately in readiness when injected in tests.
    if settings_path is not None:
        before_readiness["items"]["memory_gate"] = bool(mg_before["installed"])
    if skills_root is not None:
        before_readiness["items"]["handoff_skill"] = skill_before != "missing"
    _recompute_setup_readiness_score(before_readiness)

    actions: list[dict[str, str]] = []
    caveats: list[str] = []
    errors = 0

    def _scrub_setup_detail(text: str) -> str:
        clean = _scrub_emails(text)
        for prefix in (str(user_home), str(w_home), str(bdir)):
            if prefix and prefix != "/":
                clean = clean.replace(prefix, "<redacted>")
        return clean

    def _rec(step_id: str, label: str, status: str, detail: str) -> None:
        actions.append(
            {
                "id": step_id,
                "label": label,
                "status": status,
                "detail": _scrub_setup_detail(detail),
            }
        )

    def _run_steps(apply_core: bool, apply_codex: bool, apply_runtime: bool) -> None:
        """Record every step, changing only what the answers allow.

        Runs once with nothing allowed for the plan shown before any question, then again with
        the answers, so the plan printed and the steps applied come from the same code."""
        nonlocal errors
        actions.clear()
        caveats.clear()
        errors = 0

        # 1. CLI Shims (`bswap shim on`)
        if shims_before["installed"]:
            _rec("shim", "CLI shims (claude & codex)", "unchanged", "Already installed")
        elif not apply_core:
            _rec("shim", "CLI shims (claude & codex)", "planned", "Install pinned claude & codex shims")
        else:
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    rc_shim = _cmd_shim(["on"])
                if rc_shim == 0:
                    _rec("shim", "CLI shims (claude & codex)", "applied", "Installed pinned claude & codex shims")
                else:
                    errors += 1
                    _rec("shim", "CLI shims (claude & codex)", "error", "Failed to install shims")
            except Exception as exc:
                errors += 1
                _rec("shim", "CLI shims (claude & codex)", "error", f"Failed: {type(exc).__name__}")

        # 2. Compaction Hooks (`bswap hooks on`)
        if hooks_before.get("current"):
            _rec("hooks", "Compaction hooks (PreCompact / SessionStart)", "unchanged", "Already installed")
        elif not apply_core:
            verb = "Upgrade older hook text" if hooks_before["installed"] else "Install PreCompact & SessionStart hooks"
            _rec("hooks", "Compaction hooks (PreCompact / SessionStart)", "planned", verb)
        else:
            try:
                hst = hooks.install_hooks(settings_path=s_path, widget_home=w_home)
                _rec(
                    "hooks",
                    "Compaction hooks (PreCompact / SessionStart)",
                    "applied" if hst.get("changed") else "unchanged",
                    "Installed PreCompact & SessionStart hooks" if hst.get("changed") else "Already up to date",
                )
            except Exception as exc:
                errors += 1
                _rec("hooks", "Compaction hooks (PreCompact / SessionStart)", "error", f"Failed: {type(exc).__name__}")

        # 3. Memory Gate Hook (`install_memory_gate`)
        if not with_memory_gate:
            _rec("memory_gate", "Memory gate hook (Agent|Task|Workflow)", "skipped", "Skipped (--no-memory-gate)")
        elif mg_before["installed"]:
            _rec("memory_gate", "Memory gate hook (Agent|Task|Workflow)", "unchanged", "Already installed")
        elif not apply_core:
            _rec(
                "memory_gate",
                "Memory gate hook (Agent|Task|Workflow)",
                "planned",
                "Install PreToolUse Agent|Task|Workflow memory gate hook",
            )
        else:
            try:
                mgst = hooks.install_memory_gate(settings_path=s_path, widget_home=w_home)
                _rec(
                    "memory_gate",
                    "Memory gate hook (Agent|Task|Workflow)",
                    "applied" if mgst.get("changed") else "unchanged",
                    "Installed PreToolUse Agent|Task|Workflow memory gate hook" if mgst.get("changed") else "Already installed",
                )
            except Exception as exc:
                errors += 1
                _rec("memory_gate", "Memory gate hook (Agent|Task|Workflow)", "error", f"Failed: {type(exc).__name__}")

        # 4. /handoff skill (`_install_handoff_skill`)
        if skill_before == "unchanged":
            _rec("handoff_skill", "/handoff skill", "unchanged", "Already installed")
        elif skill_before == "custom":
            _rec("handoff_skill", "/handoff skill", "skipped", "Custom user skill preserved untouched")
        elif not apply_core:
            msg = "Update /handoff skill to latest template" if skill_before == "update" else "Install /handoff skill"
            _rec("handoff_skill", "/handoff skill", "planned", msg)
        else:
            try:
                _sk_path, outcome = _install_handoff_skill(skills_root=eff_skills_root)
                if outcome in {"installed", "updated"}:
                    _rec("handoff_skill", "/handoff skill", "applied", f"Skill {outcome}")
                elif outcome == "unchanged":
                    _rec("handoff_skill", "/handoff skill", "unchanged", "Already installed")
                else:
                    _rec("handoff_skill", "/handoff skill", "skipped", "Custom user skill preserved untouched")
            except Exception as exc:
                errors += 1
                _rec("handoff_skill", "/handoff skill", "error", f"Failed: {type(exc).__name__}")

        # 5a. Auto-switch strategy (`weekly-first` default)
        if cur_strategy == wanted_strategy:
            _rec("strategy", f"Auto-switch strategy ({wanted_strategy})", "unchanged", f"Already {wanted_strategy}")
        elif not apply_core:
            _rec("strategy", f"Auto-switch strategy ({wanted_strategy})", "planned", f"Set autoswitch.strategy = {wanted_strategy}")
        else:
            ok_s, err_s = _apply_setup_strategy(bdir, wanted_strategy)
            if ok_s:
                _rec("strategy", f"Auto-switch strategy ({wanted_strategy})", "applied", f"Set autoswitch.strategy = {wanted_strategy}")
            else:
                errors += 1
                _rec("strategy", f"Auto-switch strategy ({wanted_strategy})", "error", err_s or "Failed to set strategy")

        # 5b. Fable Guard (`belkins_fable_guard = True`)
        if bool(store.get("belkins_fable_guard", True)):
            _rec("fable_guard", "Fable Guard", "unchanged", "Already enabled")
        elif not apply_core:
            _rec("fable_guard", "Fable Guard", "planned", "Enable belkins_fable_guard = True")
        else:
            store.set("belkins_fable_guard", True)
            _rec("fable_guard", "Fable Guard", "applied", "Enabled belkins_fable_guard = True")

        # 6. Codex auto-switch (`codex_autoswitch_enabled`): opt-in, changed only when asked for
        codex_auto_before = bool(store.get("codex_autoswitch_enabled", False))
        if codex_choice is None or codex_choice == codex_auto_before:
            if codex_auto_before:
                _rec("codex_autoswitch", "Codex auto-switch", "unchanged", "On (optional: --no-codex-auto turns it off)")
            else:
                _rec("codex_autoswitch", "Codex auto-switch", "unchanged", "Off (optional: --with-codex-auto turns it on)")
        elif not apply_codex:
            _rec(
                "codex_autoswitch",
                "Codex auto-switch",
                "planned",
                "Turn on: the panel then replaces the Codex login by itself when a seat fills"
                if codex_choice
                else "Turn off",
            )
        else:
            store.set("codex_autoswitch_enabled", bool(codex_choice))
            _rec("codex_autoswitch", "Codex auto-switch", "applied", "Turned on" if codex_choice else "Turned off")

        # 7. Opt-in Account Dialog Off (ONLY when --with-dialog-off AND Claude Code >= 2.1.337)
        dialog_before = bool(store.get("account_dialog_off", False))
        if with_dialog_off:
            if not dialog_off_supported:
                ver_txt = claude_ver or "not found"
                _rec(
                    "account_dialog_off",
                    "Account dialog off (opt-in)",
                    "skipped",
                    f"Requires Claude Code >= {hooks.MIN_CLAUDE_CODE_VERSION_ACCOUNT_DIALOG_OFF} (found: {ver_txt})",
                )
            else:
                caveats.append(_ACCOUNT_DIALOG_NOTICE)
                if dialog_before:
                    _rec("account_dialog_off", "Account dialog off (opt-in)", "unchanged", "Already enabled")
                elif not apply_core:
                    _rec("account_dialog_off", "Account dialog off (opt-in)", "planned", "Enable account_dialog_off = True (opt-in)")
                else:
                    store.set("account_dialog_off", True)
                    _rec("account_dialog_off", "Account dialog off (opt-in)", "applied", "Enabled account_dialog_off = True (opt-in)")
        elif explicit_no_dialog_off and dialog_before:
            if not apply_core:
                _rec("account_dialog_off", "Account dialog off (opt-in)", "planned", "Disable account_dialog_off")
            else:
                store.set("account_dialog_off", False)
                _rec("account_dialog_off", "Account dialog off (opt-in)", "applied", "Disabled account_dialog_off")
        else:
            _rec(
                "account_dialog_off",
                "Account dialog off (opt-in)",
                "skipped",
                f"Opt-in OFF by default (pass --with-dialog-off on Claude Code >= {hooks.MIN_CLAUDE_CODE_VERSION_ACCOUNT_DIALOG_OFF})",
            )

        # 8. Clear stale cachedExtraUsageDisabledReason in .claude.json
        if not stale_credit:
            _rec("credit_cache", "Claude credit cache (.claude.json)", "unchanged", "Clean")
        elif not apply_core:
            _rec(
                "credit_cache",
                "Claude credit cache (.claude.json)",
                "planned",
                f"Clear stale cachedExtraUsageDisabledReason ({stale_reason})",
            )
        else:
            cleared = _clear_credit_cache_file(cfg_path)
            _rec(
                "credit_cache",
                "Claude credit cache (.claude.json)",
                "applied" if cleared else "unchanged",
                f"Cleared stale cachedExtraUsageDisabledReason ({stale_reason})" if cleared else "Already clean",
            )

        # 9. Runtime version check (claude-swap)
        if skip_runtime_update:
            _rec("runtime", "claude-swap runtime", "skipped", "Skipped (--skip-runtime-update)")
        elif cswap_ver_before is None:
            _rec("runtime", "claude-swap runtime", "skipped", "Not installed (optional)")
        elif not cswap_needs_upgrade:
            _rec("runtime", "claude-swap runtime", "unchanged", f"claude-swap v{cswap_ver_before} (up to date)")
        elif not apply_runtime:
            _rec(
                "runtime",
                "claude-swap runtime",
                "planned",
                f"Upgrade claude-swap v{cswap_ver_before} via `uv tool upgrade claude-swap`",
            )
        else:
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    _upgrade_runtime_engine()
                after_ver = _installed_claude_swap_version()
                if after_ver and after_ver != cswap_ver_before:
                    _rec("runtime", "claude-swap runtime", "applied", f"Upgraded claude-swap v{cswap_ver_before} -> v{after_ver}")
                else:
                    _rec(
                        "runtime",
                        "claude-swap runtime",
                        "skipped",
                        f"claude-swap v{after_ver or cswap_ver_before} (run `uv tool upgrade claude-swap` manually if needed)",
                    )
            except Exception as exc:
                _rec("runtime", "claude-swap runtime", "skipped", f"Upgrade skipped ({type(exc).__name__})")

    codex_choice: bool | None = with_codex_auto
    _run_steps(False, False, False)
    planned_count = sum(
        1 for a in actions if a["status"] == "planned" and a["id"] not in {"codex_autoswitch", "runtime"}
    )

    # Decide what to apply now. A terminal run shows the plan first, then asks.
    apply_core = apply_codex = apply_runtime = False
    if dry_run:
        pass
    elif want_apply:
        apply_core = apply_codex = apply_runtime = True
    elif as_json:
        pass
    elif confirm is not None or (sys.stdin.isatty() and sys.stdout.isatty()):

        def _ask(prompt: str, *, default_yes: bool) -> bool:
            if confirm is not None:
                return bool(confirm(prompt))
            try:
                ans = input(prompt).strip().lower()
            except EOFError:
                return False
            return ans in ({"", "y", "yes"} if default_yes else {"y", "yes"})

        planned_rows = [a for a in actions if a["status"] == "planned"]
        if planned_rows:
            print(f"{BOLD}{CYAN}Planned changes:{RESET}")
            for act in planned_rows:
                print(f"  {GOLD}→{RESET} {act['label']}: {act['detail']}")
            print()
        proceed = True
        if planned_count > 0:
            proceed = apply_core = _ask(
                f"Apply {planned_count} recommended setup change(s) now? [Y/n]: ", default_yes=True
            )
        if proceed:
            codex_on = bool(store.get("codex_autoswitch_enabled", False))
            if codex_choice is None and not codex_on:
                if _ask(
                    "Also turn on Codex auto-switch? The panel then replaces the Codex login "
                    "(~/.codex/auth.json) by itself when a seat fills. [y/N]: ",
                    default_yes=False,
                ):
                    codex_choice = True
            apply_codex = codex_choice is not None and codex_choice != codex_on
            if cswap_needs_upgrade:
                apply_runtime = _ask(
                    "Also upgrade the account runtime now (uv tool upgrade claude-swap, a network download)? [y/N]: ",
                    default_yes=False,
                )
    should_apply = apply_core or apply_codex or apply_runtime
    if should_apply:
        _run_steps(apply_core, apply_codex, apply_runtime)

    # 10. Wake live panel on apply, inspect Codex gate (read-only) & seats needing re-login
    if should_apply:
        _notify_panel_wake(("accounts", "codex", "settings"))

    codex_gate = hooks.codex_gate_status(home=user_home)
    codex_present = bool(
        (user_home / ".codex").is_dir()
        or shutil.which("codex") is not None
        or _codex_registry_path().is_file()
    )
    relogin_needed = _collect_setup_relogin_seats(src, now_ts)

    # Recompute post-run readiness
    shims_after = _shim_status()
    hooks_after = hooks.hooks_status(settings_path=s_path, widget_home=w_home)
    mg_after = hooks.memory_gate_status(settings_path=s_path, widget_home=w_home)
    skill_after = _inspect_handoff_skill_state(eff_skills_root)
    strategy_after = _read_setup_strategy(bdir)
    after_readiness = hooks.setup_readiness(
        home=user_home,
        widget_home=w_home,
        settings=store.as_dict(),
        strategy=strategy_after,
        claude_version=claude_ver,
        shims_dir=shims_dir,
        backup_dir=bdir,
        shim_installed=bool(shims_after["installed"]),
        hooks_installed=bool(hooks_after["installed"]),
    )
    if settings_path is not None:
        after_readiness["items"]["memory_gate"] = bool(mg_after["installed"])
    if skills_root is not None:
        after_readiness["items"]["handoff_skill"] = skill_after != "missing"
    _recompute_setup_readiness_score(after_readiness)

    if as_json:
        payload = {
            "mode": "apply" if should_apply else "dry-run",
            "applied": bool(should_apply),
            "strategy": wanted_strategy,
            "before": before_readiness,
            "after": after_readiness,
            "actions": actions,
            "codex_gate": codex_gate,
            "relogin_needed": relogin_needed,
            "caveats": caveats,
        }
        print(json.dumps(payload, indent=2))
        return 1 if errors else 0

    _print_banner()
    mode_lbl = "APPLIED" if should_apply else ("DRY RUN" if dry_run else "PREVIEW")
    print(f"{BOLD}{ORANGE}━━━ ⚡ BELKINS GUIDED SETUP ({mode_lbl}) ━━━{RESET}\n")

    # Crisp Before -> After Readiness Table
    print(f"  {BOLD}{CYAN}Readiness (Before → After):{RESET}")
    rows_spec = (
        ("shim", "CLI Shims (claude & codex)"),
        ("hooks", "Compaction Hooks"),
        ("memory_gate", "Memory Gate Hook"),
        ("handoff_skill", "/handoff Skill"),
        ("strategy_weekly_first", f"Strategy ({wanted_strategy})"),
        ("fable_guard", "Fable Guard"),
        ("account_dialog_off", "Account Dialog Off (opt-in)"),
        ("codex_autoswitch", "Codex Auto-Switch (optional)"),
    )
    for key, label in rows_spec:
        # Codex auto-switch is reported apart from the scored items: it never counts as missing.
        part = "optional" if key == "codex_autoswitch" else "items"
        b_val = bool(before_readiness.get(part, {}).get(key))
        a_val = bool(after_readiness.get(part, {}).get(key))
        if key == "strategy_weekly_first" and wanted_strategy != "weekly-first":
            b_str = cur_strategy
            a_str = strategy_after
        else:
            b_str = "ON " if b_val else "OFF"
            a_str = "ON " if a_val else "OFF"
        a_col = GREEN if a_val else (DIM if key in {"account_dialog_off", "codex_autoswitch"} else GOLD)
        b_col = GREEN if b_val else DIM
        print(f"    {label:<30} {b_col}{b_str:<6}{RESET} →  {a_col}{a_str}{RESET}")
    print(
        f"    {BOLD}Score:{RESET}                         "
        f"{before_readiness['score']}/{before_readiness['total']}   →  "
        f"{GREEN if after_readiness['ready'] else GOLD}{after_readiness['score']}/{after_readiness['total']}{RESET}\n"
    )

    # Action details
    print(f"  {BOLD}{CYAN}Steps:{RESET}")
    icon_map = {
        "applied": f"{GREEN}✓{RESET}",
        "unchanged": f"{GREEN}·{RESET}",
        "planned": f"{GOLD}→{RESET}",
        "skipped": f"{DIM}–{RESET}",
        "error": f"{RED}✗{RESET}",
    }
    for act in actions:
        icon = icon_map.get(act["status"], "·")
        print(f"    {icon} {act['label']}: {act['detail']}")
    print()

    if shims_after["installed"] and not shims_after["in_path"]:
        print(
            f"  {GOLD}PATH:{RESET} Add shims to ~/.zshrc:\n"
            f"    {ORANGE}export PATH=\"{shims_dir}:$PATH\"{RESET}\n"
        )

    for cav in caveats:
        print(f"  {GOLD}Caveat:{RESET} {cav}\n")

    if codex_present and not codex_gate["trusted"]:
        print(f"  {BOLD}{CYAN}Codex Memory Gate (read-only check):{RESET}")
        print(f"    {GOLD}ℹ{RESET} {codex_gate['note']}")
        print(
            f"    {DIM}Add an `agent_memory_gate.py --codex` PreToolUse entry (matcher `Bash|spawn_agent`) to "
            f"`~/.codex/hooks.json`, then review & trust hooks in Codex (Belkins never modifies `~/.codex/config.toml`).{RESET}\n"
        )

    if relogin_needed["claude"] or relogin_needed["codex"]:
        print(f"  {BOLD}{CYAN}Seats Needing Browser Re-Login:{RESET}")
        for item in relogin_needed["claude"]:
            print(
                f"    {RED}⚠ Claude #{item['slot']} ({item['alias']}):{RESET} {item['reason']}  "
                f"{DIM}→ run `{item['hint']}`{RESET}"
            )
        for item in relogin_needed["codex"]:
            print(
                f"    {RED}⚠ Codex ({item['alias']}):{RESET} {item['reason']}  "
                f"{DIM}→ run `{item['hint']}`{RESET}"
            )
        print()

    remaining = sum(1 for a in actions if a["status"] == "planned")
    if remaining > 0:
        # --apply alone leaves Codex auto-switch as it is: name the flag a planned Codex row needs.
        apply_cmd = "bswap setup --apply"
        if any(a["id"] == "codex_autoswitch" and a["status"] == "planned" for a in actions):
            apply_cmd += " --with-codex-auto" if codex_choice else " --no-codex-auto"
        # Every other flag of this run that changes what a plain --apply does goes with it, so the command
        # applies the rows counted and nothing else: a plain --apply sets weekly-first, installs the memory
        # gate and upgrades the runtime.
        if wanted_strategy != "weekly-first":
            apply_cmd += f" --strategy {wanted_strategy}"
        if not with_memory_gate:
            apply_cmd += " --no-memory-gate"
        if any(a["id"] == "account_dialog_off" and a["status"] == "planned" for a in actions):
            apply_cmd += " --with-dialog-off" if with_dialog_off else " --no-dialog-off"
        if skip_runtime_update:
            apply_cmd += " --skip-runtime-update"
        print(f"  {GOLD}Run `{ORANGE}{apply_cmd}{GOLD}` to apply {remaining} planned change(s).{RESET}\n")
    elif after_readiness["ready"] and errors == 0:
        print(f"  {GREEN}✓ Belkins Usage Panel setup complete ({after_readiness['score']}/{after_readiness['total']} protections active).{RESET}\n")
    return 1 if errors else 0


def _recompute_setup_readiness_score(readiness: dict[str, Any]) -> None:
    """Recompute ``missing``, ``score``, ``total``, and ``ready`` after overriding injected test paths."""
    from . import hooks

    items = readiness["items"]
    missing = [k for k in hooks.SETUP_RECOMMENDED_KEYS if not items.get(k)]
    total = len(hooks.SETUP_RECOMMENDED_KEYS)
    readiness["missing"] = missing
    readiness["total"] = total
    readiness["score"] = total - len(missing)
    readiness["ready"] = len(missing) == 0


_ACCOUNT_DIALOG_NOTICE = (
    "Continuing a session under another account shares its history with that account "
    "and does not prevent cross-org thinking drops."
)


def _cmd_account_dialog(args: list[str]) -> int:
    """Opt-in toggle for ``account_dialog_off`` (``CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG=1``)."""
    from . import hooks

    action = (args[0].strip().lower() if args else "status")
    if action in {"-h", "--help", "help"}:
        print(
            f"{BOLD}Usage:{RESET} {ORANGE}bswap account-dialog [on|off|status]{RESET}\n"
            f"  {DIM}Opt-in switch for exporting CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG=1 (default: OFF).{RESET}\n"
            f"  {DIM}Requires Claude Code >= {hooks.MIN_CLAUDE_CODE_VERSION_ACCOUNT_DIALOG_OFF}.{RESET}"
        )
        return 0

    if action in {"on", "enable", "true", "1"}:
        _set_account_dialog_off(True)
        _notify_panel_wake(("settings", "accounts"))
        print(f"{GOLD}✓ account_dialog_off ENABLED{RESET} {DIM}(CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG=1 on supported launches){RESET}")
    elif action in {"off", "disable", "false", "0"}:
        _set_account_dialog_off(False)
        _notify_panel_wake(("settings", "accounts"))
        print(f"{GREEN}✓ account_dialog_off DISABLED{RESET} {DIM}(default; Anthropic's ownership prompt stays active){RESET}")
    elif action not in {"status", "show", "check"}:
        print(f"{RED}Usage: bswap account-dialog [on|off|status]{RESET}", file=sys.stderr)
        return 2

    enabled = _account_dialog_off_enabled()
    cc_ver = hooks.claude_code_version()
    from . import accounts

    supported = accounts.account_dialog_off_supported(cc_ver)
    state_txt = f"{GOLD}ON (opt-in){RESET}" if enabled else f"{GREEN}OFF (default){RESET}"
    ver_txt = cc_ver or "not found"
    sup_txt = (
        f"{GREEN}supported (>= {hooks.MIN_CLAUDE_CODE_VERSION_ACCOUNT_DIALOG_OFF}){RESET}"
        if supported
        else f"{GOLD}unsupported (requires >= {hooks.MIN_CLAUDE_CODE_VERSION_ACCOUNT_DIALOG_OFF}){RESET}"
    )
    print(f"  {BOLD}account_dialog_off:{RESET} {state_txt}")
    print(f"  {BOLD}Claude Code:{RESET}        {ver_txt}  ({sup_txt})")
    print(f"  {GOLD}Note:{RESET} {_ACCOUNT_DIALOG_NOTICE}")
    return 0


_HANDOFF_SKILL_MD = """---
name: handoff
description: Save a concise handoff note before moving a Claude Code session to a fresh pinned slot via `bswap handoff`.
---

# Belkins Session Handoff (`/handoff`)

Prepare this workspace so a fresh pinned Claude Code session can continue seamlessly with zero rework:

1. **Commit or stash work in progress** (or note any intentional uncommitted changes clearly).
2. **Write a concise handoff note inside the repository's git folder**, where git never commits it:
   run `git rev-parse --git-path belkins-handoff-${CLAUDE_SESSION_ID}-<YYYYMMDD-HHMM>.md` and write the
   note to the path it prints. Never write it into the working tree, where `git add -A` would commit
   it. Outside a git repository, write it to
   `~/.claude/handoffs/belkins-handoff-${CLAUDE_SESSION_ID}-<YYYYMMDD-HHMM>.md` instead (create the
   folder if it is missing). The session id in the name is how `bswap handoff` finds this note among
   other sessions' notes, in the git folder as in the handoffs folder. Use these sections:
   - **Goal**: What we are building or fixing in 1-2 sentences.
   - **Done**: Concrete completed changes, files touched, and verified tests.
   - **Decisions & Why**: Key architectural or trade-off decisions so the next session does not revisit them.
   - **State of Tree**: Current branch, git status, and any stashes or failing tests.
   - **Next Step**: Exact first action the successor session should take.
   - **Do Not Redo**: Dead ends, already-tested hypotheses, or constraints not to repeat.
   - **Open Questions**: Any unresolved questions for the user.
3. **Print the launch command** for the user: `bswap handoff ${CLAUDE_SESSION_ID}` (it finds this
   session's newest note in the git folder, or outside git under `~/.claude/handoffs/`, shows it and
   asks before launching), or `bswap handoff ${CLAUDE_SESSION_ID} --note <path>`.
"""

# SHA-256 of every earlier text of this tool's own SKILL.md, exactly as an earlier
# `bswap handoff --install-skill` wrote it. Such a file is replaced with the current
# text; any other file at that path is a person's own skill and is never touched.
# Add the digest of the text above here whenever it changes.
_HANDOFF_SKILL_MD_EARLIER_SHA256 = frozenset({
    # 4265569 (Phase 3): the note went to `.belkins-handoff-*.md` in the repository root,
    # where `git add -A` commits it.
    "558776385f04522dd9a3137bcee9b7ca958d77b5f24f481131b145fd63d38094",
    # 18a9c6e (ownership review): the git folder, but outside git a note named without
    # the session id, which `bswap handoff <id>` could not find.
    "b1c07c2a53ed8b53bd5d3a014ad1ca4a3db75f3bec8e38e1581fc7b9c0d24462",
    # 1c943ee (wave 4b): the session id outside git, but in the git folder a note named by
    # time alone, which two sessions in one checkout cannot tell apart.
    "9ad2feffbb2b13252e02c782b1fc894104db1e046e2933068c6e1d17d12b5c6b",
})

_HANDOFF_PREVIEW_MAX_LINES = 40
_HANDOFF_PREVIEW_MAX_CHARS = 4000


def _install_handoff_skill(skills_root: Path | None = None) -> tuple[Path, str]:
    """Install the opt-in ``handoff`` skill at ``~/.claude/skills/handoff/SKILL.md``.

    Returns ``(path, outcome)`` with outcome ``installed``, ``updated``,
    ``unchanged`` or ``refused``. A different file already at that path is someone's
    own skill of the same common name: it is never overwritten (review CONSIDER 11).
    The one exception is this tool's own earlier text, byte for byte (its SHA-256 is
    in :data:`_HANDOFF_SKILL_MD_EARLIER_SHA256`): left in place it would keep telling
    the model to write notes where git commits them or where ``bswap handoff`` cannot
    find them, so it is replaced. A symlink is never replaced, even to our own text:
    the person links it from somewhere they manage."""
    import hashlib

    base = skills_root or (Path.home() / ".claude" / "skills")
    target = base / "handoff" / "SKILL.md"
    if target.is_symlink() or target.exists():
        try:
            raw = target.read_bytes()
            current = raw.decode("utf-8")
        except (OSError, UnicodeDecodeError):
            return target, "refused"
        if current == _HANDOFF_SKILL_MD:
            return target, "unchanged"
        if (
            not target.is_symlink()
            and target.is_file()
            and hashlib.sha256(raw).hexdigest() in _HANDOFF_SKILL_MD_EARLIER_SHA256
        ):
            _atomic_write_text_mode(target, _HANDOFF_SKILL_MD, 0o644)
            return target, "updated"
        return target, "refused"
    target.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write_text_mode(target, _HANDOFF_SKILL_MD, 0o644)
    return target, "installed"


def _handoff_git_dir(search_dir: Path) -> Path | None:
    """The git folder of the repository holding *search_dir* (a linked worktree's own
    ``.git/worktrees/<name>``, as ``git rev-parse --git-path`` resolves it), or ``None``.

    Read from disk without running git. A clone cannot ship files into this folder,
    which is why handoff notes live there and nowhere else is searched."""
    here = search_dir.absolute()
    for folder in (here, *here.parents):
        dot_git = folder / ".git"
        try:
            if dot_git.is_dir():
                return dot_git
            if dot_git.is_file():
                text = dot_git.read_text(encoding="utf-8", errors="replace").strip()
                if not text.startswith("gitdir:"):
                    return None
                linked = Path(text.split(":", 1)[1].strip())
                linked = linked if linked.is_absolute() else (folder / linked)
                return linked if linked.is_dir() else None
        except OSError:
            return None
    return None


def _handoff_notes_dir() -> Path:
    """Where the ``/handoff`` skill writes a note outside a git repository."""
    return Path.home() / ".claude" / "handoffs"


_HANDOFF_SESSION_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")


def _newest_handoff_note(folder: Path, accept: Callable[[str], bool]) -> Path | None:
    """The newest regular file (never a symlink) in *folder* whose name *accept* takes."""
    candidates: list[tuple[float, Path]] = []
    try:
        with os.scandir(folder) as it:
            for entry in it:
                if not accept(entry.name):
                    continue
                try:
                    if entry.is_file(follow_symlinks=False):
                        candidates.append((entry.stat(follow_symlinks=False).st_mtime, Path(entry.path)))
                except OSError:
                    continue
    except OSError:
        return None
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def _discover_handoff_note(
    search_dir: Path,
    session_id: str | None = None,
    *,
    notes_dir: Path | None = None,
) -> Path | None:
    """The handoff note for a session, in this order (SPEC 18.4 as fixed, review C1):

    1. this session's newest id-named note in the git folder of *search_dir*'s repository;
    2. this session's newest id-named note in ``~/.claude/handoffs/``;
    3. the newest note in that git folder whose name carries no session id at all
       (``belkins-handoff-<YYYYMMDD>-<HHMM>.md``, what the skill's text before wave 7 wrote
       there; the skill now names it by session id too; see :func:`_handoff_note_is_untied`).

    A note whose name carries another session's id is never taken, however new: two
    sessions in one checkout each write one, and the successor of one must not follow the
    other's plan.

    Nothing in the working tree is picked up: a cloned or third-party repository can
    ship a ``HANDOFF.md`` written by anyone, and its words would run as instructions
    (review SHOULD 10). Outside a git repository the skill writes the note to
    ``~/.claude/handoffs/belkins-handoff-<session id>-<stamp>.md`` (re-read CONSIDER,
    5 Dec 2026: discovery used to look only in the git folder, so the printed
    ``bswap handoff <id>`` found nothing). That folder is shared by every session, so
    only a note carrying this exact *session_id* is taken there, never another
    session's newest. A note anywhere else is passed with ``--note``."""
    sid = (session_id or "").strip()
    own_name = (
        re.compile(r"belkins-handoff-" + re.escape(sid) + r"(?:-[0-9]{8}(?:-[0-9]{4,6})?)?\.md")
        if _HANDOFF_SESSION_ID_RE.fullmatch(sid)
        else None
    )
    git_dir = _handoff_git_dir(search_dir)
    if own_name is not None:
        def is_own(name: str) -> bool:
            return own_name.fullmatch(name) is not None

        for folder in (git_dir, notes_dir if notes_dir is not None else _handoff_notes_dir()):
            if folder is None:
                continue
            mine = _newest_handoff_note(folder, is_own)
            if mine is not None:
                return mine
    if git_dir is None:
        return None
    return _newest_handoff_note(git_dir, _handoff_note_is_untied)


_HANDOFF_UNTIED_RE = re.compile(r"belkins-handoff-[0-9]{8}(?:-[0-9]{4,6})?\.md")


def _handoff_note_is_untied(name: str) -> bool:
    """A note name that carries no session id: ``belkins-handoff-<YYYYMMDD>[-<HHMM>].md``, as
    the skill's text before wave 7 named a note in the git folder. Any other ``belkins-handoff-*`` name carries
    something else (another session's id, or a name nobody can tell from one) and is never
    taken for a session it does not name."""
    return _HANDOFF_UNTIED_RE.fullmatch(name) is not None


def _handoff_note_preview(note_path: Path) -> str | None:
    """The note's first lines with terminal control characters removed (a note must
    not be able to rewrite the screen it is confirmed on), or ``None`` if unreadable."""
    try:
        with note_path.open("r", encoding="utf-8", errors="replace") as fh:
            text = fh.read(_HANDOFF_PREVIEW_MAX_CHARS + 1)
    except OSError:
        return None
    cut = len(text) > _HANDOFF_PREVIEW_MAX_CHARS
    text = text[:_HANDOFF_PREVIEW_MAX_CHARS]
    text = "".join(ch for ch in text if ch in "\n\t" or (ch.isprintable() and ch != "\x7f"))
    lines = text.splitlines()
    if len(lines) > _HANDOFF_PREVIEW_MAX_LINES:
        lines = lines[:_HANDOFF_PREVIEW_MAX_LINES]
        cut = True
    if cut:
        lines.append("[... preview cut; the session reads the whole file]")
    return "\n".join(lines)


def _confirm_on_terminal(question: str) -> bool:
    """Ask *question* on an interactive terminal; anything but yes, or no terminal, is no."""
    if not sys.stdin.isatty():
        print(f"{GOLD}ℹ Not a terminal, so nothing was asked: pass --yes to launch.{RESET}")
        return False
    try:
        answer = input(question)
    except (EOFError, KeyboardInterrupt):
        print()
        return False
    return answer.strip().lower() in {"y", "yes"}


def _print_latched_recovery_options(
    *,
    session_id: str,
    owner_slot: int | None,
    owner_row: AccountRow | None,
    best_alt: AccountRow | None,
    max_pct: float = DEFAULT_PINNED_ADMISSION_MAX_PCT,
) -> None:
    """Print BOTH exact recovery paths for a latched/spent session (with exact costs)."""
    sid_q = shlex.quote(session_id) if session_id else "<session_id>"
    owner_str = str(owner_slot) if owner_slot is not None else "<owner_slot>"
    owner_alias = f" ({owner_row.alias})" if owner_row is not None else ""
    reset_txt = _owner_reset_display(owner_row, max_pct=max_pct)
    best_str = str(best_alt.slot) if best_alt is not None else "<best_slot>"
    best_alias = f" ({best_alt.alias})" if best_alt is not None else ""

    print(
        f"    {CYAN}1. Resume on owner after reset{RESET} {DIM}(Slot #{owner_str}{owner_alias}; {reset_txt}):{RESET}\n"
        f"       {ORANGE}bswap claude {owner_str} -- --resume {sid_q}{RESET}"
    )
    print(
        f"    {GOLD}2. Cross-account now{RESET} {DIM}(Slot #{best_str}{best_alias}; asks once, full reread, reasoning regenerated):{RESET}\n"
        f"       {ORANGE}bswap claude {best_str} --cross-account -- --resume {sid_q}{RESET}"
    )


def _cmd_handoff(
    args: list[str],
    *,
    skills_root: Path | None = None,
    confirm: Callable[[str], bool] | None = None,
) -> int:
    """Hand off a session to a fresh pinned slot, install the opt-in skill, or print latched recovery.

    The successor launches through :func:`_cmd_claude_session` with the same admission
    context, so it passes the pinned-admission gate, prints the warnings ``bswap claude N``
    prints, and keeps the default-login guard. The note is shown and confirmed first
    (*confirm* stands in for the terminal question in tests)."""
    from . import accounts, fleet, needs

    if any(a in {"-h", "--help", "help"} for a in args):
        print(
            f"{BOLD}Usage:{RESET} {ORANGE}bswap handoff <session_id_or_name> [--note <path>] [--slot <N>] [--yes] [--install-skill]{RESET}\n"
            f"  {DIM}--install-skill  Install opt-in ~/.claude/skills/handoff/SKILL.md (replaces only this tool's own earlier text, never another file){RESET}\n"
            f"  {DIM}--note <path>    Path to a handoff note (default: this session's own note in the repository's git folder, "
            f"else in ~/.claude/handoffs/, else the newest note there named by time alone; never another session's){RESET}\n"
            f"  {DIM}--slot <N>       Target slot for the fresh pinned successor session{RESET}\n"
            f"  {DIM}--yes            Launch without asking (the note is still shown){RESET}"
        )
        return 0

    install_skill = False
    assume_yes = False
    note_arg: str | None = None
    explicit_slot: str | None = None
    positional: list[str] = []

    idx = 0
    while idx < len(args):
        tok = args[idx]
        if tok == "--install-skill":
            install_skill = True
            idx += 1
            continue
        if tok in {"--yes", "-y"}:
            assume_yes = True
            idx += 1
            continue
        if tok == "--note" and idx + 1 < len(args):
            note_arg = args[idx + 1]
            idx += 2
            continue
        if tok.startswith("--note="):
            note_arg = tok.split("=", 1)[1]
            idx += 1
            continue
        if tok == "--slot" and idx + 1 < len(args):
            explicit_slot = args[idx + 1]
            idx += 2
            continue
        if tok.startswith("--slot="):
            explicit_slot = tok.split("=", 1)[1]
            idx += 1
            continue
        if tok.startswith("-"):
            print(f"{RED}✗ Unknown option for `bswap handoff`: {tok!r}{RESET}", file=sys.stderr)
            return 2
        positional.append(tok)
        idx += 1

    if install_skill:
        installed_path, outcome = _install_handoff_skill(skills_root=skills_root)
        if outcome == "refused":
            print(
                f"{RED}✗ Not installed: a different file already exists at {installed_path}.{RESET}\n"
                f"  {DIM}It is left untouched. Move it aside yourself to install the Belkins handoff skill.{RESET}",
                file=sys.stderr,
            )
            return 1
        verb = {"installed": "Installed", "updated": "Updated this tool's earlier"}.get(outcome, "Already installed")
        print(f"{GREEN}✓ {verb} opt-in handoff skill:{RESET} {installed_path}")
        print(f"  {DIM}Run `/handoff` inside Claude Code to write a handoff note before switching slots.{RESET}")
        if not positional and note_arg is None:
            return 0

    session_query = positional[0].strip() if positional else ""
    if not session_query and note_arg is None:
        print(
            f"{RED}Usage: bswap handoff <session_id_or_name> [--note <path>] [--slot <N>] [--yes] [--install-skill]{RESET}",
            file=sys.stderr,
        )
        return 2

    ctx = _build_admission_context()
    row_list = ctx.row_list
    rows = ctx.rows
    active_slot = ctx.active_slot

    try:
        snap = _safe_fleet(fleet.collect(backup_dir=ctx.bdir, active_slot=active_slot))
    except Exception:
        snap = fleet.FleetSnapshot()

    matched_sess = None
    if session_query:
        candidates = _handoff_candidates(snap.sessions, session_query)
        if len(candidates) > 1:
            # Two sessions answer to this prefix or name: launching either could hand the wrong
            # session's work on (SPEC 18.4). Name them and let the person choose.
            print(
                f"{RED}✗ {session_query!r} matches {len(candidates)} sessions; give more of the id:{RESET}",
                file=sys.stderr,
            )
            for cand in candidates:
                print(f"  {_handoff_session_label(cand)}", file=sys.stderr)
            return 2
        matched_sess = candidates[0] if candidates else None

    launch_dir: Path | None = None
    if matched_sess is not None:
        # The successor starts where the session worked, never where bswap was typed (SPEC
        # 18.4): a session whose folder is empty, gone (an unmounted volume) or not a folder
        # is refused, since its successor would work on another project's files (review C3).
        folder = str(getattr(matched_sess, "cwd", "") or "")
        try:
            there = bool(folder) and Path(folder).is_dir()
        except (OSError, ValueError):
            there = False
        if not there:
            who = (str(getattr(matched_sess, "name", "") or "").strip()
                   or str(getattr(matched_sess, "session_id", "") or "").strip() or session_query)
            print(
                f"{RED}✗ Session {who}: its folder is not there, so nothing was started.{RESET}",
                file=sys.stderr,
            )
            return 1
        launch_dir = Path(folder)
    search_dir = launch_dir if launch_dir is not None else Path.cwd()
    sess_id = (
        str(getattr(matched_sess, "session_id", "") or "").strip()
        if matched_sess is not None
        else session_query
    )
    # The account a stopped session belongs to, by the shared rule (SPEC-CAPACITY 17.1, rule 4),
    # with the organisation's owner slot kept in between for the recovery commands below: the
    # needs answer itself reads the transcript's account, else the session's own slot.
    owner_slot = needs.limit_slot(matched_sess, org_owner=True)
    if owner_slot is None and session_query:
        owner_slot = _resolve_resume_owner_slot(
            search_dir,
            ctx.identities,
            active_slot=active_slot,
            resume_target=session_query,
            full_identities=ctx.full_identities,
        )
    owner_row = rows.get(owner_slot) if owner_slot is not None else None

    def _pick_best_successor(exclude_slot: int | None = None) -> AccountRow | None:
        # Admitted seats only: a successor never lands on a seat the gate refused.
        admissible = [
            r for r in row_list
            if (exclude_slot is None or r.slot != exclude_slot)
            and (not ctx.enforce_fable or not accounts.row_lacks_fable_quota(r))
            and ctx.admission_reason(r) is None
        ]
        return accounts.harvest_best_slot(
            admissible,
            sentinels=ctx.sentinels,
            identities=ctx.identities,
            require_fable_if_fleet_has_it=ctx.enforce_fable,
            allow_scoped_fallback=True,
        )

    is_latched = bool(
        matched_sess is not None
        and (
            getattr(matched_sess, "latched_credits", False)
            or getattr(matched_sess, "hit_rate_limit", False)
        )
    )
    owner_state = ctx.limit_owner(owner_row) if owner_row is not None else None
    owner_spent = owner_state is not None and owner_state.rejection is not None
    # The successor pool follows the panel's rule for "can serve it now" (needs.LimitOwner.serves_now,
    # SPEC-CAPACITY 17.1 rule 5): an owner whose usage was not read, or that carries a note, is not
    # called open there, so it is not preferred here either. Admission alone judged a stale owner on
    # its last figures, and one that looked empty was the first choice. "Spent" stays what admission
    # says: the words below never call an account spent because it could not be read.
    owner_not_open = owner_state is not None and not owner_state.serves_now

    note_path: Path | None = None
    if note_arg is not None:
        # Absolute from the caller's folder, once: the successor starts in the session's
        # folder, where a relative name would be another file than the one shown (review C2).
        note_path = Path(note_arg).expanduser().resolve()
        if not note_path.is_file():
            print(f"{RED}✗ Handoff note not found: {note_path}{RESET}", file=sys.stderr)
            return 1
    else:
        note_path = _discover_handoff_note(search_dir, sess_id or session_query)

    best_alt = _pick_best_successor(exclude_slot=owner_slot if (is_latched or owner_not_open) else None)
    if best_alt is None:
        best_alt = _pick_best_successor(exclude_slot=None)

    if note_path is None:
        if is_latched or owner_spent:
            print(
                f"{RED}⚡ Session {sess_id or session_query} is latched/spent and cannot call the model to write a handoff note.{RESET}"
            )
            print(f"  {BOLD}Recovery options:{RESET}")
            _print_latched_recovery_options(
                session_id=sess_id or session_query,
                owner_slot=owner_slot,
                owner_row=owner_row,
                best_alt=best_alt,
                max_pct=ctx.pin_max_pct,
            )
            return 0
        print(
            f"{GOLD}ℹ No handoff note found in this repository's git folder, "
            f"nor one for this session in ~/.claude/handoffs/.{RESET}\n"
            f"  {DIM}Run `/handoff` inside the session (install with `bswap handoff --install-skill`), "
            f"or pass `--note <path>`.{RESET}"
        )
        print(f"  {BOLD}Direct recovery options:{RESET}")
        _print_latched_recovery_options(
            session_id=sess_id or session_query,
            owner_slot=owner_slot,
            owner_row=owner_row,
            best_alt=best_alt,
            max_pct=ctx.pin_max_pct,
        )
        return 0

    if explicit_slot is not None:
        wanted = explicit_slot.strip()
        matched_row = next((r for r in row_list if r.alias.lower() == wanted.lower()), None)
        if matched_row is None and wanted.isdigit():
            matched_row = rows.get(int(wanted))
        if matched_row is None:
            print(f"{RED}✗ Unknown slot for `bswap handoff --slot`: {wanted!r}{RESET}", file=sys.stderr)
            return 2
        target_slot_str = str(matched_row.slot)
    elif best_alt is not None:
        target_slot_str = str(best_alt.slot)
    else:
        print(
            f"{RED}⛔ No seat meets pinned admission ({ctx.pin_max_pct:g}% / {ctx.pin_min_eta:g}m ETA), "
            f"so no successor was launched.{RESET}\n"
            f"  {DIM}Choose one yourself with `--slot <N>` (it warns why the seat was refused), "
            f"or wait for a reset.{RESET}"
        )
        return 1

    preview = _handoff_note_preview(note_path)
    if preview is None:
        print(f"{RED}✗ Handoff note could not be read: {note_path.name}{RESET}", file=sys.stderr)
        return 1
    print(f"{BOLD}Handoff note {note_path.name}{RESET} {DIM}(the new session follows it as instructions):{RESET}")
    for line in preview.splitlines():
        print(f"  {DIM}│{RESET} {line}")
    if note_arg is None and _handoff_note_is_untied(note_path.name) and _handoff_sessions_sharing(
        snap.sessions, note_path.parent
    ) > 1:
        # Named by time alone, in a checkout more than one live session works in: it may be
        # any of theirs (review C1). Said once, before the question.
        print(f"{GOLD}⚠ This note is not tied to a session: more than one live session works in this "
              f"checkout, and the note's name does not say which one wrote it.{RESET}")
    if not assume_yes:
        ask = confirm or _confirm_on_terminal
        if not ask(f"Launch a new Claude session on Slot #{target_slot_str} that follows this note? [y/N] "):
            print(f"{GOLD}Not launched.{RESET}")
            return 1

    prompt = f"Read {note_path}. Continue from Next step."
    print(
        f"{GREEN}🛡️  Launching fresh pinned successor on Slot #{target_slot_str} "
        f"from handoff note {note_path.name}{RESET}"
    )
    return _cmd_claude_session([target_slot_str, "--", prompt], ctx=ctx, cwd=launch_dir)


def _handoff_sessions_sharing(sessions: Iterable[Any], git_dir: Path) -> int:
    """How many live sessions work in the checkout whose git folder is *git_dir* (a session
    in a subfolder counts: it shares the git folder, and so the notes in it)."""
    try:
        want = git_dir.resolve()
    except (OSError, ValueError):
        return 0
    count = 0
    for row in sessions or ():
        folder = str(getattr(row, "cwd", "") or "")
        if not folder:
            continue
        found = _handoff_git_dir(Path(folder))
        try:
            if found is not None and found.resolve() == want:
                count += 1
        except (OSError, ValueError):
            continue
    return count


def _handoff_candidates(sessions: Iterable[Any], query: str) -> list[Any]:
    """The sessions *query* names: the one whose id it is exactly, else every session whose id
    starts with it or whose name or folder name it is (case ignored), each once."""
    rows = list(sessions or ())
    exact = [s for s in rows if str(getattr(s, "session_id", "") or "") == query]
    if exact:
        return exact[:1]
    q_low = query.lower()
    found: list[Any] = []
    for s in rows:
        sid = str(getattr(s, "session_id", "") or "")
        sname = str(getattr(s, "name", "") or "")
        wname = Path(s.cwd).name if getattr(s, "cwd", "") else ""
        if (
            (sid and sid.lower().startswith(q_low))
            or (sname and sname.lower() == q_low)
            or (wname and wname.lower() == q_low)
        ):
            if not any(f is s for f in found):
                found.append(s)
    return found


def _handoff_session_label(row: Any) -> str:
    """A candidate as the refusal lists it: its name (else its folder's name) and its id."""
    name = str(getattr(row, "name", "") or "").strip()
    if not name:
        cwd = str(getattr(row, "cwd", "") or "")
        name = Path(cwd).name if cwd else "(no name)"
    sid = str(getattr(row, "session_id", "") or "").strip() or "(no id)"
    return f"{name}  {sid}"


def _cmd_roi(args: list[str]) -> int:
    """Print the 30-day Subscription ROI & Prompt-Cache Efficiency Scorecard."""
    from .state import SettingsStore

    settings_path = _data_home() / "settings.json"
    s_store = SettingsStore(path=settings_path)
    s_store.load()

    if args and args[0].replace(".", "", 1).isdigit():
        val = max(0.0, min(100_000.0, float(args[0])))
        s_store.set("monthly_subscription_usd", int(round(val)))
        s_store.save()
        _notify_panel_wake(("settings", "accounts"))
        print(f"{GREEN}✓ Saved monthly subscription cost: ${val:,.0f}/mo{RESET}\n")

    comp = _load_companion_state()
    configured_sub = float(s_store.as_dict().get("monthly_subscription_usd", 0) or 0)
    if configured_sub > 0:
        est_sub, sub_src = configured_sub, "configured monthly_subscription_usd"
    else:
        seat_count = max(0, int(comp.claude_total)) + max(0, int(comp.codex_total))
        est_sub = float(seat_count) * 200.0
        sub_src = f"estimated from {seat_count} tracked seat(s)" if seat_count > 0 else "unconfigured"

    rollups_path = _data_home() / "rollups.json"
    cache_read_30d = 0
    cache_create_30d = 0
    cache_5m_30d = 0
    input_30d = 0
    today_str = dt.date.today().isoformat()
    if rollups_path.is_file():
        try:
            r_store = DailyRollupStore(path=rollups_path, keep_days=30)
            r_store.load()
            for r in r_store.last_n_days(30, today=today_str):
                t = r.total
                input_30d += int(t.input)
                cache_read_30d += int(t.cache_read)
                w5 = int(t.cache_write_5m)
                w1 = int(t.cache_write_1h)
                cache_create_30d += w5 + w1
                cache_5m_30d += w5
        except Exception:
            pass

    prompt_total = input_30d + cache_read_30d + cache_create_30d
    hit_pct = (cache_read_30d / prompt_total * 100.0) if prompt_total > 0 else 0.0
    thrash_pct = (cache_5m_30d / cache_create_30d * 100.0) if cache_create_30d > 0 else 0.0
    dollar = chr(36)

    _print_banner()
    print(f"{BOLD}{ORANGE}━━━ 💰 BELKINS 30-DAY SUBSCRIPTION ROI & CACHE EFFICIENCY ━━━{RESET}")
    print(f"  30d API-Equivalent Value:  {BOLD}{GREEN}{dollar}{comp.usd_30d:,.2f}{RESET}  ({_fmt_tokens(comp.tokens_30d)} tokens)")
    if est_sub > 0:
        roi_mult = comp.usd_30d / est_sub
        net_val = comp.usd_30d - est_sub
        print(f"  Monthly Seat Cost:         {BOLD}{dollar}{est_sub:,.0f}/mo{RESET}  {DIM}({sub_src}){RESET}")
        print(
            f"  Subscription ROI:          {BOLD}{GOLD}{roi_mult:.1f}×{RESET}  "
            f"({GREEN if net_val >= 0 else RED}{'+' if net_val >= 0 else '-'}{dollar}{abs(net_val):,.0f} net value vs API{RESET})"
        )
    else:
        print(f"  {DIM}Set exact monthly seat cost with:{RESET} {ORANGE}bswap roi <monthly_usd>{RESET}")
    print(
        f"  Prompt-Cache Hit Rate:     {BOLD}{CYAN}{hit_pct:.1f}%{RESET}  "
        f"{DIM}(read {_fmt_tokens(cache_read_30d)} / prompt {_fmt_tokens(prompt_total)}){RESET}"
    )
    print(
        f"  5m Ephemeral Cache Share:  {BOLD}{thrash_pct:.1f}%{RESET} of writes  "
        f"{DIM}({'low thrash ✓' if thrash_pct < 75.0 else 'tip: use `bswap claude` to preserve 1h org cache'}){RESET}"
    )
    crossings = _recent_session_crossings()
    if crossings is None:
        print(
            f"  Ownership Crossings (30d): {DIM}unknown (no transcript could be read: the transcript "
            f"folder is missing or cannot be listed, or holds none from the last 30 days){RESET}"
        )
    else:
        acct_cross = crossings["account_crossings"]
        think_drop = crossings["thinking_drops"]
        cross_color = GREEN if (acct_cross == 0 and think_drop == 0) else GOLD
        print(
            f"  Ownership Crossings (30d): {BOLD}{cross_color}{acct_cross} account crossing(s) · {think_drop} thinking drop(s){RESET}"
        )
    print()
    return 0


def _recent_session_crossings(
    *,
    projects_dir: Path | None = None,
    days: int = 30,
    max_files: int = 200,
) -> dict[str, int] | None:
    """Counts of recent cross-account prompts and thinking drops, from the ONE scanner
    :func:`fleet.count_session_crossings` (structured E3/E4 fields, bounded reads).

    ``None`` when the count could not be made: the caller says unknown, never 0. That
    includes a scan that read no transcript at all: the scanner returns zeros without
    raising when the projects folder is missing or cannot be listed, and a zero there
    means "not counted", not "no crossings" (re-read CONSIDER, 5 Dec 2026)."""
    from . import fleet

    try:
        max_age_s = float(days) * 86400.0
        res = (
            fleet.count_session_crossings(max_age_s=max_age_s)
            if projects_dir is None
            else fleet.count_session_crossings(projects_dir, max_age_s=max_age_s, max_files=max_files)
        )
        if int(res["files_scanned"]) <= 0:
            return None
        return {
            "account_crossings": int(res["account_choice_events"]),
            "thinking_drops": int(res["thinking_dropped_events"]),
        }
    except Exception:
        return None


def _threshold_floor(setting_key: str = "autoswitch.threshold") -> float:
    """Query autoswitch threshold floor dynamically (40.0 for 5h on v1.3+, 50.0 for weekly/fallback)."""
    try:
        from . import accounts as _accounts_mod

        fn = getattr(_accounts_mod, "_threshold_floor", None)
        if callable(fn):
            val = _safe_float(fn(setting_key))
            if val is not None:
                return val
    except Exception:
        pass
    return 50.0


def _cmd_threshold(args: list[str]) -> int:
    """View or update claude-swap's autoswitch.threshold (5h) and optional weeklyThreshold (7d/Fable)."""
    from . import accounts

    src = accounts.create_account_source()
    if not args:
        cur = src.autoswitch_threshold()
        wk = src.autoswitch_weekly_threshold()
        mdl = src.autoswitch_model() or "5h/7d only"
        lbl = f"{cur:.0f}%" if cur is not None else "default (90%)"
        wk_lbl = f"{wk:.0f}%" if wk is not None else f"auto ({max(float(cur or 90.0), 92.0):.0f}%)"
        print(f"  {BOLD}Auto-switch 5h threshold:{RESET}     {ORANGE}{lbl}{RESET}")
        print(f"  {BOLD}Weekly / Fable threshold:{RESET}    {ORANGE}{wk_lbl}{RESET}")
        print(f"  {BOLD}Scoped model limits:{RESET}         {CYAN}{mdl}{RESET}  {DIM}(`bswap model all|Fable|off`){RESET}")
        return 0
    lo_5h = _threshold_floor("autoswitch.threshold")
    lo_wk = _threshold_floor("autoswitch.weeklyThreshold")
    try:
        pct = float(args[0].rstrip("%"))
        wk_pct = float(args[1].rstrip("%")) if len(args) >= 2 else None
    except ValueError:
        print(
            f"{RED}Usage: bswap threshold <{lo_5h:.0f}..99> [weekly_{lo_wk:.0f}..99]{RESET}",
            file=sys.stderr,
        )
        return 2
    if src.set_autoswitch_threshold(pct):
        clamped = min(99.0, max(lo_5h, pct))
        if wk_pct is not None:
            src.set_autoswitch_weekly_threshold(wk_pct)
            wk_clamped = min(99.0, max(lo_wk, wk_pct))
            _notify_panel_wake(("accounts", "settings"))
            print(
                f"{GREEN}✓ Auto-switch set to {BOLD}{clamped:.0f}%{RESET}{GREEN} (5h) · "
                f"{BOLD}{wk_clamped:.0f}%{RESET}{GREEN} (weekly/Fable){RESET}"
            )
        else:
            _notify_panel_wake(("accounts", "settings"))
            print(
                f"{GREEN}✓ Auto-switch threshold set to {BOLD}{clamped:.0f}%{RESET}{GREEN} "
                f"(live in {APP_BRAND}){RESET}"
            )
        return 0
    print(f"{RED}✗ Failed to update threshold: {src.last_error or 'unknown error'}{RESET}", file=sys.stderr)
    return 1


def _cmd_model(args: list[str]) -> int:
    """View or update claude-swap's autoswitch.model (`all`, `Fable`, `Fable,Opus`, or `off`)."""
    from . import accounts

    src = accounts.create_account_source()
    if not args:
        cur = src.autoswitch_model() or "5h/7d only"
        print(f"  {BOLD}Scoped model limits:{RESET} {ORANGE}{cur}{RESET}  {DIM}(set with `bswap model all`, `bswap model Fable`, or `bswap model off`){RESET}")
        return 0
    wanted = ",".join(args).strip()
    if src.set_autoswitch_model(wanted):
        _notify_panel_wake(("accounts", "settings"))
        shown = "5h/7d only" if wanted.lower() in {"off", "none", "5h7d", ""} else ("all" if wanted.lower() == "all" else wanted)
        print(f"{GREEN}✓ Auto-switch model limits set to {BOLD}{shown}{RESET}")
        return 0
    print(f"{RED}✗ Failed to update model limits: {src.last_error or 'unknown error'}{RESET}", file=sys.stderr)
    return 1


def _cmd_strategy(args: list[str]) -> int:
    """View or update claude-swap's autoswitch.strategy across all v1.2+ strategies."""
    from . import accounts

    if any(a in {"-h", "--help"} for a in args):
        opts = "|".join(KNOWN_AUTOSWITCH_STRATEGIES)
        print(f"{BOLD}Usage:{RESET} {ORANGE}bswap strategy [{opts}]{RESET}")
        return 0

    bdir = _backup_dir()
    supported = _supported_autoswitch_strategies()
    all_valid = tuple(dict.fromkeys((*KNOWN_AUTOSWITCH_STRATEGIES, *supported)))

    src: Any = None
    try:
        src = accounts.create_account_source()
    except Exception:
        src = None

    if not args:
        cur = ""
        reader = getattr(accounts, "read_autoswitch_strategy", None)
        if callable(reader):
            try:
                sig = inspect.signature(reader)
                accepts_bdir = "backup_dir" in sig.parameters or any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
                )
                cur = str((reader(backup_dir=bdir) if accepts_bdir else reader()) or "").strip().lower()
            except Exception:
                cur = ""
        if not cur:
            try:
                raw_s, _s_path, _s_exists, _s_err = _read_effective_cswap_settings(bdir)
                if isinstance(raw_s, Mapping) and isinstance(raw_s.get("autoswitch"), Mapping):
                    s_val = str(raw_s["autoswitch"].get("strategy") or "").strip().lower()
                    if s_val:
                        cur = s_val
            except Exception:
                cur = ""
        if not cur and src is not None:
            try:
                cur = str(src.autoswitch_strategy() or "best").strip().lower()
            except Exception:
                cur = "best"
        cur = cur or "best"
        opts_str = ", ".join(f"`{s}`" for s in supported)
        print(f"  {BOLD}Auto-switch strategy:{RESET} {ORANGE}{cur}{RESET}  {DIM}(supported: {opts_str}){RESET}")
        missing = [s for s in KNOWN_AUTOSWITCH_STRATEGIES if s not in supported]
        if missing:
            print(
                f"  {DIM}Upgrade for {', '.join(missing)}:{RESET} {ORANGE}bswap update{RESET} "
                f"{DIM}(or `uv tool upgrade claude-swap`){RESET}"
            )
        return 0

    wanted = args[0].strip().lower()
    aliases = {
        "harvest": "consume-first",
        "consume": "consume-first",
        "expiring": "consume-first",
        "weekly": "weekly-first",
        "week": "weekly-first",
        "priority": "priority-consume-first",
        "prio": "priority-consume-first",
        "priority-consume": "priority-consume-first",
    }
    wanted = aliases.get(wanted, wanted)

    if wanted not in all_valid:
        valid_list = ", ".join(f"`{s}`" for s in all_valid)
        print(f"{RED}✗ Strategy must be one of: {valid_list}{RESET}", file=sys.stderr)
        return 2

    if wanted not in supported:
        cswap_ver = _installed_claude_swap_version()
        ver_note = f" (installed claude-swap v{cswap_ver})" if cswap_ver else ""
        sup_list = ", ".join(supported)
        print(
            f"{RED}✗ Strategy `{wanted}` is not supported by your local claude-swap{ver_note} "
            f"[supports: {sup_list}].{RESET}\n"
            f"  {GOLD}Upgrade with:{RESET} bswap update (or `uv tool upgrade claude-swap`)",
            file=sys.stderr,
        )
        return 1

    ok = False
    err_msg = ""
    if src is not None and callable(getattr(src, "set_autoswitch_strategy", None)):
        try:
            res_src = src.set_autoswitch_strategy(wanted)
            if isinstance(res_src, tuple) and len(res_src) >= 2:
                ok, err_msg = bool(res_src[0]), str(res_src[1] or "")
            else:
                ok = bool(res_src)
                if not ok:
                    err_msg = str(getattr(src, "last_error", "") or "")
        except Exception as exc:
            ok, err_msg = False, str(exc)

    if not ok:
        mod_setter = getattr(accounts, "set_autoswitch_strategy", None)
        if callable(mod_setter):
            try:
                sig = inspect.signature(mod_setter)
                accepts_bdir = "backup_dir" in sig.parameters or any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
                )
                res = mod_setter(wanted, backup_dir=bdir) if accepts_bdir else mod_setter(wanted)
                if isinstance(res, tuple) and len(res) >= 2:
                    ok, err_msg = bool(res[0]), str(res[1] or "")
                else:
                    ok = bool(res)
            except Exception as exc:
                ok, err_msg = False, str(exc)

    if not ok:
        # Fallback for pre-merge accounts.py or bare python3 when strategy is supported.
        ok = _write_strategy_to_settings(bdir, wanted)

    if ok:
        _notify_panel_wake(("accounts", "settings"))
        print(f"{GREEN}✓ Auto-switch strategy set to {BOLD}{wanted}{RESET}")
        if wanted == "priority-consume-first":
            prios = _read_account_priorities(bdir)
            if not any(p > 0 for p in prios.values()):
                print(
                    f"  {GOLD}💡 Tip:{RESET} All accounts currently have priority 0 — "
                    f"set tiers with {ORANGE}bswap priority <slot> <tier>{RESET}"
                )
        return 0

    print(
        f"{RED}✗ Failed to update strategy to `{wanted}`: {err_msg or 'unknown error'}{RESET}",
        file=sys.stderr,
    )
    return 1


def _cmd_priority(args: list[str]) -> int:
    """View or update per-account priority tiers (``0..1000`` or ``--unset``)."""
    from . import accounts

    if any(a in {"-h", "--help"} for a in args):
        print(
            f"{BOLD}Usage:{RESET} {ORANGE}bswap priority [slot] [0..1000|--unset]{RESET}\n"
            f"  {DIM}Higher tiers (1..1000) are drained before lower tiers under `priority-consume-first`.{RESET}"
        )
        return 0

    if len(args) > 2:
        print(
            f"{RED}Usage: bswap priority [slot] [0..1000|--unset]{RESET}",
            file=sys.stderr,
        )
        return 2

    bdir = _backup_dir()
    src: Any = None
    row_list: list[AccountRow] = []
    try:
        src = accounts.create_account_source()
        src.refresh(force=False)
        row_list = [r for r in src.rows() if r.slot >= 0 and r.vendor == VENDOR_CLAUDE]
    except Exception:
        row_list = []

    seq = _read_sequence_json(bdir)
    seq_accounts_raw = seq.get("accounts")
    seq_accounts: dict[str, Mapping[str, Any]] = (
        {str(k): v for k, v in seq_accounts_raw.items() if isinstance(v, Mapping)}
        if isinstance(seq_accounts_raw, Mapping)
        else {}
    )
    if not row_list and seq_accounts:
        active_slot = (
            seq.get("activeAccountNumber")
            or seq.get("active_account")
            or seq.get("active")
        )
        for k, rec in seq_accounts.items():
            try:
                s_num = int(k)
            except (TypeError, ValueError):
                continue
            p_val = _parse_priority_int(rec.get("priority")) or 0
            row_list.append(
                AccountRow(
                    slot=s_num,
                    alias=_sanitize_alias(rec.get("alias"), vendor=VENDOR_CLAUDE, slot=s_num),
                    email="",
                    is_active=(str(s_num) == str(active_slot)),
                    disabled=bool(rec.get("disabled", False)),
                    priority=p_val,
                    vendor=VENDOR_CLAUDE,
                )
            )
        row_list.sort(key=lambda r: r.slot)

    priorities = _read_account_priorities(bdir, row_list)
    rows_by_slot = {r.slot: r for r in row_list}

    def _resolve_slot(token: str) -> int | None:
        raw_t = token.strip()
        if not raw_t:
            return None
        if re.fullmatch(r"\d+", raw_t):
            num = int(raw_t)
            return num if num > 0 else None
        low = raw_t.lower()
        for r in row_list:
            safe_a = _sanitize_alias(r.alias, vendor=VENDOR_CLAUDE, slot=r.slot)
            if safe_a.lower() == low or str(r.alias or "").strip().lower() == low:
                return r.slot
        for k, rec in seq_accounts.items():
            if str(rec.get("alias") or "").strip().lower() == low:
                try:
                    return int(k)
                except (TypeError, ValueError):
                    return None
        return None

    # List all slots (0 args) or inspect one slot (1 arg)
    if len(args) <= 1:
        if len(args) == 1:
            slot_num = _resolve_slot(args[0])
            if slot_num is None:
                print(
                    f"{RED}✗ Unknown Claude slot or alias: {args[0]!r}{RESET}",
                    file=sys.stderr,
                )
                return 2
            p_tier = priorities.get(slot_num, 0)
            row = rows_by_slot.get(slot_num)
            alias = _sanitize_alias(
                row.alias if row is not None else seq_accounts.get(str(slot_num), {}).get("alias"),
                vendor=VENDOR_CLAUDE,
                slot=slot_num,
            )
            p_lbl = f"{CYAN}P{p_tier}{RESET}" if p_tier > 0 else f"{DIM}0 (default){RESET}"
            print(f"  Slot #{slot_num} ({BOLD}{alias}{RESET}): priority {p_lbl}")
            return 0

        policy, _ = _read_autoswitch_policy(bdir, src)
        print(f"{BOLD}{ORANGE}━━━ 🎯 CLAUDE ACCOUNT PRIORITY TIERS ━━━{RESET}")
        print(
            f"  {DIM}Strategy:{RESET} {CYAN}{policy['strategy']}{RESET}  "
            f"{DIM}│  Range: 0..1000 (higher drains first under `priority-consume-first`){RESET}\n"
        )
        all_slots = sorted(set(rows_by_slot.keys()) | set(priorities.keys()))
        if not all_slots:
            print(f"  {DIM}No Claude accounts registered yet.{RESET}\n")
            return 0
        for s_num in all_slots:
            row = rows_by_slot.get(s_num)
            alias = _sanitize_alias(
                row.alias if row is not None else seq_accounts.get(str(s_num), {}).get("alias"),
                vendor=VENDOR_CLAUDE,
                slot=s_num,
            )
            p_tier = priorities.get(s_num, 0)
            active_dot = f"{GREEN}●{RESET}" if (row is not None and row.is_active) else " "
            p_txt = f"{CYAN}{BOLD}P{p_tier:<4}{RESET}" if p_tier > 0 else f"{DIM}0 (default){RESET}"
            dis_txt = f"  {DIM}[disabled]{RESET}" if (row is not None and row.disabled) else ""
            print(f"   {active_dot} #{s_num:<2} {BOLD}{alias:<20}{RESET}  tier: {p_txt}{dis_txt}")
        print(
            f"\n  {DIM}Set:{RESET} {ORANGE}bswap priority <slot> <0..1000>{RESET}  "
            f"{DIM}│  Clear:{RESET} {ORANGE}bswap priority <slot> --unset{RESET}\n"
        )
        return 0

    # Set or unset priority: `bswap priority <slot> <tier|--unset>`
    slot_num = _resolve_slot(args[0])
    if slot_num is None:
        print(
            f"{RED}✗ Invalid slot or alias {args[0]!r}. Usage: bswap priority <slot> <0..1000|--unset>{RESET}",
            file=sys.stderr,
        )
        return 2

    raw_tier = args[1].strip().lower()
    unset_requested = raw_tier in {"--unset", "--clear", "unset", "clear", "none", "default"}
    tier_val: int | None
    if unset_requested:
        tier_val = None
    else:
        parsed_tier = _parse_priority_int(args[1])
        if parsed_tier is None:
            print(
                f"{RED}✗ Invalid priority {args[1]!r}: must be an integer between "
                f"{_PRIORITY_MIN} and {_PRIORITY_MAX} (or `--unset`).{RESET}",
                file=sys.stderr,
            )
            return 2
        tier_val = parsed_tier

    ok = False
    err_msg = ""
    delegated = False

    if src is not None and callable(getattr(src, "set_account_priority", None)):
        try:
            res = src.set_account_priority(slot_num, tier_val)
            if isinstance(res, tuple) and len(res) >= 2:
                ok, err_msg = bool(res[0]), str(res[1] or "")
            else:
                ok = bool(res)
                if not ok:
                    err_msg = str(getattr(src, "last_error", "") or "")
            if ok or "claude-swap unavailable" not in err_msg.lower():
                delegated = True
        except Exception as exc:
            ok, err_msg = False, str(exc)
            delegated = True

    if not delegated:
        mod_setter = getattr(accounts, "set_account_priority", None)
        if callable(mod_setter):
            delegated = True
            try:
                sig = inspect.signature(mod_setter)
                accepts_bdir = "backup_dir" in sig.parameters or any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
                )
                res = (
                    mod_setter(slot_num, tier_val, backup_dir=bdir)
                    if accepts_bdir
                    else mod_setter(slot_num, tier_val)
                )
                if isinstance(res, tuple) and len(res) >= 2:
                    ok, err_msg = bool(res[0]), str(res[1] or "")
                else:
                    ok = bool(res)
            except Exception as exc:
                ok, err_msg = False, str(exc)

    if not delegated:
        if (bdir / "sequence.json").is_file():
            ok, err_msg = _write_priority_to_sequence(bdir, slot_num, tier_val)
        else:
            cswap_bin = _find_cswap()
            cswap_ver = _installed_claude_swap_version()
            if cswap_bin is not None and cswap_ver and not _is_cswap_below_120(cswap_ver):
                cswap_arg = "--unset" if tier_val is None else str(tier_val)
                rc_p = _run_cswap(["priority", str(slot_num), cswap_arg], show_banner=False)
                if rc_p == 0:
                    _notify_panel_wake(("accounts",))
                return rc_p
            ok, err_msg = False, f"Slot #{slot_num} could not be updated (sequence.json not found in {bdir})"

    if not ok:
        print(f"{RED}✗ Failed to update priority for Slot #{slot_num}: {err_msg or 'unknown error'}{RESET}", file=sys.stderr)
        return 1

    _notify_panel_wake(("accounts",))
    row = rows_by_slot.get(slot_num)
    alias = _sanitize_alias(
        row.alias if row is not None else seq_accounts.get(str(slot_num), {}).get("alias"),
        vendor=VENDOR_CLAUDE,
        slot=slot_num,
    )
    if tier_val is None or tier_val == 0:
        print(f"{GREEN}✓ Cleared priority override on Slot #{slot_num} ({BOLD}{alias}{RESET}{GREEN}) → 0 (default){RESET}")
    else:
        print(f"{GREEN}✓ Set Slot #{slot_num} ({BOLD}{alias}{RESET}{GREEN}) priority to {BOLD}P{tier_val}{RESET}")
    return 0


def _cmd_unpin(args: list[str]) -> int:
    """Remove directory pin for target path (default: current directory)."""
    from . import fleet

    target_dir = Path(args[0]).expanduser().resolve() if args else Path.cwd().resolve()
    bdir = _backup_dir()
    try:
        removed = fleet.clear_mapping(bdir, target_dir)
    except Exception as exc:
        print(f"{RED}✗ Could not unpin {target_dir}: {exc}{RESET}", file=sys.stderr)
        return 1
    if removed:
        _notify_panel_wake(("accounts",))
        print(f"{GREEN}✓ Unpinned workspace {target_dir}{RESET}")
    else:
        print(f"{DIM}No exact pin recorded for {target_dir}{RESET}")
    return 0


# ---------------------------------------------------------------------------
# Unified Reset Radar (Claude + Codex) & Banked Reset-Credits CLI integration
# ---------------------------------------------------------------------------

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_MONTH_MAP = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}
_WEEKDAY_MAP = {
    "mon": 0,
    "tue": 1,
    "wed": 2,
    "thu": 3,
    "fri": 4,
    "sat": 5,
    "sun": 6,
}


def _scrub_emails(text: str) -> str:
    """Scrub any accidental raw email addresses from rendered CLI/JSON text."""
    if not text:
        return ""
    return _EMAIL_RE.sub("[redacted]", text)


def _sanitize_alias(
    raw_alias: str | None,
    *,
    vendor: str,
    slot: int,
    account_id: str = "",
) -> str:
    """Return a privacy-safe display alias (never a raw email address)."""
    cleaned = str(raw_alias or "").strip()
    if cleaned and "@" not in cleaned and not _EMAIL_RE.search(cleaned):
        return cleaned
    if vendor == VENDOR_CODEX:
        short_id = str(account_id or "").strip()[:8]
        if short_id:
            return f"codex-{short_id}"
        return f"codex-{abs(int(slot)) or 1}"
    return f"slot-{slot}"


def _sanitize_account_row(row: Any) -> Any:
    """Return a copy of *row* with email cleared and alias guaranteed email-free."""
    vendor = str(getattr(row, "vendor", VENDOR_CLAUDE) or VENDOR_CLAUDE)
    slot = int(getattr(row, "slot", 0) or 0)
    safe_alias = _sanitize_alias(getattr(row, "alias", ""), vendor=vendor, slot=slot)
    if is_dataclass(row) and hasattr(row, "alias") and hasattr(row, "email"):
        try:
            return replace(row, alias=safe_alias, email="")
        except Exception:
            pass
    return row


def _codex_auth_path() -> Path:
    """Resolve ``~/.codex/auth.json`` (or test-overridden path); strictly read-only."""
    override = (os.environ.get("CC_USAGE_WIDGET_CODEX_AUTH_PATH") or "").strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / ".codex" / "auth.json"


def _now_ts() -> float:
    """Return current wall-clock POSIX timestamp (seam for deterministic tests)."""
    return dt.datetime.now().timestamp()


def _epoch_to_utc_iso(epoch: float) -> str:
    return dt.datetime.fromtimestamp(float(epoch), dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _collect_codex_quota_rows(*, now: float | None = None) -> list[AccountRow]:
    """Read live Codex rows strictly read-only from local widget JSON files.

    Never makes network requests, never reads OAuth access/refresh tokens, and
    never emits raw email addresses.
    """
    from .codex_accounts import CodexAccountQuota, Registry

    now_ts = _now_ts() if now is None else float(now)
    reg_path = _codex_registry_path()
    snap_path = _codex_snapshots_path()

    snap_data: dict[str, Any] = {}
    if snap_path.is_file():
        try:
            parsed = json.loads(snap_path.read_text(encoding="utf-8", errors="replace"))
            if isinstance(parsed, Mapping):
                snap_data = dict(parsed)
        except Exception:
            snap_data = {}

    snap_accounts_raw = snap_data.get("accounts")
    snap_accounts: dict[str, Mapping[str, Any]] = (
        {str(k): v for k, v in snap_accounts_raw.items() if isinstance(v, Mapping)}
        if isinstance(snap_accounts_raw, Mapping)
        else {}
    )

    active_codex_id = str(snap_data.get("desktop_account_id") or "").strip()
    if not active_codex_id:
        auth_path = _codex_auth_path()
        if auth_path.is_file():
            try:
                auth_obj = json.loads(auth_path.read_text(encoding="utf-8", errors="replace"))
                if isinstance(auth_obj, Mapping) and isinstance(auth_obj.get("tokens"), Mapping):
                    active_codex_id = str(auth_obj["tokens"].get("account_id") or "").strip()
            except Exception:
                active_codex_id = ""

    ordered_accounts: list[tuple[str, str]] = []
    if reg_path.is_file():
        try:
            registry = Registry(reg_path)
            for entry in registry.enabled_entries():
                ordered_accounts.append((entry.account_id, entry.alias))
        except Exception:
            ordered_accounts = []
    elif snap_accounts:
        for acc_id in sorted(snap_accounts):
            ordered_accounts.append((acc_id, ""))

    rows: list[AccountRow] = []
    for idx, (acc_id, raw_alias) in enumerate(ordered_accounts):
        slot = -(idx + 1)
        safe_alias = _sanitize_alias(
            raw_alias, vendor=VENDOR_CODEX, slot=slot, account_id=acc_id
        )
        is_active = bool(active_codex_id) and acc_id == active_codex_id
        record = snap_accounts.get(acc_id)
        if not isinstance(record, Mapping):
            rows.append(
                AccountRow(
                    slot=slot,
                    alias=safe_alias,
                    email="",
                    is_active=is_active,
                    vendor=VENDOR_CODEX,
                    switchable=False,
                    attention_note="awaiting first reading",
                    attention_kind="info",
                )
            )
            continue

        note = str(record.get("note") or "").strip()
        note_kind = str(record.get("note_kind") or "").strip()
        quota = CodexAccountQuota.from_json(record.get("quota"))
        if quota is None:
            rows.append(
                AccountRow(
                    slot=slot,
                    alias=safe_alias,
                    email="",
                    is_active=is_active,
                    vendor=VENDOR_CODEX,
                    switchable=False,
                    attention_note=note or "awaiting first reading",
                    attention_kind=note_kind or ("warn" if note else "info"),
                )
            )
            continue

        age = max(0.0, now_ts - quota.fetched_at) if quota.fetched_at else None
        note_low = note.lower()
        is_warn = bool(note) and (
            note_kind == "warn"
            or "relogin" in note_low
            or "no access" in note_low
            or "unreadable" in note_low
        )
        is_stale_expired = age is not None and age > CODEX_FETCH_EXPIRE_SECONDS
        withheld = is_warn or is_stale_expired

        five_pct: float | None = None
        seven_pct: float | None = None
        five_reset: str | None = None
        seven_reset: str | None = None
        scoped_pcts: list[tuple[str, float]] = []
        scoped_resets: list[tuple[str, str]] = []
        expired: list[str] = []

        if not withheld:
            if quota.five_hour is not None:
                five_pct = quota.five_hour.used_percent
                if quota.five_hour.reset_at is not None:
                    five_reset = _epoch_to_utc_iso(quota.five_hour.reset_at)
                    if now_ts > quota.five_hour.reset_at + 120.0:
                        expired.append("five_hour")
            if quota.seven_day is not None:
                seven_pct = quota.seven_day.used_percent
                if quota.seven_day.reset_at is not None:
                    seven_reset = _epoch_to_utc_iso(quota.seven_day.reset_at)
                    if now_ts > quota.seven_day.reset_at + 120.0:
                        expired.append("seven_day")
            for label, sample in quota.scoped:
                if sample.used_percent is not None:
                    scoped_pcts.append((label, sample.used_percent))
                if sample.reset_at is not None:
                    scoped_resets.append((label, _epoch_to_utc_iso(sample.reset_at)))
                    if now_ts > sample.reset_at + 120.0:
                        expired.append(label)

        eff_note = note
        eff_kind = note_kind
        if not eff_note and not withheld and (not quota.allowed or quota.limit_reached):
            eff_note = quota.capped_note
            eff_kind = "crit"
        elif is_warn and not eff_kind:
            eff_kind = "warn"

        # Preserve banked reset_credits_available even on relogin rows so Reset Radar
        # accurately distinguishes total_available vs live_available vs total_usable.
        credits_avail = (
            None if (is_stale_expired and not is_warn) else quota.reset_credits_available
        )
        credits_usable = (
            0
            if (is_warn and quota.reset_credits_usable is not None)
            else (None if is_stale_expired else quota.reset_credits_usable)
        )

        rows.append(
            AccountRow(
                slot=slot,
                alias=safe_alias,
                email="",
                is_active=is_active,
                five_hour_pct=five_pct,
                seven_day_pct=seven_pct,
                scoped_windows=tuple(scoped_pcts),
                five_hour_resets_at=five_reset,
                seven_day_resets_at=seven_reset,
                scoped_resets_at=tuple(scoped_resets),
                usage_age_seconds=age,
                vendor=VENDOR_CODEX,
                switchable=False,
                plan_type=quota.plan_type,
                expired_windows=tuple(expired),
                attention_note=eff_note,
                attention_kind=eff_kind,
                soonest_reset_at=None if withheld else quota.soonest_reset_at,
                reset_credits_available=credits_avail,
                reset_credits_usable=credits_usable,
            )
        )

    return rows


def _collect_claude_radar_rows() -> tuple[list[AccountRow], dict[int, str]]:
    """Collect live Claude rows + sentinel notes read-only with bare-python3 fallback."""
    claude_rows: list[AccountRow] = []
    sentinels: dict[int, str] = {}
    src_available = True
    try:
        from . import accounts as _accounts_mod

        src = _accounts_mod.create_account_source()
        src.refresh(force=False)
        claude_rows = [
            _sanitize_account_row(r)
            for r in src.rows()
            if getattr(r, "slot", -1) >= 0 and getattr(r, "vendor", VENDOR_CLAUDE) == VENDOR_CLAUDE
        ]
        if callable(getattr(src, "sentinels", None)):
            raw_sent = src.sentinels()
            if isinstance(raw_sent, Mapping):
                sentinels = {int(k): _scrub_emails(str(v)) for k, v in raw_sent.items() if v}
        avail_attr = getattr(src, "available", True)
        src_available = bool(avail_attr()) if callable(avail_attr) else bool(avail_attr)
    except Exception:
        claude_rows = []
        sentinels = {}
        src_available = False

    if not claude_rows and not src_available:
        seq_path = _backup_dir() / "sequence.json"
        if seq_path.is_file():
            try:
                st = json.loads(seq_path.read_text(encoding="utf-8", errors="replace"))
                if isinstance(st, Mapping):
                    active_slot = (
                        st.get("activeAccountNumber")
                        or st.get("active_account")
                        or st.get("active")
                    )
                    raw_accounts = st.get("accounts")
                    if isinstance(raw_accounts, Mapping):
                        for k, v in raw_accounts.items():
                            if not isinstance(v, Mapping):
                                continue
                            try:
                                slot_num = int(k)
                            except (TypeError, ValueError):
                                continue
                            usage = v.get("usage") if isinstance(v.get("usage"), Mapping) else {}
                            fh_obj = usage.get("five_hour") if isinstance(usage.get("five_hour"), Mapping) else {}
                            sd_obj = usage.get("seven_day") if isinstance(usage.get("seven_day"), Mapping) else {}
                            fh_pct = _safe_float(fh_obj.get("utilization"))
                            sd_pct = _safe_float(sd_obj.get("utilization"))
                            fh_reset = str(fh_obj.get("resets_at") or "").strip() or None
                            sd_reset = str(sd_obj.get("resets_at") or "").strip() or None
                            claude_rows.append(
                                AccountRow(
                                    slot=slot_num,
                                    alias=_sanitize_alias(
                                        v.get("alias"), vendor=VENDOR_CLAUDE, slot=slot_num
                                    ),
                                    email="",
                                    is_active=(str(slot_num) == str(active_slot)),
                                    disabled=bool(v.get("disabled", False)),
                                    five_hour_pct=fh_pct,
                                    seven_day_pct=sd_pct,
                                    five_hour_resets_at=fh_reset,
                                    seven_day_resets_at=sd_reset,
                                    vendor=VENDOR_CLAUDE,
                                )
                            )
                        claude_rows.sort(key=lambda r: r.slot)
            except Exception:
                claude_rows = []

    return claude_rows, sentinels


def _load_resets_module() -> Any | None:
    """Lazily import ``cc_usage_widget.resets`` (returns ``None`` when absent pre-merge)."""
    try:
        from . import resets as _resets_mod

        return _resets_mod
    except Exception:
        return None


@dataclass(frozen=True, slots=True)
class _FallbackResetEvent:
    vendor: str
    slot: int
    alias: str
    window: str
    used_pct: float | None
    free_pct: float | None
    resets_at_epoch: float
    seconds_until: float
    reset_label: str
    countdown_label: str
    kind: str
    is_active: bool = False
    disabled: bool = False
    plan_label: str = ""
    no_fable: bool = False


@dataclass(frozen=True, slots=True)
class _FallbackResetCreditAccount:
    vendor: str
    slot: int
    alias: str
    available: int
    usable: int
    used_pct: float | None
    is_active: bool = False
    needs_relogin: bool = False


@dataclass(frozen=True, slots=True)
class _FallbackResetCreditsSummary:
    total_available: int
    live_available: int
    total_usable: int
    accounts: tuple[_FallbackResetCreditAccount, ...]


@dataclass(frozen=True, slots=True)
class _FallbackFleetCapacitySummary:
    claude_fable_free_seats: float
    claude_fable_total_seats: int
    claude_locked_relogin_seats: int
    claude_next_unlock: _FallbackResetEvent | None
    codex_free_seats: float
    codex_total_seats: int
    codex_locked_relogin_seats: int
    codex_next_unlock: _FallbackResetEvent | None
    perishable_seats_48h: float


@dataclass(frozen=True, slots=True)
class _FallbackFleetRecommendation:
    kind: str
    headline: str
    detail: str
    target_vendor: str | None = None
    target_slot: int | None = None


@dataclass(frozen=True, slots=True)
class _FallbackFleetResetRadar:
    generated_at: float
    events: tuple[_FallbackResetEvent, ...]
    unlocks: tuple[_FallbackResetEvent, ...]
    perishable: tuple[_FallbackResetEvent, ...]
    credits: _FallbackResetCreditsSummary
    capacity: _FallbackFleetCapacitySummary
    recommendation: _FallbackFleetRecommendation | None


def _fb_parse_reset_epoch(value: Any, *, now: float | None = None) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    now_ts = _now_ts() if now is None else float(now)
    if isinstance(value, (int, float)):
        f = float(value)
        return f if math.isfinite(f) and f > 0 else None
    text = str(value).strip()
    if not text or text.lower().startswith("overdue"):
        return None
    try:
        iso_s = text[:-1] + "+00:00" if text.endswith("Z") else text
        parsed = dt.datetime.fromisoformat(iso_s)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.datetime.now().astimezone().tzinfo)
        return parsed.timestamp()
    except ValueError:
        pass

    local_now = dt.datetime.fromtimestamp(now_ts).astimezone()
    m_hm = re.match(r"^(\d{1,2}):(\d{2})$", text)
    if m_hm:
        hh, mm = int(m_hm.group(1)), int(m_hm.group(2))
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            cand = local_now.replace(hour=hh, minute=mm, second=0, microsecond=0)
            if cand.timestamp() < now_ts - 300:
                cand += dt.timedelta(days=1)
            return cand.timestamp()

    m_wd = re.match(r"^([A-Za-z]{3})\s+(\d{1,2}):(\d{2})$", text)
    if m_wd and m_wd.group(1).lower() in _WEEKDAY_MAP:
        wd = _WEEKDAY_MAP[m_wd.group(1).lower()]
        hh, mm = int(m_wd.group(2)), int(m_wd.group(3))
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            days_ahead = (wd - local_now.weekday()) % 7
            cand = (local_now + dt.timedelta(days=days_ahead)).replace(
                hour=hh, minute=mm, second=0, microsecond=0
            )
            if cand.timestamp() < now_ts - 300:
                cand += dt.timedelta(days=7)
            return cand.timestamp()

    m_md = re.match(r"^([A-Za-z]{3})\s+(\d{1,2})\s+(\d{1,2}):(\d{2})$", text)
    if m_md and m_md.group(1).lower() in _MONTH_MAP:
        mon = _MONTH_MAP[m_md.group(1).lower()]
        day = int(m_md.group(2))
        hh, mm = int(m_md.group(3)), int(m_md.group(4))
        for year in (local_now.year, local_now.year + 1, local_now.year - 1):
            try:
                cand = local_now.replace(
                    year=year, month=mon, day=day, hour=hh, minute=mm, second=0, microsecond=0
                )
            except ValueError:
                continue
            diff = cand.timestamp() - now_ts
            if -7 * 86400 <= diff <= 300 * 86400:
                return cand.timestamp()
    return None


def _fb_format_countdown(seconds: float) -> str:
    if seconds <= 0:
        return "now"
    if seconds < 60:
        return "<1m"
    total_min = int(seconds // 60)
    if total_min < 60:
        return f"{total_min}m"
    hours, mins = divmod(total_min, 60)
    if hours < 24:
        return f"{hours}h {mins}m" if mins else f"{hours}h"
    days, rem_h = divmod(hours, 24)
    return f"{days}d {rem_h}h" if rem_h else f"{days}d"


def _fb_format_local_reset_label(epoch: float, *, now: float) -> str:
    local_now = dt.datetime.fromtimestamp(now).astimezone()
    local_ev = dt.datetime.fromtimestamp(epoch).astimezone()
    day_diff = (local_ev.date() - local_now.date()).days
    hm = local_ev.strftime("%H:%M")
    if day_diff <= 0:
        return hm
    if day_diff == 1:
        return f"Tom {hm}"
    if day_diff <= 6:
        return f"{local_ev.strftime('%a')} {hm}"
    return f"{local_ev.strftime('%b')} {local_ev.day} {hm}"


def _fallback_build_fleet_reset_radar(
    accounts_rows: Iterable[Any],
    quota_rows: Iterable[Any],
    *,
    account_notes: Mapping[int, str] | None = None,
    now: float | None = None,
    fable_guard: bool = True,
) -> _FallbackFleetResetRadar:
    """Clean contract-compatible fallback used only before ``cc_usage_widget.resets`` is merged."""
    from . import accounts as _accounts_mod

    now_ts = _now_ts() if now is None else float(now)
    notes = dict(account_notes or {})
    claude_list = [r for r in accounts_rows if getattr(r, "vendor", VENDOR_CLAUDE) == VENDOR_CLAUDE]
    codex_list = [r for r in quota_rows if getattr(r, "vendor", VENDOR_CODEX) == VENDOR_CODEX]
    fleet_has_fable = _accounts_mod.fleet_has_fable_accounts(claude_list, sentinels=notes)

    events: list[_FallbackResetEvent] = []
    claude_fable_free = 0.0
    claude_fable_total = 0
    claude_locked = 0
    codex_free = 0.0
    codex_total = 0
    codex_locked = 0

    credit_accounts: list[_FallbackResetCreditAccount] = []
    total_avail = 0
    live_avail = 0
    total_usable = 0

    def _add_row_events(
        row: Any,
        *,
        vendor: str,
        excluded_for_capacity: bool,
        no_fable: bool,
    ) -> None:
        alias = _sanitize_alias(getattr(row, "alias", ""), vendor=vendor, slot=int(row.slot))
        expired = {str(w).lower() for w in (getattr(row, "expired_windows", ()) or ())}
        raw_candidates: list[tuple[str, float | None, Any]] = []
        if getattr(row, "five_hour_resets_at", None) and "five_hour" not in expired:
            raw_candidates.append(("5h", _safe_float(getattr(row, "five_hour_pct", None)), row.five_hour_resets_at))
        if getattr(row, "seven_day_resets_at", None) and "seven_day" not in expired:
            raw_candidates.append(("7d", _safe_float(getattr(row, "seven_day_pct", None)), row.seven_day_resets_at))
        scoped_pct_map = {
            str(n): _safe_float(p) for n, p in (getattr(row, "scoped_windows", ()) or ())
        }
        for name, r_label in (getattr(row, "scoped_resets_at", ()) or ()):
            if str(name).lower() in expired:
                continue
            raw_candidates.append((str(name), scoped_pct_map.get(str(name)), r_label))

        by_minute: dict[int, tuple[str, float | None, float]] = {}
        for win, used, raw_ts in raw_candidates:
            ep = _fb_parse_reset_epoch(raw_ts, now=now_ts)
            if ep is None or ep <= now_ts - 30.0:
                continue
            minute_key = int(round(ep / 60.0))
            prev = by_minute.get(minute_key)
            if prev is None:
                by_minute[minute_key] = (win, used, ep)
            else:
                prev_win, prev_used, _ = prev
                cur_rank = (1 if win.lower().startswith("fable") else 0, float(used or -1.0))
                prev_rank = (1 if prev_win.lower().startswith("fable") else 0, float(prev_used or -1.0))
                if cur_rank > prev_rank:
                    by_minute[minute_key] = (win, used, ep)

        for win, used, ep in by_minute.values():
            sec = max(0.0, ep - now_ts)
            free = max(0.0, 100.0 - used) if used is not None else None
            if excluded_for_capacity or no_fable:
                kind = "upcoming"
            elif used is not None and used >= 85.0:
                kind = "unlock"
            elif win != "5h" and free is not None and free >= 25.0 and sec <= 48.0 * 3600.0:
                kind = "perishable"
            else:
                kind = "upcoming"
            events.append(
                _FallbackResetEvent(
                    vendor=vendor,
                    slot=int(row.slot),
                    alias=alias,
                    window=win,
                    used_pct=used,
                    free_pct=free,
                    resets_at_epoch=ep,
                    seconds_until=sec,
                    reset_label=_fb_format_local_reset_label(ep, now=now_ts),
                    countdown_label=_fb_format_countdown(sec),
                    kind=kind,
                    is_active=bool(getattr(row, "is_active", False)),
                    disabled=bool(getattr(row, "disabled", False)),
                    plan_label=str(getattr(row, "plan_type", "") or ""),
                    no_fable=no_fable,
                )
            )

    for r in claude_list:
        note = notes.get(r.slot) or str(getattr(r, "attention_note", "") or "")
        needs_relogin = bool(note) or (not getattr(r, "switchable", True) and not getattr(r, "disabled", False))
        disabled = bool(getattr(r, "disabled", False))
        no_fable = bool(fable_guard and fleet_has_fable and _accounts_mod.row_lacks_fable_quota(r))
        if needs_relogin and not disabled:
            claude_locked += 1
        elif not disabled and not no_fable:
            claude_fable_total += 1
            f_pct, _ = _fable_pct_and_reset(r)
            eff_used = f_pct if f_pct is not None else _safe_float(getattr(r, "seven_day_pct", None))
            if eff_used is not None:
                claude_fable_free += max(0.0, 100.0 - eff_used) / 100.0
            else:
                claude_fable_free += 1.0
        _add_row_events(r, vendor=VENDOR_CLAUDE, excluded_for_capacity=(disabled or needs_relogin), no_fable=no_fable)

    for r in codex_list:
        note = str(getattr(r, "attention_note", "") or "")
        kind_s = str(getattr(r, "attention_kind", "") or "")
        disabled = bool(getattr(r, "disabled", False))
        needs_relogin = kind_s == "warn" or "relogin" in note.lower() or "no access" in note.lower()
        avail = getattr(r, "reset_credits_available", None)
        usable = getattr(r, "reset_credits_usable", None)
        sd_used = _safe_float(getattr(r, "seven_day_pct", None))
        alias = _sanitize_alias(getattr(r, "alias", ""), vendor=VENDOR_CODEX, slot=int(r.slot))

        if isinstance(avail, int) and avail > 0:
            u_int = int(usable) if (isinstance(usable, int) and usable > 0 and not needs_relogin and not disabled) else 0
            total_avail += avail
            if not needs_relogin and not disabled:
                live_avail += avail
                total_usable += u_int
            credit_accounts.append(
                _FallbackResetCreditAccount(
                    vendor=VENDOR_CODEX,
                    slot=int(r.slot),
                    alias=alias,
                    available=avail,
                    usable=u_int,
                    used_pct=sd_used,
                    is_active=bool(getattr(r, "is_active", False)),
                    needs_relogin=needs_relogin,
                )
            )

        if needs_relogin and not disabled:
            codex_locked += 1
        elif not disabled:
            codex_total += 1
            if sd_used is not None:
                codex_free += max(0.0, 100.0 - sd_used) / 100.0
            elif getattr(r, "five_hour_pct", None) is not None:
                codex_free += max(0.0, 100.0 - float(r.five_hour_pct)) / 100.0

        _add_row_events(r, vendor=VENDOR_CODEX, excluded_for_capacity=(disabled or needs_relogin), no_fable=False)

    events.sort(key=lambda e: (e.resets_at_epoch, e.vendor, e.slot, e.window))
    unlocks = tuple(e for e in events if e.kind == "unlock")
    perishable = tuple(e for e in events if e.kind == "perishable")
    perishable_seats = sum((e.free_pct or 0.0) / 100.0 for e in perishable)

    claude_next_unlock = next((e for e in unlocks if e.vendor == VENDOR_CLAUDE), None)
    codex_next_unlock = next((e for e in unlocks if e.vendor == VENDOR_CODEX), None)

    rec: _FallbackFleetRecommendation | None = None
    usable_accts = [a for a in credit_accounts if a.usable > 0 and not a.needs_relogin]
    if usable_accts:
        top = sorted(usable_accts, key=lambda a: (not a.is_active, -(a.used_pct or 0.0)))[0]
        rec = _FallbackFleetRecommendation(
            kind="use_reset_credit",
            headline=f"Use {top.usable}× Codex reset credit on {top.alias}",
            detail=f"Banked reset credit is usable now on {top.alias} to instantly restore quota.",
            target_vendor=VENDOR_CODEX,
            target_slot=top.slot,
        )
    else:
        urgent_perish = [
            e for e in perishable if (e.free_pct or 0.0) >= 40.0 and e.seconds_until <= 36.0 * 3600.0
        ]
        if urgent_perish:
            p0 = urgent_perish[0]
            rec = _FallbackFleetRecommendation(
                kind="burn_perishable",
                headline=f"Burn {p0.free_pct:.0f}% free {p0.window} on {p0.alias} ({p0.countdown_label})",
                detail=f"{p0.alias} resets at {p0.reset_label} — harvest expiring quota before it rolls over.",
                target_vendor=p0.vendor,
                target_slot=p0.slot,
            )
        else:
            soon_unlocks = [e for e in unlocks if e.seconds_until <= 6.0 * 3600.0]
            if soon_unlocks and (claude_fable_free <= 1.5 or codex_free <= 1.5):
                u0 = soon_unlocks[0]
                rec = _FallbackFleetRecommendation(
                    kind="unlock_soon",
                    headline=f"{u0.alias} {u0.window} unlocks in {u0.countdown_label} ({u0.reset_label})",
                    detail="Capped seat reopens shortly to replenish low fleet capacity.",
                    target_vendor=u0.vendor,
                    target_slot=u0.slot,
                )
            elif claude_locked >= 2 or codex_locked >= 2:
                rec = _FallbackFleetRecommendation(
                    kind="relogin_capacity",
                    headline=f"Re-login {claude_locked + codex_locked} locked seat(s) to recover capacity",
                    detail=f"{claude_locked} Claude and {codex_locked} Codex account(s) need fresh auth.",
                    target_vendor=VENDOR_CLAUDE if claude_locked >= codex_locked else VENDOR_CODEX,
                    target_slot=None,
                )
            else:
                nxt = unlocks[0] if unlocks else (events[0] if events else None)
                nxt_txt = f" · next reset {nxt.alias} in {nxt.countdown_label}" if nxt else ""
                rec = _FallbackFleetRecommendation(
                    kind="healthy",
                    headline=f"Fleet healthy: {claude_fable_free:.1f} Fable + {codex_free:.1f} Codex seats free",
                    detail=f"{claude_fable_total} Fable and {codex_total} Codex live seat(s) tracked{nxt_txt}.",
                    target_vendor=None,
                    target_slot=None,
                )

    return _FallbackFleetResetRadar(
        generated_at=now_ts,
        events=tuple(events),
        unlocks=unlocks,
        perishable=perishable,
        credits=_FallbackResetCreditsSummary(
            total_available=total_avail,
            live_available=live_avail,
            total_usable=total_usable,
            accounts=tuple(credit_accounts),
        ),
        capacity=_FallbackFleetCapacitySummary(
            claude_fable_free_seats=round(claude_fable_free, 2),
            claude_fable_total_seats=claude_fable_total,
            claude_locked_relogin_seats=claude_locked,
            claude_next_unlock=claude_next_unlock,
            codex_free_seats=round(codex_free, 2),
            codex_total_seats=codex_total,
            codex_locked_relogin_seats=codex_locked,
            codex_next_unlock=codex_next_unlock,
            perishable_seats_48h=round(perishable_seats, 2),
        ),
        recommendation=rec,
    )


def _build_fleet_reset_radar(
    claude_rows: Iterable[Any],
    codex_rows: Iterable[Any],
    *,
    account_notes: Mapping[int, str] | None = None,
    now: float | None = None,
    fable_guard: bool = True,
) -> Any:
    """Build ``FleetResetRadar`` via canonical ``cc_usage_widget.resets`` (with pre-merge fallback)."""
    eff_now = _now_ts() if now is None else float(now)
    safe_claude = [_sanitize_account_row(r) for r in claude_rows]
    safe_codex = [_sanitize_account_row(r) for r in codex_rows]
    safe_notes = (
        {int(k): _scrub_emails(str(v)) for k, v in account_notes.items() if v}
        if account_notes
        else None
    )
    resets_mod = _load_resets_module()
    build_fn = getattr(resets_mod, "build_fleet_reset_radar", None) if resets_mod is not None else None
    if callable(build_fn):
        return build_fn(
            safe_claude,
            safe_codex,
            account_notes=safe_notes,
            now=eff_now,
            fable_guard=fable_guard,
        )
    return _fallback_build_fleet_reset_radar(
        safe_claude,
        safe_codex,
        account_notes=safe_notes,
        now=eff_now,
        fable_guard=fable_guard,
    )


def _load_live_reset_radar(*, now: float | None = None) -> Any:
    """Collect live Claude + Codex rows read-only and build ``FleetResetRadar``."""
    now_ts = _now_ts() if now is None else float(now)
    claude_rows, sentinels = _collect_claude_radar_rows()
    codex_rows = _collect_codex_quota_rows(now=now_ts)
    return _build_fleet_reset_radar(
        claude_rows,
        codex_rows,
        account_notes=sentinels,
        now=now_ts,
        fable_guard=_fable_guard_enabled(),
    )


def _vendor_icon(vendor: str) -> str:
    return "✦" if str(vendor).lower() == VENDOR_CLAUDE else "◈"


def _format_event_ref(ev: Any) -> str:
    vendor = str(getattr(ev, "vendor", VENDOR_CLAUDE))
    slot = int(getattr(ev, "slot", 0) or 0)
    alias = _sanitize_alias(getattr(ev, "alias", ""), vendor=vendor, slot=slot)
    win = _scrub_emails(str(getattr(ev, "window", "") or ""))
    icon = _vendor_icon(vendor)
    if vendor == VENDOR_CLAUDE:
        return f"{icon} #{slot} {alias} {win}".strip()
    return f"{icon} {alias} {win}".strip()


def _next_fleet_unlock(radar: Any) -> Any | None:
    unlocks = getattr(radar, "unlocks", ()) or ()
    if unlocks:
        return unlocks[0]
    cap = getattr(radar, "capacity", None)
    if cap is None:
        return None
    candidates = [
        ev
        for ev in (getattr(cap, "claude_next_unlock", None), getattr(cap, "codex_next_unlock", None))
        if ev is not None
    ]
    if not candidates:
        return None
    return min(candidates, key=lambda e: float(getattr(e, "seconds_until", 0.0)))


def _timeline_bucket(resets_at_epoch: float, now_ts: float) -> str:
    local_now = dt.datetime.fromtimestamp(now_ts).astimezone().date()
    local_ev = dt.datetime.fromtimestamp(float(resets_at_epoch)).astimezone().date()
    day_diff = (local_ev - local_now).days
    if day_diff <= 0:
        return "TODAY"
    if day_diff == 1:
        return "TOMORROW"
    return "THIS WEEK"


def _event_to_json(ev: Any, *, now_ts: float) -> dict[str, Any]:
    vendor = str(ev.vendor)
    slot = int(ev.slot)
    ep = float(ev.resets_at_epoch)
    return {
        "bucket": _timeline_bucket(ep, now_ts),
        "vendor": vendor,
        "slot": slot,
        "alias": _sanitize_alias(ev.alias, vendor=vendor, slot=slot),
        "window": _scrub_emails(str(ev.window)),
        "used_pct": ev.used_pct,
        "free_pct": ev.free_pct,
        "resets_at_epoch": ep,
        "seconds_until": float(ev.seconds_until),
        "reset_label": _scrub_emails(str(ev.reset_label)),
        "countdown_label": _scrub_emails(str(ev.countdown_label)),
        "kind": str(ev.kind),
        "is_active": bool(ev.is_active),
        "disabled": bool(ev.disabled),
        "plan_label": _scrub_emails(str(ev.plan_label or "")),
        "no_fable": bool(ev.no_fable),
    }


def _radar_to_json(radar: Any, *, now_ts: float | None = None) -> dict[str, Any]:
    """Serialize ``FleetResetRadar`` to clean machine-readable JSON (strictly aliases & metrics)."""
    ref_now = (
        float(now_ts)
        if now_ts is not None
        else float(getattr(radar, "generated_at", _now_ts()))
    )
    cap = radar.capacity
    cred = radar.credits
    rec = radar.recommendation

    events_json = [_event_to_json(ev, now_ts=ref_now) for ev in (radar.events or ())]
    timeline: dict[str, list[dict[str, Any]]] = {
        "TODAY": [],
        "TOMORROW": [],
        "THIS WEEK": [],
    }
    for item in events_json:
        timeline[item["bucket"]].append(item)

    credit_accounts_json = [
        {
            "vendor": str(a.vendor),
            "slot": int(a.slot),
            "alias": _sanitize_alias(a.alias, vendor=str(a.vendor), slot=int(a.slot)),
            "available": int(a.available),
            "usable": int(a.usable),
            "used_pct": a.used_pct,
            "is_active": bool(a.is_active),
            "needs_relogin": bool(a.needs_relogin),
        }
        for a in (cred.accounts or ())
    ]

    rec_json = (
        {
            "kind": str(rec.kind),
            "headline": _scrub_emails(str(rec.headline)),
            "detail": _scrub_emails(str(rec.detail)),
            "target_vendor": rec.target_vendor,
            "target_slot": rec.target_slot,
        }
        if rec is not None
        else None
    )

    return {
        "generated_at": float(getattr(radar, "generated_at", ref_now)),
        "capacity": {
            "claude_fable_free_seats": float(cap.claude_fable_free_seats),
            "claude_fable_total_seats": int(cap.claude_fable_total_seats),
            "claude_locked_relogin_seats": int(cap.claude_locked_relogin_seats),
            "claude_next_unlock": (
                _event_to_json(cap.claude_next_unlock, now_ts=ref_now)
                if cap.claude_next_unlock is not None
                else None
            ),
            "codex_free_seats": float(cap.codex_free_seats),
            "codex_total_seats": int(cap.codex_total_seats),
            "codex_locked_relogin_seats": int(cap.codex_locked_relogin_seats),
            "codex_next_unlock": (
                _event_to_json(cap.codex_next_unlock, now_ts=ref_now)
                if cap.codex_next_unlock is not None
                else None
            ),
            "perishable_seats_48h": float(cap.perishable_seats_48h),
        },
        "credits": {
            "total_available": int(cred.total_available),
            "live_available": int(cred.live_available),
            "total_usable": int(cred.total_usable),
            "accounts": credit_accounts_json,
        },
        "recommendation": rec_json,
        "events": events_json,
        "timeline": timeline,
        "unlocks": [_event_to_json(ev, now_ts=ref_now) for ev in (radar.unlocks or ())],
        "perishable": [_event_to_json(ev, now_ts=ref_now) for ev in (radar.perishable or ())],
    }


def _format_status_radar_lines(radar: Any) -> tuple[str, str]:
    """Build the compact 2-line Reset Radar summary block for ``bswap status``."""
    cap = radar.capacity
    cred = radar.credits
    rec = radar.recommendation
    nxt = _next_fleet_unlock(radar)

    if nxt is not None:
        unlock_txt = (
            f"{ORANGE}🔓 {_format_event_ref(nxt)}{RESET} "
            f"in {BOLD}{nxt.countdown_label}{RESET} {DIM}({nxt.reset_label}){RESET}"
        )
    elif radar.events:
        ev0 = radar.events[0]
        unlock_txt = (
            f"{DIM}none capped (next reset {_format_event_ref(ev0)} "
            f"in {ev0.countdown_label}){RESET}"
        )
    else:
        unlock_txt = f"{DIM}none queued{RESET}"

    if cred.total_usable > 0:
        cred_txt = (
            f"{GREEN}{BOLD}{cred.live_available}× live "
            f"({cred.total_usable}× usable now){RESET}"
        )
    elif cred.live_available > 0 or cred.total_available > 0:
        extra = (
            f" · {cred.total_available}× total"
            if cred.total_available > cred.live_available
            else ""
        )
        cred_txt = f"{GOLD}{cred.live_available}× live ({cred.total_usable}× usable now{extra}){RESET}"
    else:
        cred_txt = f"{DIM}0 banked{RESET}"

    line1 = (
        f"  {BOLD}{CYAN}🔭 Reset Radar:{RESET}  Next Unlock: {unlock_txt}  "
        f"{DIM}│{RESET}  Codex Credits: {cred_txt}"
    )

    if rec is not None:
        headline = _scrub_emails(str(rec.headline or ""))
        detail = _scrub_emails(str(rec.detail or ""))
        rec_color = {
            "use_reset_credit": GREEN,
            "burn_perishable": GOLD,
            "unlock_soon": CYAN,
            "relogin_capacity": RED,
        }.get(str(rec.kind or ""), GREEN)
        detail_part = f" {DIM}— {detail}{RESET}" if detail else ""
        line2 = f"     {BOLD}Advisor:{RESET} {rec_color}{headline}{RESET}{detail_part}"
    else:
        line2 = (
            f"     {DIM}Fleet: ✦ Fable {cap.claude_fable_free_seats:.1f}/{cap.claude_fable_total_seats} free"
            f" · ◈ Codex {cap.codex_free_seats:.1f}/{cap.codex_total_seats} free (`bswap resets`){RESET}"
        )
    return line1, line2


def _format_doctor_radar_line(radar: Any) -> str:
    """Build the Reset Radar diagnostic line for ``bswap doctor``."""
    cap = radar.capacity
    cred = radar.credits
    unlocks = tuple(radar.unlocks or ())
    perishable = tuple(radar.perishable or ())
    imminent = [e for e in unlocks if float(e.seconds_until) <= 6.0 * 3600.0]

    if imminent:
        u0 = imminent[0]
        unlock_part = f"{len(imminent)} imminent unlock ({_format_event_ref(u0)} in {u0.countdown_label})"
    elif unlocks:
        u0 = unlocks[0]
        unlock_part = f"next unlock {_format_event_ref(u0)} in {u0.countdown_label}"
    else:
        unlock_part = "no capped unlocks"

    if cap.perishable_seats_48h > 0 or perishable:
        perish_part = f"{cap.perishable_seats_48h:.1f} perishable seat(s) <48h"
    else:
        perish_part = "0 perishable <48h"

    if cred.total_usable > 0:
        cred_part = f"{cred.live_available}× live Codex reset credits ({cred.total_usable}× usable now)"
    elif cred.live_available > 0 or cred.total_available > 0:
        extra = (
            f", {cred.total_available}× total"
            if cred.total_available > cred.live_available
            else ""
        )
        cred_part = f"{cred.live_available}× live Codex reset credits{extra}"
    else:
        cred_part = "0 banked Codex reset credits"

    notable = bool(imminent or perishable or cred.total_usable > 0)
    color = GOLD if notable else GREEN
    icon = "!" if notable else "✓"
    return (
        f"     {color}{icon} Reset Radar: {unlock_part} · {perish_part} · {cred_part}{RESET} "
        f"{DIM}(`bswap resets`){RESET}"
    )


def _cmd_resets(args: list[str]) -> int:
    """Unified Claude + Codex Reset Radar & Banked Reset Credits CLI dashboard."""
    if any(a in {"-h", "--help"} for a in args):
        print(f"{BOLD}Usage:{RESET} {ORANGE}bswap resets [--json]{RESET}  {DIM}(aliases: schedule, calendar, unlocks){RESET}")
        return 0

    as_json = False
    for arg in args:
        if arg in {"--json", "-j"}:
            as_json = True
        else:
            print(
                f"{RED}Unknown option for `bswap resets`: {arg!r}. Usage: bswap resets [--json]{RESET}",
                file=sys.stderr,
            )
            return 2

    now_ts = _now_ts()
    radar = _load_live_reset_radar(now=now_ts)

    if as_json:
        print(json.dumps(_radar_to_json(radar, now_ts=now_ts), indent=2))
        return 0

    cap = radar.capacity
    cred = radar.credits
    rec = radar.recommendation
    ref_now = float(getattr(radar, "generated_at", now_ts))

    _print_banner()
    print(f"{BOLD}{ORANGE}━━━ 🔭 BELKINS UNIFIED RESET RADAR & BANKED CREDITS (Claude ✦ + Codex ◈) ━━━{RESET}\n")

    # Section 1: Fleet Capacity & Banked Credits Summary
    print(f"  {BOLD}{CYAN}1. Fleet Capacity & Banked Credits{RESET}")
    if cap.claude_next_unlock is not None:
        cu = cap.claude_next_unlock
        c_unlock = f"{ORANGE}🔓 {_format_event_ref(cu)}{RESET} in {BOLD}{cu.countdown_label}{RESET} {DIM}({cu.reset_label}){RESET}"
    else:
        c_unlock = f"{DIM}none capped{RESET}"
    c_color = GREEN if cap.claude_fable_free_seats > 0 else (DIM if cap.claude_fable_total_seats == 0 else RED)
    print(
        f"     {ORANGE}✦ Claude Fable:{RESET}  {c_color}{BOLD}{cap.claude_fable_free_seats:.1f} / {cap.claude_fable_total_seats}{RESET} seats free  "
        f"{DIM}│{RESET}  Next unlock: {c_unlock}"
    )

    if cap.codex_next_unlock is not None:
        xu = cap.codex_next_unlock
        x_unlock = f"{ORANGE}🔓 {_format_event_ref(xu)}{RESET} in {BOLD}{xu.countdown_label}{RESET} {DIM}({xu.reset_label}){RESET}"
    else:
        x_unlock = f"{DIM}none capped{RESET}"
    x_color = GREEN if cap.codex_free_seats > 0 else (DIM if cap.codex_total_seats == 0 else GOLD)
    print(
        f"     {CYAN}◈ Codex Fleet:{RESET}   {x_color}{BOLD}{cap.codex_free_seats:.1f} / {cap.codex_total_seats}{RESET} seats free  "
        f"{DIM}│{RESET}  Next unlock: {x_unlock}"
    )

    extra_total = (
        f" · {cred.total_available}× total incl. relogin"
        if cred.total_available > cred.live_available
        else ""
    )
    cred_color = GREEN if cred.total_usable > 0 else (GOLD if cred.live_available > 0 else DIM)
    print(
        f"     {GOLD}↺ Reset Credits:{RESET} {cred_color}{BOLD}{cred.live_available}× live{RESET} · "
        f"{cred_color}{BOLD}{cred.total_usable}× usable now{RESET}{DIM}{extra_total}{RESET}"
    )
    for acct in cred.accounts or ():
        a_alias = _sanitize_alias(acct.alias, vendor=str(acct.vendor), slot=int(acct.slot))
        a_icon = _vendor_icon(str(acct.vendor))
        a_mark = f"{GREEN}●{RESET} " if acct.is_active else ""
        parts = [f"{acct.available}× banked"]
        if acct.usable > 0:
            parts.append(f"{GREEN}{acct.usable}× usable now{RESET}")
        if acct.used_pct is not None:
            parts.append(f"{acct.used_pct:.0f}% used")
        if acct.needs_relogin:
            parts.append(f"{RED}relogin needed{RESET}")
        print(f"       {DIM}↳{RESET} {a_mark}{a_icon} {BOLD}{a_alias}{RESET}: {' · '.join(parts)}")

    perish_color = GOLD if cap.perishable_seats_48h > 0 else DIM
    locked_total = int(cap.claude_locked_relogin_seats) + int(cap.codex_locked_relogin_seats)
    locked_color = RED if locked_total > 0 else DIM
    print(
        f"     {perish_color}⏳ Perishable <48h:{RESET} {BOLD}{cap.perishable_seats_48h:.1f}{RESET} seats  "
        f"{DIM}│{RESET}  {locked_color}🔒 Locked (re-login):{RESET} "
        f"{cap.claude_locked_relogin_seats} Claude · {cap.codex_locked_relogin_seats} Codex"
    )
    print()

    # Section 2: Chronological Unified Reset Timeline
    print(f"  {BOLD}{CYAN}2. Chronological Unified Reset Timeline{RESET}")
    grouped: dict[str, list[Any]] = {"TODAY": [], "TOMORROW": [], "THIS WEEK": []}
    for ev in sorted(
        radar.events or (),
        key=lambda e: (float(e.resets_at_epoch), str(e.vendor), int(e.slot), str(e.window)),
    ):
        grouped[_timeline_bucket(float(ev.resets_at_epoch), ref_now)].append(ev)

    if not any(grouped.values()):
        print(f"     {DIM}No upcoming Claude or Codex resets reported yet.{RESET}\n")
    else:
        for bucket in ("TODAY", "TOMORROW", "THIS WEEK"):
            bucket_events = grouped[bucket]
            if not bucket_events:
                continue
            print(f"     {BOLD}{GOLD}{bucket}{RESET}")
            for ev in bucket_events:
                kind = str(ev.kind or "upcoming")
                if kind == "unlock":
                    u_col = RED if (ev.used_pct is not None and ev.used_pct >= 95.0) else ORANGE
                    badge = f"{u_col}🔓 UNLOCK  {RESET}"
                elif kind == "perishable":
                    badge = f"{GOLD}⏳ EXPIRING{RESET}"
                else:
                    badge = f"{CYAN}↺  RESET   {RESET}"

                v_col = ORANGE if ev.vendor == VENDOR_CLAUDE else CYAN
                v_glyph = _vendor_icon(str(ev.vendor))
                alias = _sanitize_alias(ev.alias, vendor=str(ev.vendor), slot=int(ev.slot))
                who = f"#{ev.slot} {alias}" if ev.vendor == VENDOR_CLAUDE else alias
                active_dot = f"{GREEN}●{RESET}" if ev.is_active else " "
                pct_txt = f"{ev.used_pct:3.0f}% used" if ev.used_pct is not None else "  — used"
                win_txt = _scrub_emails(str(ev.window or ""))
                tags: list[str] = []
                if kind == "perishable" and ev.free_pct is not None:
                    tags.append(f"{GOLD}{ev.free_pct:.0f}% free{RESET}")
                if ev.no_fable:
                    tags.append(f"{DIM}no-Fable{RESET}")
                if ev.disabled:
                    tags.append(f"{DIM}disabled{RESET}")
                tag_s = f"  [{', '.join(tags)}]" if tags else ""
                print(
                    f"      {active_dot} {badge}  {v_col}{v_glyph}{RESET} {BOLD}{who:<20}{RESET} "
                    f"{win_txt:<10} {pct_txt:<9}  in {BOLD}{ev.countdown_label:<8}{RESET} "
                    f"{DIM}({ev.reset_label}){RESET}{tag_s}"
                )
            print()

    # Section 3: Smart Fleet Advisor
    print(f"  {BOLD}{CYAN}3. Smart Fleet Advisor{RESET}")
    if rec is not None:
        rec_icon, rec_color = {
            "use_reset_credit": ("↺", GREEN),
            "burn_perishable": ("⏳", GOLD),
            "unlock_soon": ("🔓", CYAN),
            "relogin_capacity": ("🔒", RED),
            "healthy": ("✓", GREEN),
        }.get(str(rec.kind or ""), ("💡", GREEN))
        headline = _scrub_emails(str(rec.headline or ""))
        detail = _scrub_emails(str(rec.detail or ""))
        print(f"     {rec_color}{rec_icon} {BOLD}{headline}{RESET}")
        if detail:
            print(f"       {DIM}{detail}{RESET}")
    else:
        print(f"     {GREEN}✓ Fleet capacity balanced — no urgent reset actions right now.{RESET}")
    print()
    return 0


# ---------------------------------------------------------------------------
# Antigravity & Gemini Models Availability CLI (`bswap agy`)
# ---------------------------------------------------------------------------

_AGY_VALID_PLANS: tuple[str, ...] = ("auto", "free", "pro", "ultra", "enterprise")

_AGY_FAMILY_LABELS: dict[str, str] = {
    "gemini-4": "Gemini 4",
    "gemini-3": "Gemini 3",
    "partner": "Partner",
}

_AGY_PROBE_LABELS: dict[str, str] = {
    "live_api+cli": "Live API + CLI",
    "live_api": "Live API",
    "cli_live": "CLI Live",
    "statusline": "StatusLine",
    "local_catalog": "Local Catalog",
    "disabled": "Disabled",
}


def _agy_api_key_path() -> Path:
    """Resolve ``gemini_api_key.json`` (env override or active data home)."""
    override = (os.environ.get("CC_USAGE_WIDGET_GEMINI_API_KEY_PATH") or "").strip()
    if override:
        return Path(override).expanduser()
    return _data_home() / "gemini_api_key.json"


def _agy_snapshot_path() -> Path:
    """Resolve ``antigravity_snapshot.json`` (env override or active data home)."""
    override = (os.environ.get("CC_USAGE_WIDGET_ANTIGRAVITY_SNAPSHOT") or "").strip()
    if override:
        return Path(override).expanduser()
    return _data_home() / "antigravity_snapshot.json"


def _agy_statusline_path() -> Path:
    """Resolve ``antigravity_statusline.json`` (env override or active data home)."""
    override = (os.environ.get("CC_USAGE_WIDGET_ANTIGRAVITY_STATUSLINE") or "").strip()
    if override:
        return Path(override).expanduser()
    return _data_home() / "antigravity_statusline.json"


def _fmt_ctx_tokens(tokens: int | None) -> str:
    if tokens is None or tokens <= 0:
        return "—"
    if tokens >= 1_000_000:
        # 1_048_576 -> 1M, 2_097_152 -> 2M
        m = tokens / 1_048_576.0
        if abs(m - round(m)) < 0.08:
            return f"{int(round(m))}M"
        return f"{tokens / 1_000_000.0:.1f}M"
    if tokens >= 1_000:
        return f"{int(round(tokens / 1_000.0))}K"
    return str(tokens)


def _format_agy_model_meta(row: Any) -> str:
    parts: list[str] = []
    ctx = _fmt_ctx_tokens(getattr(row, "context_tokens", None))
    if ctx != "—":
        parts.append(f"{ctx} ctx")
    levels = tuple(getattr(row, "thinking_levels", ()) or ())
    if levels:
        parts.append(str(levels[-1]))
    dep = getattr(row, "deprecation_date", None)
    if dep:
        parts.append(f"sunset {dep}")
    return " · ".join(parts) if parts else "—"


def _agy_status_pill(row: Any) -> tuple[str, str]:
    """Return ``(color, pill_text)`` for one ``AntigravityModelRow``."""
    status = str(getattr(row, "status", "plan_ok") or "plan_ok")
    label = str(getattr(row, "status_label", "") or status)
    if status == "ready":
        return GREEN, f"[{label}]"
    if status == "plan_ok":
        return CYAN, f"[{label}]"
    if status in {"warn", "degraded"}:
        return GOLD, f"[{label}]"
    if status in {"capped", "unavailable"}:
        return RED, f"[{label}]"
    return DIM, f"[{label}]"


def _load_antigravity_snapshot(
    *,
    plan: str | None = None,
    live: bool = False,
    respect_disabled: bool = False,
    probe_gcp: bool = True,
) -> Any | None:
    """Load cached or freshly collected ``AntigravitySnapshot`` cleanly."""
    from . import antigravity as agy_mod

    store = _widget_settings_store()
    enabled = bool(store.get("antigravity_enabled", True))
    if respect_disabled and not enabled:
        return None

    cfg_plan = agy_mod.normalize_plan_tier(
        plan if plan is not None else str(store.get("antigravity_plan", "auto") or "auto")
    )
    poll_interval = float(store.get("antigravity_poll_interval_seconds", 300) or 300)
    poll_interval = max(60.0, min(3600.0, poll_interval))
    snap_path = _agy_snapshot_path()

    if not live and snap_path.is_file():
        try:
            raw = json.loads(snap_path.read_text(encoding="utf-8", errors="replace"))
            cached = agy_mod.snapshot_from_dict(raw)
        except Exception:
            cached = None
        if cached is not None:
            if respect_disabled and cached.probe_mode == "disabled":
                return None
            age = max(0.0, _now_ts() - float(cached.generated_at))
            plan_matches = (plan is None) or (cached.plan_tier == cfg_plan)
            max_age = 3600.0 if not probe_gcp else poll_interval
            if plan_matches and age <= max_age:
                return cached

    snap = agy_mod.collect_antigravity_snapshot(
        enabled=True if not respect_disabled else enabled,
        configured_plan=cfg_plan,
        statusline_path=_agy_statusline_path(),
        api_key_path=_agy_api_key_path(),
        probe_gcp=probe_gcp,
    )
    if snap.probe_mode != "disabled" and (live or probe_gcp):
        try:
            _atomic_write_json(snap_path, agy_mod.snapshot_to_dict(snap))
            os.chmod(snap_path, 0o600)
        except OSError:
            pass
    return snap


def _format_status_antigravity_line(snap: Any) -> str | None:
    """Build the concise 1-line Antigravity & Gemini summary for ``bswap status``."""
    if snap is None or str(getattr(snap, "probe_mode", "")) == "disabled":
        return None
    models = tuple(getattr(snap, "models", ()) or ())
    g4 = [m for m in models if getattr(m, "family", "") == "gemini-4"]
    target_rows = g4 if g4 else [m for m in models if getattr(m, "family", "") != "partner"]
    if not target_rows:
        return None

    live_ready = sum(1 for m in target_rows if getattr(m, "status", "") == "ready")
    plan_ok = sum(1 for m in target_rows if getattr(m, "status", "") in {"ready", "plan_ok"})
    capped = sum(1 for m in target_rows if getattr(m, "status", "") == "capped")
    degraded = sum(1 for m in target_rows if getattr(m, "status", "") == "degraded")

    fam_label = "Gemini 4" if g4 else "Gemini"
    if capped:
        avail_txt = f"{RED}{capped}/{len(target_rows)} capped{RESET}"
    elif degraded:
        avail_txt = f"{GOLD}{fam_label} degraded{RESET}"
    elif live_ready > 0:
        avail_txt = f"{GREEN}{fam_label} {live_ready}/{len(target_rows)} ready{RESET}"
    else:
        avail_txt = f"{CYAN}{fam_label} {plan_ok}/{len(target_rows)} plan-ok{RESET}"

    parts: list[str] = [avail_txt]

    act = getattr(snap, "activity", None)
    if act is not None:
        if getattr(act, "app_installed", False):
            ver = f" v{act.app_version}" if getattr(act, "app_version", "") else ""
            parts.append(f"App{ver}")
        elif getattr(act, "cli_installed", False):
            ver = f" v{act.cli_version}" if getattr(act, "cli_version", "") else ""
            parts.append(f"CLI{ver}")

    sh = getattr(snap, "service_health", None)
    sh_status = str(getattr(sh, "status", "unknown") or "unknown")
    if sh_status == "operational":
        parts.append(f"{GREEN}GCP ok{RESET}")
    elif sh_status == "degraded":
        parts.append(f"{GOLD}GCP degraded{RESET}")
    elif sh_status == "outage":
        parts.append(f"{RED}GCP outage{RESET}")

    buckets = tuple(getattr(snap, "quota_buckets", ()) or ())
    if buckets:
        b0 = buckets[0]
        if getattr(b0, "used_pct", None) is not None:
            parts.append(f"{b0.label} {float(b0.used_pct):.0f}% used")

    return (
        f"  {BOLD}{CYAN}✦ Antigravity / Gemini:{RESET}  "
        f"{f' {DIM}·{RESET} '.join(parts)}  {DIM}(`bswap agy`){RESET}"
    )


def _cmd_agy_key(args: list[str]) -> int:
    """Manage the ``0o600`` Gemini Developer API key (NEVER echoes/prints/logs the key)."""
    from . import antigravity as agy_mod

    if any(a in {"-h", "--help"} for a in args):
        print(
            f"{BOLD}Usage:{RESET} {ORANGE}bswap agy key [status|set [--stdin] [--base-url <url>]|clear]{RESET}\n"
            f"  {DIM}Stores key atomically with 0600 permissions; key material is never echoed or logged.{RESET}"
        )
        return 0

    action = args[0].strip().lower() if args else "status"
    rest = args[1:] if args else []
    key_path = _agy_api_key_path()

    if action in {"status", "show", "check"}:
        st = agy_mod.gemini_api_key_status(path=key_path)
        cfg_txt = f"{GREEN}Configured{RESET}" if st["configured"] else f"{DIM}Not configured{RESET}"
        print(f"  {BOLD}Gemini Developer API Key:{RESET} {cfg_txt}")
        print(f"    Source:   {CYAN}{st['source']}{RESET}")
        print(f"    Key file: {DIM}{st['path']}{RESET}")
        print(f"    Base URL: {DIM}{st['base_url']}{RESET}")
        if st.get("error"):
            print(f"    {RED}⚠ {st['error']}{RESET}")
        return 0

    if action == "set":
        use_stdin = False
        base_url: str | None = None
        i = 0
        while i < len(rest):
            tok = rest[i]
            if tok == "--stdin":
                use_stdin = True
                i += 1
            elif tok == "--base-url":
                if i + 1 >= len(rest):
                    print(f"{RED}✗ --base-url requires a URL argument.{RESET}", file=sys.stderr)
                    return 2
                base_url = rest[i + 1].strip()
                i += 2
            elif tok.startswith("--base-url="):
                base_url = tok.split("=", 1)[1].strip()
                i += 1
            else:
                print(
                    f"{RED}✗ Do not pass API keys on the command line (visible in shell history/ps).{RESET}\n"
                    f"  Use interactive prompt ({ORANGE}bswap agy key set{RESET}) or pipe with {ORANGE}--stdin{RESET}.",
                    file=sys.stderr,
                )
                return 2

        if use_stdin:
            raw_lines = [ln.strip() for ln in sys.stdin.read().splitlines() if ln.strip()]
            secret_key = raw_lines[0] if raw_lines else ""
        else:
            try:
                secret_key = getpass.getpass("Gemini Developer API key (input hidden): ").strip()
            except (EOFError, KeyboardInterrupt):
                print(f"\n{GOLD}Cancelled.{RESET}", file=sys.stderr)
                return 1

        if not secret_key:
            print(f"{RED}✗ Gemini API key must not be empty.{RESET}", file=sys.stderr)
            return 2

        try:
            saved_path = agy_mod.save_gemini_api_key(secret_key, path=key_path, base_url=base_url)
        except Exception as exc:
            # Never allow exception details to contain secret_key.
            safe_err = str(exc).replace(secret_key, "[redacted]")
            print(f"{RED}✗ Could not save Gemini API key: {safe_err}{RESET}", file=sys.stderr)
            return 1

        _notify_panel_wake(("antigravity",))
        print(
            f"{GREEN}✓ Saved Gemini Developer API key securely to {saved_path} (mode 0600).{RESET}\n"
            f"  {DIM}Run `bswap agy --live` to verify live model availability.{RESET}"
        )
        return 0

    if action in {"clear", "remove", "delete", "unset"}:
        removed = agy_mod.clear_gemini_api_key(path=key_path)
        _notify_panel_wake(("antigravity",))
        if removed:
            print(f"{GREEN}✓ Removed stored Gemini API key file ({key_path}).{RESET}")
        else:
            print(f"{DIM}No stored Gemini API key file present at {key_path}.{RESET}")
        if os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"):
            print(
                f"  {GOLD}ℹ Note: GEMINI_API_KEY / GOOGLE_API_KEY is still set in your shell environment.{RESET}"
            )
        return 0

    print(
        f"{RED}Unknown action for `bswap agy key`: {action!r}. "
        f"Usage: bswap agy key [status|set [--stdin]|clear]{RESET}",
        file=sys.stderr,
    )
    return 2


def _cmd_agy_hook(args: list[str]) -> int:
    """Print the documented Antigravity CLI ``statusLine`` bridge configuration snippet."""
    from . import antigravity as agy_mod

    if any(a in {"-h", "--help"} for a in args):
        print(f"{BOLD}Usage:{RESET} {ORANGE}bswap agy hook [--json]{RESET}")
        return 0

    sl_path = _agy_statusline_path()
    snippet = agy_mod.statusline_hook_snippet(target_path=sl_path)
    if "--json" in args or "--raw" in args:
        print(snippet)
        return 0

    print(f"{BOLD}{ORANGE}━━━ ✦ ANTIGRAVITY CLI STATUSLINE HOOK ━━━{RESET}")
    print(
        f"  Add this block to {BOLD}~/.gemini/antigravity-cli/settings.json{RESET} to stream scrubbed\n"
        f"  quota buckets & reset timestamps (0600, zero emails/paths) to:\n"
        f"  {CYAN}{sl_path}{RESET}\n"
    )
    print(snippet)
    print()
    return 0


def _cmd_agy(args: list[str]) -> int:
    """Antigravity & Gemini Models availability CLI (`bswap agy`, aliases: `antigravity`, `gemini`)."""
    from . import antigravity as agy_mod

    if args and args[0].lower() in {"-h", "--help", "help"}:
        print(
            f"{BOLD}Usage:{RESET} {ORANGE}bswap agy [status|models|key|hook] [--all] [--plan <tier>] [--live] [--json]{RESET}\n"
            f"  {DIM}Aliases: `bswap antigravity`, `bswap gemini`{RESET}\n"
            f"  {ORANGE}bswap agy [status|models]{RESET}  Show Gemini & Antigravity model availability matrix\n"
            f"    {DIM}--all                 Include Antigravity Partner models (Claude Opus/Sonnet 5.5){RESET}\n"
            f"    {DIM}--plan <tier>         Override plan tier (auto|free|pro|ultra|enterprise){RESET}\n"
            f"    {DIM}--live / --refresh    Force fresh live probe (bypass cached snapshot){RESET}\n"
            f"    {DIM}--json                Emit secret-free, ANSI-free JSON snapshot{RESET}\n"
            f"  {ORANGE}bswap agy key [status|set [--stdin]|clear]{RESET}  Manage 0600 Gemini API key\n"
            f"  {ORANGE}bswap agy hook{RESET}            Print ~/.gemini/antigravity-cli/settings.json statusLine snippet"
        )
        return 0

    if args:
        sub0 = args[0].strip().lower()
        if sub0 == "key":
            return _cmd_agy_key(args[1:])
        if sub0 == "hook":
            return _cmd_agy_hook(args[1:])

    include_all = False
    plan_override: str | None = None
    force_live = False
    as_json = False

    idx = 0
    if args and args[0].strip().lower() in {"status", "models", "list"}:
        idx = 1

    while idx < len(args):
        tok = args[idx]
        if tok in {"-h", "--help"}:
            return _cmd_agy(["--help"])
        if tok in {"--all", "-a"}:
            include_all = True
            idx += 1
        elif tok in {"--live", "--refresh", "-r"}:
            force_live = True
            idx += 1
        elif tok in {"--json", "-j"}:
            as_json = True
            idx += 1
        elif tok == "--plan":
            if idx + 1 >= len(args):
                print(
                    f"{RED}✗ --plan requires one of: {', '.join(_AGY_VALID_PLANS)}{RESET}",
                    file=sys.stderr,
                )
                return 2
            cand = args[idx + 1].strip().lower()
            if cand not in _AGY_VALID_PLANS:
                print(
                    f"{RED}✗ Invalid --plan {args[idx + 1]!r}. Choose from: {', '.join(_AGY_VALID_PLANS)}{RESET}",
                    file=sys.stderr,
                )
                return 2
            plan_override = cand
            idx += 2
        elif tok.startswith("--plan="):
            cand = tok.split("=", 1)[1].strip().lower()
            if cand not in _AGY_VALID_PLANS:
                print(
                    f"{RED}✗ Invalid --plan {cand!r}. Choose from: {', '.join(_AGY_VALID_PLANS)}{RESET}",
                    file=sys.stderr,
                )
                return 2
            plan_override = cand
            idx += 1
        else:
            print(
                f"{RED}✗ Unknown option or subcommand for `bswap agy`: {tok!r}. "
                f"Run `bswap agy --help` for usage.{RESET}",
                file=sys.stderr,
            )
            return 2

    snap = _load_antigravity_snapshot(
        plan=plan_override,
        live=force_live,
        respect_disabled=False,
        probe_gcp=True,
    )
    if snap is None:
        print(f"{RED}✗ Antigravity snapshot unavailable.{RESET}", file=sys.stderr)
        return 1

    if as_json:
        payload = agy_mod.snapshot_to_dict(snap)
        print(json.dumps(payload, indent=2))
        return 0

    _print_banner()
    print(f"{BOLD}{ORANGE}━━━ ✦ ANTIGRAVITY & GEMINI MODELS AVAILABILITY ━━━{RESET}\n")

    plan_lbl = str(snap.plan_tier or "auto").title()
    probe_lbl = _AGY_PROBE_LABELS.get(str(snap.probe_mode), str(snap.probe_mode))
    probe_extra = ""
    if snap.api_http_status == 200 and snap.api_latency_ms is not None:
        probe_extra = f" ({snap.api_http_status} · {snap.api_latency_ms:.0f}ms)"
    elif snap.api_error:
        probe_extra = f" ({RED}{snap.api_error}{RESET})"
    probe_col = GREEN if snap.probe_mode in {"live_api+cli", "live_api", "cli_live"} else CYAN
    print(
        f"  {BOLD}Plan Tier:{RESET} {CYAN}{plan_lbl}{RESET}  "
        f"{DIM}│{RESET}  {BOLD}Probe:{RESET} {probe_col}{probe_lbl}{RESET}{probe_extra}"
    )

    act = snap.activity
    app_s = f"v{act.app_version}" if act.app_installed and act.app_version else ("installed" if act.app_installed else "—")
    ide_s = f"v{act.ide_version}" if act.ide_installed and act.ide_version else ("installed" if act.ide_installed else "—")
    cli_s = f"v{act.cli_version}" if act.cli_installed and act.cli_version else ("installed" if act.cli_installed else "—")
    surf_extra = f" · {act.plugin_count} plugins" if act.plugin_count > 0 else ""
    if act.configured_model:
        surf_extra += f" · model={act.configured_model}"
    print(
        f"  {BOLD}Surfaces:{RESET}  App {app_s} · IDE {ide_s} · CLI {cli_s}{DIM}{surf_extra}{RESET}"
    )

    if act.total_conversations > 0 or act.active_24h > 0 or act.running_conversations > 0:
        print(
            f"  {BOLD}Activity:{RESET}  {act.active_24h} active (24h) · "
            f"{act.running_conversations} running · {act.total_conversations} total conversations"
        )

    sh = snap.service_health
    sh_col = {
        "operational": GREEN,
        "degraded": GOLD,
        "outage": RED,
    }.get(str(sh.status), DIM)
    sh_dot = "●" if sh.status in {"operational", "degraded", "outage"} else "·"
    sh_head = f" — {sh.headline}" if sh.headline else ""
    inc_s = f" ({sh.active_incidents} active)" if sh.active_incidents > 0 else ""
    print(
        f"  {BOLD}GCP Gemini Health:{RESET} {sh_col}{sh_dot} {str(sh.status).title()}{inc_s}{RESET}{DIM}{sh_head}{RESET}"
    )

    if snap.quota_buckets:
        print(f"\n  {BOLD}{CYAN}Live Quota Buckets{RESET}")
        for b in snap.quota_buckets:
            used = b.used_pct
            pct_s = f"{used:5.1f}% used" if used is not None else "   — used"
            bar_col = RED if (b.disabled or (used is not None and used >= 95.0)) else (GOLD if (used is not None and used >= 85.0) else GREEN)
            bar_s = f"[{_xp_bar((used or 0.0) / 100.0, width=14, color=bar_col)}]" if used is not None else f"[{DIM}{'░' * 14}{RESET}]"
            rst_s = f"  {DIM}resets {b.reset_label}{RESET}" if b.reset_label else ""
            dis_s = f"  {RED}[DISABLED]{RESET}" if b.disabled else ""
            print(f"    {BOLD}{b.label:<16}{RESET} {bar_s} {pct_s}{rst_s}{dis_s}")

    # Aligned Gemini & Antigravity Models Availability Table
    all_rows = list(snap.models or ())
    partner_count = sum(1 for m in all_rows if m.family == "partner")
    shown_rows = all_rows if include_all else [m for m in all_rows if m.family != "partner"]

    print(f"\n  {BOLD}{CYAN}Gemini & Antigravity Models Availability{RESET}")
    if not shown_rows:
        print(f"    {DIM}No models available in snapshot.{RESET}")
    else:
        name_w = max(20, min(32, max(len(m.display_name) for m in shown_rows)))
        fam_w = 10
        meta_strs = [_format_agy_model_meta(m) for m in shown_rows]
        meta_w = max(16, min(34, max(len(s) for s in meta_strs)))
        print(
            f"    {DIM}{'Model':<{name_w}}  {'Family':<{fam_w}}  {'Context / Meta':<{meta_w}}  Availability{RESET}"
        )
        print(f"    {DIM}{'─' * (name_w + fam_w + meta_w + 18)}{RESET}")
        for m, meta_s in zip(shown_rows, meta_strs):
            fam_s = _AGY_FAMILY_LABELS.get(m.family, m.family)
            col, pill = _agy_status_pill(m)
            print(
                f"    {BOLD}{m.display_name:<{name_w}}{RESET}  "
                f"{CYAN if m.family == 'gemini-4' else DIM}{fam_s:<{fam_w}}{RESET}  "
                f"{DIM}{meta_s:<{meta_w}}{RESET}  "
                f"{col}{pill}{RESET}"
            )
        if not include_all and partner_count > 0:
            print(
                f"\n  {DIM}Showing {len(shown_rows)} Gemini model(s). "
                f"Pass `--all` to include {partner_count} Partner model(s).{RESET}"
            )

    if snap.probe_mode == "local_catalog":
        print(
            f"\n  {GOLD}💡 Setup tip:{RESET} Run {ORANGE}bswap agy key set{RESET} (or export {BOLD}GEMINI_API_KEY{RESET}) "
            f"for live Gemini API probes, or {ORANGE}bswap agy hook{RESET} for Antigravity CLI quota buckets."
        )
    elif snap.notes:
        for note in snap.notes:
            if "catalog mode" not in note.lower():
                print(f"\n  {DIM}Note: {note}{RESET}")
    print()
    return 0


def _format_status_codex_lines(codex_rows: list[AccountRow], *, now_ts: float) -> list[str]:
    """Build compact Codex Fleet table lines for ``bswap status`` (zero raw emails/secrets)."""
    if not codex_rows:
        return []
    lines = [f"  {BOLD}{CYAN}◈ Codex Fleet ({len(codex_rows)}):{RESET}"]
    for r in codex_rows:
        alias = _sanitize_alias(r.alias, vendor=VENDOR_CODEX, slot=r.slot)
        mark = f"{GREEN}●{RESET}" if r.is_active else " "
        note = _scrub_emails(str(getattr(r, "attention_note", "") or ""))
        note_l = note.lower()
        needs_relogin = (
            getattr(r, "attention_kind", "") == "warn"
            or "relogin" in note_l
            or "401" in note_l
            or "unreadable" in note_l
        )
        parts: list[str] = []
        if r.seven_day_pct is not None:
            sd_col = RED if r.seven_day_pct >= 95.0 else (GOLD if r.seven_day_pct >= 85.0 else GREEN)
            parts.append(f"{sd_col}7d {r.seven_day_pct:.0f}%{RESET}")
        elif r.five_hour_pct is not None:
            parts.append(f"5h {r.five_hour_pct:.0f}%")
        else:
            parts.append(f"{DIM}7d —{RESET}")
        if r.seven_day_resets_at:
            parts.append(f"{DIM}resets {_format_reset_countdown(r.seven_day_resets_at, now=now_ts)}{RESET}")
        elif r.five_hour_resets_at:
            parts.append(f"{DIM}resets {_format_reset_countdown(r.five_hour_resets_at, now=now_ts)}{RESET}")
        avail = getattr(r, "reset_credits_available", None)
        usable = getattr(r, "reset_credits_usable", None)
        if isinstance(avail, int) and avail > 0:
            if isinstance(usable, int) and usable > 0 and not needs_relogin:
                parts.append(f"{GREEN}↺ {avail}× credit ({usable}× usable){RESET}")
            else:
                parts.append(f"{GOLD}↺ {avail}× credit{RESET}")
        if needs_relogin:
            parts.append(f"{RED}⚠ {note or 'relogin'} → `bswap codex login {alias}`{RESET}")
        elif note:
            parts.append(f"{DIM}{note}{RESET}")
        lines.append(f"    {mark} {BOLD}{alias:<18}{RESET} {' · '.join(parts)}")
    return lines


def _format_status_panel_footer(rt: Mapping[str, Any], policy: Mapping[str, Any]) -> str:
    """Build concise Panel & Policy footer line for ``bswap status``."""
    st = str(rt.get("status") or "stopped")
    pid = rt.get("pid")
    st_col = GREEN if rt.get("running") else DIM
    pid_s = f" (PID {pid})" if pid else ""
    fg = bool(rt.get("fable_guard", True))
    fg_s = f"{GREEN}Fable Guard ON{RESET}" if fg else f"{RED}Fable Guard OFF{RESET}"
    strat = str(policy.get("strategy") or "best")
    thresh = _safe_float(policy.get("threshold"))
    thresh_s = f"{thresh:.0f}%" if thresh is not None else "90%"
    upd_s = ""
    if rt.get("update_available") and rt.get("latest_version"):
        upd_s = f" {DIM}·{RESET} {GREEN}⬆ v{rt['latest_version']} ready{RESET}"
    return (
        f"  {BOLD}{ORANGE}⚡ Panel:{RESET} {st_col}{st}{pid_s}{RESET} "
        f"{DIM}·{RESET} v{rt.get('version', WIDGET_VERSION)} "
        f"{DIM}·{RESET} {fg_s} "
        f"{DIM}·{RESET} {CYAN}{strat} @ {thresh_s}{RESET}{upd_s}"
    )


def _codex_rows_to_json(codex_rows: list[AccountRow]) -> dict[str, Any]:
    """Serialize Codex rows into clean, privacy-safe JSON for ``bswap status --json``."""
    active_alias: str | None = None
    items: list[dict[str, Any]] = []
    for r in codex_rows:
        alias = _sanitize_alias(r.alias, vendor=VENDOR_CODEX, slot=r.slot)
        if r.is_active and active_alias is None:
            active_alias = alias
        note = _scrub_emails(str(getattr(r, "attention_note", "") or ""))
        note_l = note.lower()
        needs_relogin = (
            getattr(r, "attention_kind", "") == "warn"
            or "relogin" in note_l
            or "401" in note_l
            or "unreadable" in note_l
        )
        items.append(
            {
                "slot": int(r.slot),
                "alias": alias,
                "is_active": bool(r.is_active),
                "plan_type": _scrub_emails(str(r.plan_type or "")) or None,
                "five_hour_pct": r.five_hour_pct,
                "seven_day_pct": r.seven_day_pct,
                "five_hour_resets_at": r.five_hour_resets_at,
                "seven_day_resets_at": r.seven_day_resets_at,
                "reset_credits_available": getattr(r, "reset_credits_available", None),
                "reset_credits_usable": getattr(r, "reset_credits_usable", None),
                "needs_relogin": bool(needs_relogin),
                "relogin_hint": f"bswap codex login {alias}" if needs_relogin else None,
                "attention_note": note or None,
            }
        )
    return {
        "active_account": active_alias,
        "total": len(items),
        "accounts": items,
    }


# ---------------------------------------------------------------------------
# Capacity (SPEC-CAPACITY.md, phase 0): `bswap capacity`, the doctor's
# "Machine" section and the Mission Control "Capacity" submenu.
#
# The CLI samples in its OWN process with ``capacity.collect_once``: there is no
# cache file and no call to the running panel, so a CLI run works whether the
# panel is up or not and leaves nothing behind. Everything printed here is a
# label (``node vitest``), a place (a folder's own name) or a number: no argv,
# no working directory and no environment value reaches a line, a JSON key or
# an issue string (SPEC trap 2.9). A pass that could not read says so in a
# note and prints no figure (``ok=False`` draws no zeros, SPEC 3.3).
# ---------------------------------------------------------------------------

_CAPACITY_CPU_WINDOW_S: float = 0.5
"""Seconds between ``collect_once``'s two passes, so CPU shares are measured
rather than empty. A test seam: tests set it to ``0`` to stay fast."""

_CAPACITY_RUNAWAY_NOTE = (
    "runaway growth is not measured by a single sample (it needs minutes of history); "
    "the running panel watches for it and notifies"
)

_PROBE_LOCK: Any = object()
"""Default for a ``panel_pid`` argument: "find the panel yourself" (``None`` already means
"no panel is running")."""

_CAPACITY_TEST_ENV = "BELKINS_TEST_CAPACITY"
"""Under ``CC_USAGE_WIDGET_NO_REVEAL=1`` (every test) Capacity reads no live
process unless this is ``1``: the existing doctor tests would otherwise sample
the developer's Mac, and a critical state or a runaway there would flip their
``ok``. The same headless gate ``_detect_rival_actors`` and
``_check_launchagent_status`` use."""

_CAPACITY_SUBCOMMANDS: tuple[str, ...] = ("sessions", "tools", "why")
"""The views of ``bswap capacity`` that print a part of one sample."""

_CAPACITY_ACTION_SUBCOMMANDS: tuple[str, ...] = (
    "orphans", "leftovers", "stop", "end", "mcp", "tuning", "containers",
)
"""The subcommands with their own arguments (SPEC-CAPACITY 12.6): ``orphans`` (alias
``leftovers``) lists every leftover with its token, ``stop`` stops one by its token, and
``end`` ends one idle session by its exact name (15.6). Wave 7 (19.7) adds ``mcp`` (what each
session's MCP servers hold), ``tuning`` (which habit fills this Mac, from the panel's own
counters) and ``containers`` (one read of the containers inside the VM)."""

_CAPACITY_SELF_BUDGET_MB = 150
"""The default of ``capacity_self_budget_mb`` (SPEC-CAPACITY 19.5): what the panel's own
footprint should stay under. Far below the self check's cap (1,024 MB), which restarts it."""

_TUNING_MIN_DAYS = 3
"""SPEC-CAPACITY 19.2: a finding needs counters of three days. The words that say how many days
are still missing read ``tuning.MIN_DAYS``; this is only their fallback. The findings and the
verdicts themselves are the module's (``tuning.report``, ``tuning.compare``), never redone here."""

_TUNING_KEYS: tuple[str, ...] = ("forked_workers", "repeated_typechecks", "queue_bypass")
"""The three habits the tuning counters measure, in the order they are printed."""

_TUNING_COMPARE_MAX_DAYS = 35
"""``bswap capacity tuning --compare`` takes 1 to 35 days (Z13 of the wave 7 fix round): the
counters keep 35 days (``tuning.KEEP_DAYS``), and a larger span once ran past the calendar's
last date."""

_CAPACITY_CAN_END_MARK = "· can end"
"""What `bswap capacity sessions` prints after a row that `bswap capacity end` would take."""

_CAPACITY_JSON_KEYS: tuple[str, ...] = (
    "ok",
    "stale",
    "sampled_at",
    "token",
    "machine",
    "headroom",
    "headroom_now",
    "per_session_bytes",
    "state",
    "states",
    "reason",
    "sessions",
    "tools",
    "other_apps",
    "top_cpu",
    "runaways",
    "leftovers",
    "self_footprint_bytes",
    "arithmetic",
    "notes",
    "control",
    "needs",
    "vendors",
    "mcp",
    "system_big",
)
"""The stable top-level keys of ``bswap capacity --json``, in order (documented in its help).
``control`` (SPEC-CAPACITY 13.7) is the control room's ``bswap.control/1`` document: the
start-another answer and the joined session rows. ``system_big`` (15.7) lists root's and
other users' processes holding 1 GB or more: name, footprint and compressed part only.
``mcp`` (19.1, 19.7) is ``mcp.to_json`` of this pass's MCP servers, ``null`` when not built."""

_CAPACITY_LEFTOVER_KEYS: tuple[str, ...] = (
    "token",
    "pid",
    "start_us",
    "label",
    "class",
    "evidence",
    "footprint_bytes",
    "procs",
    "age_seconds",
    "session",
    "stop_state",
)
"""The keys of one leftover in ``bswap capacity --json`` and ``bswap capacity orphans --json``."""

_CAPACITY_ORPHANS_JSON_KEYS: tuple[str, ...] = ("ok", "sampled_at", "leftovers", "notes")
"""The top-level keys of ``bswap capacity orphans --json``, in order."""

_CAPACITY_SINGLE_READING_NOTE = (
    "a single reading cannot know that a leftover came from a session that has ended "
    "(the running panel can), so nothing here is called proven"
)
"""Said once wherever the CLI lists leftovers (SPEC-CAPACITY 12.6): the *proven* class needs
the pass before a session's root disappeared, which only the running panel has."""


class _HostRecorder:
    """Remembers the last host sample a ``ProcTable`` handed out, while it is in place.

    ``CapacitySnapshot.machine`` carries ``available`` already added up, but
    ``bswap capacity why`` must show its parts (free, purgeable, file-backed) so
    a person can check the sum. Reading ``host()`` a second time would show
    parts from a later moment that need not add up to the figure printed above
    them; recording the very sample the engine used keeps the arithmetic exact.

    It sits ON the table (that one instance's ``host`` shadowed), never around it: the engine
    reads the kinds of core only from the live table itself (``reads_live_processes``), so a
    wrapper made ``bswap capacity`` print no kinds on a Mac that has them (C3 of the wave 7
    join). :meth:`close` takes the recorder off again, so a table reused by a caller is left as
    it was. A table whose ``host`` cannot be shadowed is left alone, and nothing is recorded.
    """

    def __init__(self, table: Any) -> None:
        self.last_host: Any = None
        self._table = table
        self._placed = False
        try:
            self._had_own = "host" in vars(table)
            self._own = vars(table).get("host")
            read = table.host

            def host() -> Any:
                sample = read()
                self.last_host = sample
                return sample

            table.host = host
            self._placed = True
        except (TypeError, AttributeError):
            self._placed = False

    def close(self) -> None:
        if not self._placed:
            return
        self._placed = False
        try:
            if self._had_own:
                self._table.host = self._own
            else:
                del self._table.host
        except AttributeError:
            pass


def _capacity_settings() -> dict[str, Any]:
    """The stored settings (normalised, defaults filled in), read without seeding the file."""
    try:
        from .state import SettingsStore

        return dict(SettingsStore(path=_data_home() / "settings.json").load(seed_missing=False))
    except Exception:
        from .contracts import SETTINGS_DEFAULTS

        return dict(SETTINGS_DEFAULTS)


def _capacity_live_reads_allowed() -> bool:
    return (
        os.environ.get("CC_USAGE_WIDGET_NO_REVEAL") != "1"
        or os.environ.get(_CAPACITY_TEST_ENV) == "1"
    )


def _capacity_accounts() -> tuple[int | None, dict[int, str]]:
    """``(active slot, {slot: alias})`` from two files, read-only: claude-swap's
    ``sequence.json`` and the live login in the Claude config (``oauthAccount``).

    The active slot is the slot whose (email, organisation) is the live login's, the way
    claude-swap itself finds it (``current_account_number``): never the recorded
    ``activeAccountNumber``, which an unmanaged login would make a guess. No account
    source, no keychain, no network, no claude-swap switcher: the CLI names the account a
    default-login session is on, as the panel does, without the accounts refresh. Anything
    unreadable is ``None`` (the row keeps its dash). An alias goes through
    :func:`_sanitize_alias`, so no email reaches a row or the JSON. Under the test switch
    rule of :func:`_capacity_live_reads_allowed` nothing is read."""
    if not _capacity_live_reads_allowed():
        return None, {}
    try:
        bdir = _backup_dir()
        seq = _read_sequence_json(bdir) if bdir is not None else {}
        raw_accounts = seq.get("accounts")
        records: dict[int, Mapping[str, Any]] = {}
        if isinstance(raw_accounts, Mapping):
            for key, rec in raw_accounts.items():
                if not isinstance(rec, Mapping):
                    continue
                try:
                    records[int(key)] = rec
                except (TypeError, ValueError):
                    continue
        aliases = {slot: _sanitize_alias(rec.get("alias"), vendor=VENDOR_CLAUDE, slot=slot)
                   for slot, rec in records.items()}
    except Exception:
        return None, {}
    active: int | None = None
    try:
        config = json.loads(_claude_config_path().read_text(encoding="utf-8"))
        oauth = config.get("oauthAccount") if isinstance(config, Mapping) else None
        email = str(oauth.get("emailAddress") or "") if isinstance(oauth, Mapping) else ""
        org = str(oauth.get("organizationUuid") or "") if isinstance(oauth, Mapping) else ""
        if email:
            matches = [slot for slot, rec in records.items()
                       if rec.get("email") == email and str(rec.get("organizationUuid") or "") == org]
            active = matches[0] if len(matches) == 1 else None
    except Exception:
        active = None
    return active, aliases


def _safe_session_rows(rows: Iterable[Any]) -> tuple[Any, ...]:
    """*rows* (``fleet.SessionRow``) with each session's name through :func:`control.safe_name`
    and the session's place (Z6 of the wave 7 fix round): Claude Code's name for a session can
    be anything, a folder path included, and a path may reach no row, sentence or JSON a
    command prints. The panel applies the same rule where it keeps the fleet rows
    (``app._safe_fleet_names``); each command applies it here, where it gets its rows, so
    everything it prints or matches by name sees the safe name. An empty name stays empty, and
    any other name is kept as it is."""
    from . import control
    from .capacity import place_for

    kept: list[Any] = []
    for row in rows:
        name = str(getattr(row, "name", "") or "")
        safe = control.safe_name(name, place_for(str(getattr(row, "cwd", "") or "") or None)) if name else ""
        if safe != name:
            if is_dataclass(row) and not isinstance(row, type):
                row = replace(row, name=safe)
            else:
                row = SimpleNamespace(**{**vars(row), "name": safe})
        kept.append(row)
    return tuple(kept)


def _safe_fleet(snap: Any) -> Any:
    """*snap* (a ``fleet.FleetSnapshot``) with its sessions through :func:`_safe_session_rows`."""
    rows = tuple(getattr(snap, "sessions", ()) or ())
    safe = _safe_session_rows(rows)
    if all(a is b for a, b in zip(rows, safe)):
        return snap
    return replace(snap, sessions=safe)


def _capacity_fleet_rows() -> tuple[Any, ...]:
    """The fleet's live session rows, guarded the way ``bswap doctor`` guards them, each
    session's name through :func:`_safe_session_rows`.

    A default-login session is on whatever account the default login points at, so the
    fleet is given the active slot read by :func:`_capacity_accounts` (two files, no
    accounts refresh and no keychain): without it every such row had no account, where
    the panel names one for the same session. Not known, ``None``: the row keeps its dash.
    """
    from . import fleet

    try:
        active_slot, _aliases = _capacity_accounts()
        return _safe_session_rows(fleet.collect(backup_dir=_backup_dir(), active_slot=active_slot).sessions)
    except Exception:
        return ()


def _capacity_sample(
    sessions: Iterable[Any] | None = None,
    settings: Mapping[str, Any] | None = None,
    *,
    quick: bool = False,
    panel_pid: Any = _PROBE_LOCK,
) -> tuple[Any, Any]:
    """One ``collect_once`` pass in this process -> ``(snapshot, host sample it used)``.

    The host sample is ``None`` when the pass failed or was not taken. Never raises:
    a failure is an ``ok=False`` snapshot whose note names the exception type only
    (an exception's message could carry a path).

    The engine is told which process is the panel: the pid in a ``widget.lock`` that a
    live process holds, or 0 when none does. Without that it would take THIS process for
    the panel: pull ``bswap`` out of the session it was started from and report its own
    size as the panel's. ``quick`` is one pass with no half-second wait, for a view that
    prints no CPU share (the doctor, and the TUI's issue count on every keypress).
    A caller that also reports on the panel passes the ``panel_pid`` it found, so the
    figure and the pid it is printed beside come from one look at the lock.
    """
    from . import capacity

    cfg = dict(settings) if settings is not None else _capacity_settings()
    if not _capacity_live_reads_allowed():
        return (
            capacity.CapacitySnapshot(
                sampled_at=time.time(),
                ok=False,
                notes=("process readings are not taken under CC_USAGE_WIDGET_NO_REVEAL",),
            ),
            None,
        )
    rows = _capacity_fleet_rows() if sessions is None else tuple(sessions)
    recorder: _HostRecorder | None = None
    if panel_pid is _PROBE_LOCK:
        try:
            panel_pid, _stale = _probe_lock_pid()
        except Exception:
            panel_pid = None
    try:
        inner = capacity.default_table()
        recorder = _HostRecorder(inner) if inner is not None else None
        snap = capacity.collect_once(
            sessions=rows,
            settings=cfg,
            table=inner,
            cpu_window=_CAPACITY_CPU_WINDOW_S,
            self_pid=int(panel_pid) if panel_pid else 0,
            passes=1 if quick else 2,
            # Other users' heavy processes are read with ps only beside the real process
            # table: a reading over a fixture table must never reach the machine.
            foreign_runner=capacity.run_ps if capacity.reads_live_processes(inner) else None,
            # One ``top`` call for root's and other users' largest processes (SPEC-CAPACITY
            # 15.7), by the same rule, and not for the quick form (the doctor, the TUI).
            system_big_runner=capacity.run_ps if (not quick and capacity.reads_live_processes(inner)) else None,
            # launchd's own list of its jobs (SPEC-CAPACITY 17.5), by the same rule. A row this
            # list calls stoppable is then judged the way `bswap capacity stop` judges it.
            launchd_jobs=capacity.launchd_job_pids if capacity.reads_live_processes(inner) else None,
        )
    except Exception as exc:
        return (
            capacity.CapacitySnapshot(
                sampled_at=time.time(),
                ok=False,
                notes=(f"the sample failed ({type(exc).__name__})",),
            ),
            None,
        )
    finally:
        if recorder is not None:
            recorder.close()
    host = recorder.last_host if (recorder is not None and getattr(snap, "ok", False)) else None
    return snap, host


def _capacity_panel_reading(snap: Any = None, pid: Any = _PROBE_LOCK) -> dict[str, Any]:
    """The running panel's own footprint: ``{"running", "pid", "footprint"}``.

    The panel is found the way the wake protocol finds it: the pid in a
    ``widget.lock`` that a live process provably holds (``_probe_lock_pid``).
    Its footprint is the snapshot's ``self_footprint``: :func:`_capacity_sample`
    named that pid to the engine, so this is the same figure, read the same way,
    as the one the panel's own self check compares with ``capacity_self_cap_mb``.
    ``running`` is ``None`` when nothing was read (test mode), ``False`` when no
    panel holds the lock, and ``footprint`` is ``None`` when it was not read.
    """
    if not _capacity_live_reads_allowed():
        return {"running": None, "pid": None, "footprint": None}
    if pid is _PROBE_LOCK:
        pid, _stale = _probe_lock_pid()
    if pid is None:
        return {"running": False, "pid": None, "footprint": None}
    # *pid* is the one :func:`_capacity_sample` named to the engine, so the figure is that
    # process's. Two looks at the lock could straddle a self-restart and print the old
    # process's size beside the new pid.
    own = int(getattr(snap, "self_footprint", 0) or 0) if getattr(snap, "ok", False) else 0
    return {"running": True, "pid": int(pid), "footprint": own if own > 0 else None}


def _capacity_self_cap_mb(settings: Mapping[str, Any]) -> int:
    try:
        return int(settings.get("capacity_self_cap_mb", 1024))
    except (TypeError, ValueError):
        return 1024


def _capacity_self_budget_mb(settings: Mapping[str, Any]) -> int:
    """``capacity_self_budget_mb`` as the panel reads it (SPEC-CAPACITY 19.5): through
    ``contracts.normalize_settings``, so 150 when it is missing or not a number and a value out
    of its bounds (32 to 8192) clamped as the panel clamps it. The doctor judges the footprint
    against the panel's own figure, never one of its own making."""
    from .contracts import normalize_settings

    raw = settings.get("capacity_self_budget_mb", _CAPACITY_SELF_BUDGET_MB)
    try:
        return int(normalize_settings({"capacity_self_budget_mb": raw})["capacity_self_budget_mb"])
    except Exception:
        return _CAPACITY_SELF_BUDGET_MB


def _capacity_issues(snap: Any, settings: Mapping[str, Any], panel_footprint: int | None) -> list[str]:
    """The doctor's Machine issues. Shared by ``bswap doctor`` and the TUI's counter.

    Five kinds, on purpose: the critical state, a runaway, a panel above its
    ``capacity_self_cap_mb`` or (below that) above its ``capacity_self_budget_mb``
    (SPEC-CAPACITY 19.5), and a leftover whose tree holds 1 GB or more (a
    smaller one is a line in the section, not a finding: SPEC-CAPACITY 12.2 has
    small detached processes on a normal Mac). The soft states (few left,
    swapping, heat, cpu) are a Mac's normal weather (SPEC trap 2.10): an issue
    for each would keep ``bswap doctor --strict`` red all day on a busy machine.
    A pass that could not read raises nothing: an unread figure is not a finding.

    A runaway is in a snapshot only when its engine has minutes of history. A
    single sample (what this process takes) never carries one, so today that
    branch speaks only for a snapshot that came from somewhere with history;
    the running panel is what watches for runaways and notifies.
    """
    from . import capacity

    issues: list[str] = []
    if snap is not None and getattr(snap, "ok", False):
        states = tuple(getattr(snap, "states", ()) or ())
        if snap.state == capacity.STATE_CRITICAL or capacity.STATE_CRITICAL in states:
            machine = getattr(snap, "machine", None)
            pressure_critical = "critical" in (
                str(getattr(machine, "pressure", "") or ""),
                str(getattr(snap, "pressure_recent", "") or ""),
            )
            share = capacity.wall_share(machine)
            if pressure_critical or share is None:
                issues.append("Machine: memory pressure is critical (see `bswap capacity` for who holds it)")
            else:
                # Critical by the wall (SPEC-CAPACITY 15.7): the pressure words would be untrue.
                issues.append(
                    f"Machine: compressed memory is at {capacity.wall_pct(share)}% of what macOS allows, "
                    f"which ends processes at the limit (see `bswap capacity` for who holds it)"
                )
        for run in getattr(snap, "runaways", ()) or ():
            issues.append(
                f"Machine: runaway {run.label} ({run.owner or 'detached'}) at "
                f"{capacity.fmt_size(run.footprint)}, rule {run.rule}"
            )
    for left in _cap_leftovers(snap):
        if int(left.footprint) >= capacity.BIG_LEFTOVER_FLOOR:
            issues.append(
                f"Machine: leftover {left.label} ({_cap_leftover_word(left)}) holds "
                f"{capacity.fmt_size(left.footprint)}; see `bswap capacity orphans`"
            )
    cap_mb = _capacity_self_cap_mb(settings)
    budget_mb = _capacity_self_budget_mb(settings)
    if panel_footprint is not None and int(panel_footprint) > cap_mb * capacity.MIB:
        issues.append(
            f"Machine: the panel's own footprint is {capacity.fmt_size(panel_footprint)}, "
            f"above capacity_self_cap_mb ({cap_mb} MB)"
        )
    elif panel_footprint is not None and int(panel_footprint) > budget_mb * capacity.MIB:
        # SPEC-CAPACITY 19.5: over the budget is an issue, as over the cap is. One footprint is
        # one issue: above the cap, the cap's line already says more than the budget's would.
        issues.append(
            f"Machine: the panel's own footprint is {capacity.fmt_size(panel_footprint)}, "
            f"above capacity_self_budget_mb ({budget_mb} MB)"
        )
    return issues


def _capacity_machine_view(
    settings: Mapping[str, Any] | None = None,
    sessions: Iterable[Any] | None = None,
    *,
    quick: bool = False,
    with_room: bool = False,
) -> dict[str, Any]:
    """One pass for the doctor and the TUI: the snapshot, the panel reading and the issues.

    ``capacity_enabled: false`` switches the section off: no sample, no issue.
    ``quick`` skips the half-second CPU window (see :func:`_capacity_sample`).
    ``with_room`` (the TUI) adds ``room``: the control room built from this same pass
    and the same fleet rows (:func:`_capacity_control_room`).
    """
    cfg = dict(settings) if settings is not None else _capacity_settings()
    if with_room:
        rows = tuple(sessions) if sessions is not None else _capacity_live_fleet_rows()
        view = _capacity_machine_view(cfg, rows, quick=quick)
        view["room"] = _capacity_control_room(view["snap"], rows, cfg)
        return view
    if not bool(cfg.get("capacity_enabled", True)):
        return {
            "enabled": False,
            "snap": None,
            "host": None,
            "panel": {"running": None, "pid": None, "footprint": None},
            "issues": [],
            "settings": cfg,
        }
    pid: Any = None
    if _capacity_live_reads_allowed():
        try:
            pid, _stale = _probe_lock_pid()
        except Exception:
            pid = None
    snap, host = _capacity_sample(sessions, cfg, quick=quick, panel_pid=pid)
    panel = _capacity_panel_reading(snap, pid)
    return {
        "enabled": True,
        "snap": snap,
        "host": host,
        "panel": panel,
        "issues": _capacity_issues(snap, cfg, panel["footprint"]),
        "settings": cfg,
    }


def _capacity_live_fleet_rows() -> tuple[Any, ...]:
    """The fleet rows when live reads are allowed, else none (the test flag rule of
    :func:`_capacity_sample`: under ``CC_USAGE_WIDGET_NO_REVEAL`` nothing live is read)."""
    return _capacity_fleet_rows() if _capacity_live_reads_allowed() else ()


def _capacity_spend_index(settings: Mapping[str, Any], now: float) -> Any:
    """Today's spend for every session, as the worker has it (``session_index``), read
    once from the panel's own ``attribution.json``; ``None`` (drawn as spend off, never
    ``$0``) when the per-project store is switched off, under the test flag, when the file
    is missing or could not be parsed, or on any failure. Only reads: the file is never
    written here. A file that was not read is not an empty day: the store would start empty
    and every row would say no spend was recorded today, which nobody measured."""
    if not bool(settings.get("cost_by_project_enabled", True)) or not _capacity_live_reads_allowed():
        return None
    try:
        from .attribution import AttributionStore
        from .contracts import local_day_key

        store = AttributionStore(path=_data_home() / "attribution.json", projects_dir=None)
        store.load()
        if not store.file_read:
            return None
        return store.session_index(local_day_key(now), DEFAULT_PRICING)
    except Exception:
        return None


_CAPACITY_SPEND_UNREAD: Any = object()


def _capacity_control_room(
    snap: Any,
    rows: Iterable[Any],
    settings: Mapping[str, Any],
    *,
    now: float | None = None,
    spend: Any = _CAPACITY_SPEND_UNREAD,
    quota: Any = None,
) -> Any:
    """The control room from one reading, the way the worker builds it (SPEC-CAPACITY 13.7).

    The same :func:`control.build` over the fleet rows, the Capacity snapshot of this
    pass (none while ``capacity_enabled`` is false, as in the panel) and the day's spend
    index. The quota gate, which this process does not read, is unknown, never yes
    (counting rooms needs the accounts' usage, which only the panel keeps current): an
    empty :class:`control.QuotaGate` unless one is given. A row's account is its slot's
    alias, read by :func:`_capacity_accounts` as the panel's ``account_of`` maps it; a slot
    with no alias known draws none. The reading is this pass's own, so it is current by
    construction."""
    from . import control

    _active, aliases = _capacity_accounts()
    at = float(_now_ts() if now is None else now)
    cfg = dict(settings)
    capacity_on = bool(cfg.get("capacity_enabled", True))
    reading = snap if capacity_on and snap is not None else None
    if spend is _CAPACITY_SPEND_UNREAD:
        spend = _capacity_spend_index(cfg, at)
    read_at = at if reading is not None and getattr(reading, "ok", False) else None
    built = control.build(
        tuple(rows),
        reading,
        spend,
        quota if quota is not None else control.QuotaGate(),
        account_of=lambda slot: aliases.get(slot, "") if slot is not None else "",
        now=at,
        settings=cfg,
        capacity_read_at=read_at,
    )
    if quota is not None and quota is _room_quota_tight_gate():
        built = _without_room_counts(built)
    return built


_ROOM_QUOTA_TIGHT_ROOMS = (1, 1)
"""A stand-in count, never printed: ``room.json`` says the accounts' half is ``tight`` (the
default login is full, another account has room, automatic switching is off) and holds no
counts. ``control``'s quota half reads ``tight`` only from a gate with rooms, so the gate below
carries this pair, and :func:`_without_room_counts` takes its words back out of the sentence."""


_ROOM_QUOTA_TIGHT_GATE: list[Any] = []


def _room_quota_tight_gate() -> Any:
    """The one gate that stands for ``room.json``'s ``tight``, made once (``control`` is
    imported lazily here, as everywhere in this module) and told apart by identity."""
    if not _ROOM_QUOTA_TIGHT_GATE:
        from . import control

        _ROOM_QUOTA_TIGHT_GATE.append(control.QuotaGate(default_has_room=False, rooms=_ROOM_QUOTA_TIGHT_ROOMS))
    return _ROOM_QUOTA_TIGHT_GATE[0]


def _without_room_counts(built: Any) -> Any:
    """*built* with the stand-in count of :data:`_ROOM_QUOTA_TIGHT_ROOMS` worded without a
    number: ``switch first (another account has room)``, and where the machine was not read,
    ``the default login is full, another account has room``. Only the sentence changes; the
    verdict, halves and reasons are control's own (SPEC 13.4's join)."""
    from . import control

    gate = _room_quota_tight_gate()
    sentence = str(built.start.sentence)
    sentence = sentence.replace(f"({control._rooms_text(gate)})", "(another account has room)")
    sentence = sentence.replace(
        control._rooms_text(gate, "accounts"), "the default login is full, another account has room"
    )
    return replace(built, start=replace(built.start, sentence=sentence))


def _capacity_room_lines(room: Any) -> list[str]:
    """The joined rows in columns, from :func:`control.row_cells` alone (no figure is
    formatted here): name, account, spend today, memory, state. Then the helpers line and
    the room's notes. Plain text, so the TUI and the human output share it."""
    from . import control

    if room is None:
        return ["Sessions could not be read."]
    cells = [control.row_cells(line, at=room.built_at) for line in room.sessions]
    out: list[str] = []
    if not cells:
        out.append("No live Claude Code session.")
    else:
        heads = ("session", "account", "today", "memory", "state")
        widths = [min(28, max(len(heads[i]), *(len(c[i]) for c in cells))) for i in range(4)]

        def row(c: tuple[str, ...]) -> str:
            name = c[0] if len(c[0]) <= widths[0] else c[0][: widths[0] - 1] + "…"
            return (f"{name:<{widths[0]}}  {c[1]:<{widths[1]}}  {c[2]:>{widths[2]}}  "
                    f"{c[3]:>{widths[3]}}  {c[4]}").rstrip()

        out.append(row(heads))
        for line, c in zip(room.sessions, cells):
            out.append(row(c) + (f"  {_CAPACITY_CAN_END_MARK}" if line.can_end else ""))
        if any(line.can_end for line in room.sessions):
            out.append(f"{_CAPACITY_CAN_END_MARK}: idle 15 minutes or more; `bswap capacity end <name>` ends it, "
                       "and its conversation is saved")
    helpers = control.helpers_line(room)
    if helpers:
        out.append(helpers)
    out.extend(f"ℹ {note}" for note in room.notes)
    return out


def _print_capacity_room(room: Any) -> None:
    """``Sessions · N`` and the joined rows (SPEC-CAPACITY 13.7)."""
    from . import control

    print(f"  {BOLD}{CYAN}{control.sessions_heading(room)}{RESET}")
    for index, line in enumerate(_capacity_room_lines(room)):
        dim = index == 0 and room is not None and room.sessions
        print(f"    {DIM if dim or line.startswith('ℹ') else ''}{line}{RESET}")
    print()


def _capacity_sentence_colour(room: Any) -> str:
    """The sentence's colour from the model's own tone (``control.sentence_tone``), so the
    CLI, the menus and the Mac tab colour the same words the same way. No tone is the
    terminal's own text colour: an empty string, and the line keeps its weight."""
    from . import control

    tone = control.sentence_tone(None if room is None else room.start)
    return {"good": GREEN, "warn": GOLD, "crit": RED}.get(tone, "")


def _capacity_headline(snap: Any) -> str:
    """``+4 · swapping · 18.3 GB already in swap``: the shared view's headline
    (``themes.capacity_view``), the one text every layout of the panel draws, so the command
    line cannot word the same reading another way (SPEC 18.4). ``not measured`` when there
    is no reading or the pass failed."""
    from . import themes

    if snap is None or not getattr(snap, "ok", False):
        return "not measured"
    view = themes.capacity_view(snap)
    headline = str(getattr(view, "headline", "") or "") if view is not None else ""
    return headline or "not measured"


def _capacity_room_quota(*, path: str | None = None, now: float | None = None) -> Any:
    """The accounts' half as the running panel last answered it in ``room.json``, as a
    :class:`control.QuotaGate`, or ``None`` when that answer is not fresh (``room.read_room``'s
    own freshness: missing, broken or older than its 60 s is unknown, never yes).

    ``yes``, ``tight`` and ``no`` are carried over alike (review R2: a fresh ``tight`` was
    dropped and the accounts called unread). The file holds the half's word and no counts, so
    ``tight`` comes back as :func:`_room_quota_tight_gate`'s gate, whose sentence claims no count; the
    verdict is then control's own join of the two halves."""
    from . import control, room as room_mod

    try:
        doc = room_mod.read_room(path or str(_data_home() / room_mod.ROOM_FILE), now=now)
    except Exception:
        return None
    word = str((doc or {}).get("quota") or "")
    if word == "yes":
        return control.QuotaGate(default_has_room=True)
    if word == "tight":
        return _room_quota_tight_gate()
    if word == "no":
        return control.QuotaGate(default_has_room=False)
    return None


def _capacity_largest(snap: Any) -> tuple[str, str, int] | None:
    """``(label, kind, footprint)`` of the largest holder among sessions, tools and other apps."""
    from . import capacity

    if snap is None or not getattr(snap, "ok", False):
        return None
    candidates: list[tuple[int, str, str]] = [(int(s.footprint), str(s.name), "session") for s in snap.sessions]
    candidates += [
        (int(t.footprint), str(t.label), "container VM" if t.kind == capacity.KIND_VM else "AI tool")
        for t in snap.tools
    ]
    candidates += [(int(t.footprint), str(t.label), "app") for t in snap.other_apps]
    if not candidates:
        return None
    footprint, label, kind = max(candidates, key=lambda c: c[0])
    return label, kind, footprint


def _cap_proc_json(line: Any) -> dict[str, Any] | None:
    if line is None:
        return None
    return {
        "pid": int(line.pid),
        "start_us": int(line.start_us),
        "label": str(line.label),
        "footprint_bytes": int(line.footprint),
        "cpu_pct": float(line.cpu_pct),
        "owner": str(line.owner),
    }


def _cap_session_json(load: Any) -> dict[str, Any]:
    return {
        "pid": int(load.pid),
        "start_us": int(load.start_us),
        "name": str(load.name),
        "status": str(load.status),
        "headless": bool(load.headless),
        "footprint_bytes": int(load.footprint),
        "resident_bytes": int(load.resident),
        "cpu_pct": float(load.cpu_pct),
        "procs": int(load.procs),
        "children": [_cap_proc_json(child) for child in load.children],
        "growth_mb_min": load.growth_mb_min,
    }


def _cap_tool_json(group: Any) -> dict[str, Any]:
    return {
        "key": str(group.key),
        "label": str(group.label),
        "kind": str(group.kind),
        "procs": int(group.procs),
        "footprint_bytes": int(group.footprint),
        "resident_bytes": int(group.resident),
        "cpu_pct": float(group.cpu_pct),
        "top": _cap_proc_json(group.top),
    }


def _cap_runaway_json(run: Any) -> dict[str, Any]:
    return {
        "pid": int(run.pid),
        "start_us": int(run.start_us),
        "label": str(run.label),
        "owner": str(run.owner),
        "rule": str(run.rule),
        "footprint_bytes": int(run.footprint),
        "growth_mb_min": float(run.growth_mb_min),
        "cpu_pct": float(run.cpu_pct),
    }


def _cap_leftover_json(left: Any) -> dict[str, Any]:
    """One leftover for JSON: the engine's label and evidence, never an argv or a path."""
    doc = {
        "token": str(left.token),
        "pid": int(left.pid),
        "start_us": int(left.start_us),
        "label": str(left.label),
        "class": str(left.klass),
        "evidence": str(left.evidence),
        "footprint_bytes": int(left.footprint),
        "procs": int(left.procs),
        "age_seconds": round(float(left.age_seconds), 1),
        "session": str(left.session),
        "stop_state": str(left.stop_state),
    }
    return {key: doc[key] for key in _CAPACITY_LEFTOVER_KEYS}


def _cap_leftovers(snap: Any) -> tuple[Any, ...]:
    """The snapshot's leftovers, or none when the pass did not read (an unread pass lists nothing)."""
    if snap is None or not getattr(snap, "ok", False):
        return ()
    return tuple(getattr(snap, "leftovers", ()) or ())


def _cap_leftover_word(left: Any) -> str:
    from . import capacity

    return capacity.LEFTOVER_WORDS.get(str(left.klass), str(left.klass))


def _cap_leftover_why(left: Any) -> str:
    """The class word and the evidence on one line, with the word said once: a listed one's
    evidence already begins with it (``detached, 79 h``, not ``detached · detached, 79 h``)."""
    word, evidence = _cap_leftover_word(left), str(getattr(left, "evidence", "") or "")
    if not evidence:
        return word
    return evidence if evidence.startswith(word) else f"{word} · {evidence}"


def _cap_system_json(proc: Any) -> dict[str, Any]:
    """One row of ``system_big``: the kernel's short name and two sizes, never a command line."""
    return {
        "name": str(proc.name),
        "footprint_bytes": int(proc.footprint),
        "compressed_bytes": int(proc.compressed),
    }


def _cap_machine_json(machine: Any) -> dict[str, Any]:
    from . import capacity

    share = capacity.wall_share(machine)
    return {
        "ram_total_bytes": int(machine.ram_total),
        "wanted_bytes": int(machine.wanted),
        "available_bytes": int(machine.available),
        "swap_used_bytes": int(machine.swap_used),
        "swap_total_bytes": int(machine.swap_total),
        "swap_growth_10min_bytes": int(machine.swap_growth_10min),
        "compressor_occupied_bytes": int(machine.compressor_occupied),
        "compressor_stored_bytes": int(machine.compressor_stored),
        "pressure": str(machine.pressure),
        "cpu_busy_pct": machine.cpu_busy_pct,
        "load1": float(machine.load1),
        "load5": float(machine.load5),
        "ncpu": int(machine.ncpu),
        "thermal": str(machine.thermal),
        "disk_free_bytes": int(machine.disk_free),
        "disk_total_bytes": int(machine.disk_total),
        # The compressor's segments and its limit (SPEC-CAPACITY 15.7); null when unread.
        "wall_used": None if machine.wall_used is None else int(machine.wall_used),
        "wall_limit": None if machine.wall_limit is None else int(machine.wall_limit),
        "wall_share": None if share is None else round(share, 4),
        # SPEC-CAPACITY 19.5: the 15-minute load, null when unread, and the Mac's kinds of core
        # under its own names, fastest first, [] when unread.
        "load15": _optional_float(getattr(machine, "load15", None)),
        "core_kinds": [{"name": name, "cores": cores} for name, cores in _core_kinds(machine)],
    }


def _core_kinds(machine: Any) -> tuple[tuple[str, int], ...]:
    """``Machine.core_kinds`` as ``((name, cores), ...)``, or ``()`` when it was not read or any
    pair is not a name and a positive count: the engine keeps all kinds or none, and so does
    this reader. The names are the Mac's own (the build Mac's are Super and Performance), never
    assumed: a Mac's kinds are not always called performance and efficiency."""
    pairs: list[tuple[str, int]] = []
    try:
        for name, cores in tuple(getattr(machine, "core_kinds", ()) or ()):
            if not isinstance(name, str) or not name or isinstance(cores, bool) or not isinstance(cores, int) or cores <= 0:
                return ()
            pairs.append((name, cores))
    except (TypeError, ValueError):
        return ()
    return tuple(pairs)


def _optional_float(value: Any) -> float | None:
    """A figure that was read, as a float; ``None`` (never 0) when it was not."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _optional_int(value: Any) -> int | None:
    """A count that was read, as an int; ``None`` (never 0) when it was not."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _machine_load_words(machine: Any) -> str:
    """``load 6.0 / 7.0 / 8.0 (1, 5 and 15 min) on 18 cores: 6 Super, 12 Performance``: the load
    averages and the cores, with the 15-minute figure and the kinds of core (as the Mac names
    them, fastest first) only when they were read (SPEC-CAPACITY 19.5). An unread figure is left
    out, never written as zero."""
    load15 = _optional_float(getattr(machine, "load15", None))
    loads = f"{machine.load1:.1f} / {machine.load5:.1f}" + (f" / {load15:.1f}" if load15 is not None else "")
    span = " (1, 5 and 15 min)" if load15 is not None else ""
    kinds = _core_kinds(machine)
    cores = (": " + ", ".join(f"{count} {name}" for name, count in kinds)) if kinds else ""
    return f"load {loads}{span} on {machine.ncpu} cores{cores}"


def _capacity_arithmetic(snap: Any, host: Any, settings: Mapping[str, Any]) -> dict[str, Any] | None:
    """The headroom figure taken apart, for ``bswap capacity why`` (SPEC 3.2).

    ``available = free + purgeable + file-backed``; minus the reserve; divided by
    the median interactive session; rounded down, never below 0. The parts come
    from the host sample the engine itself used (``None`` when it was not
    recorded). ``recomputed_headroom`` is this arithmetic redone here: when it
    differs from the engine's figure for this reading (``headroom_now``, or
    ``headroom`` from an engine that reports no separate reading) the output says
    so instead of hiding it. ``headroom`` is the figure shown, the lowest reading
    of the last ``HEADROOM_WINDOW_SECONDS`` (SPEC-CAPACITY 12.7), which this one
    reading's arithmetic need not reach.
    """
    from . import capacity

    if snap is None or not getattr(snap, "ok", False) or snap.machine is None:
        return None
    try:
        reserve_gb = int(settings.get("capacity_reserve_gb", 4))
    except (TypeError, ValueError):
        reserve_gb = 4
    reserve = reserve_gb * capacity.GIB
    per_session = int(snap.per_session)
    available = int(snap.machine.available)
    room = available - reserve
    measured = sum(1 for s in snap.sessions if not s.headless)
    return {
        "free_bytes": int(host.free) if host is not None else None,
        "purgeable_bytes": int(host.purgeable) if host is not None else None,
        "file_backed_bytes": int(host.file_backed) if host is not None else None,
        "available_bytes": available,
        "reserve_gb": reserve_gb,
        "reserve_bytes": reserve,
        "room_bytes": room,
        "per_session_bytes": per_session,
        "sessions_measured": measured,
        "per_session_is_default": measured == 0,
        "headroom": snap.headroom,
        "headroom_now": getattr(snap, "headroom_now", None),
        "recomputed_headroom": max(0, room // max(per_session, 1)),
    }


def _capacity_payload(
    snap: Any,
    host: Any,
    settings: Mapping[str, Any],
    extra_notes: Iterable[str] = (),
    room: Any = None,
    needs: Any = None,
    vendor_lines: Iterable[Any] = (),
    mcp_cost: Any = None,
) -> dict[str, Any]:
    """``bswap capacity --json``: the keys of :data:`_CAPACITY_JSON_KEYS`, labels and names only.

    With ``ok`` false every figure is ``null`` and every list empty: the default
    per-session size and the ``calm`` state of an empty snapshot are not
    measurements and are not printed as if they were.
    """
    from . import capacity

    ok = bool(getattr(snap, "ok", False))
    payload = {
        "ok": ok,
        "stale": bool(getattr(snap, "stale", False)),
        "sampled_at": float(getattr(snap, "sampled_at", 0.0) or 0.0),
        "token": capacity.headroom_token(snap),
        "machine": _cap_machine_json(snap.machine) if ok and snap.machine is not None else None,
        "headroom": snap.headroom if ok else None,
        # This pass's own reading; "headroom" is the lowest of the last 180 s (SPEC-CAPACITY 12.7).
        "headroom_now": getattr(snap, "headroom_now", None) if ok else None,
        "per_session_bytes": int(snap.per_session) if ok else None,
        "state": str(snap.state) if ok else None,
        "states": [str(s) for s in snap.states] if ok else [],
        "reason": str(snap.reason) if ok else "",
        "sessions": [_cap_session_json(s) for s in snap.sessions] if ok else [],
        "tools": [_cap_tool_json(t) for t in snap.tools] if ok else [],
        "other_apps": [_cap_tool_json(t) for t in snap.other_apps] if ok else [],
        "top_cpu": [_cap_proc_json(p) for p in snap.top_cpu] if ok else [],
        # null, not []: a single sample cannot measure growth, and "none" would be a claim.
        "runaways": [_cap_runaway_json(r) for r in snap.runaways] if ok and snap.runaways else None,
        # null when the pass did not read: an empty list would say "none were found".
        "leftovers": [_cap_leftover_json(left) for left in _cap_leftovers(snap)] if ok else None,
        # The running panel's own footprint (the engine was told its pid); null when none runs.
        "self_footprint_bytes": int(snap.self_footprint) if ok and snap.self_footprint else None,
        "arithmetic": _capacity_arithmetic(snap, host, settings),
        "notes": [str(n) for n in (getattr(snap, "notes", ()) or ())] + [str(n) for n in extra_notes],
        # The model's own allow-list serializer; no field of it is built here.
        "control": _control_json(room),
        # The models' own allow-list serializers (SPEC-CAPACITY 17.1, 17.2).
        "needs": _needs_module().to_json(needs),
        "vendors": _vendors_module().to_json(vendor_lines),
        # The MCP model's own allow-list serializer (SPEC-CAPACITY 19.1); null when not built.
        "mcp": _capacity_mcp_json(mcp_cost),
        "system_big": [_cap_system_json(p) for p in getattr(snap, "system_big", ()) or ()] if ok else None,
    }
    if ok and not snap.runaways:
        payload["notes"].append(_CAPACITY_RUNAWAY_NOTE)
    return {key: payload[key] for key in _CAPACITY_JSON_KEYS}


def _needs_module() -> Any:
    from . import needs

    return needs


def _vendors_module() -> Any:
    from . import vendors

    return vendors


def _mcp_module() -> Any:
    """``cc_usage_widget.mcp`` (SPEC-CAPACITY 19.1), or ``None`` when it cannot be imported: a
    build without it prints the MCP part as not built, never as no server."""
    try:
        from . import mcp
    except Exception:
        return None
    return mcp


_CAPACITY_CALLS_UNREAD: Any = object()


def _capacity_mcp_calls(settings: Mapping[str, Any], now: float) -> Any:
    """The MCP tool calls per session since yesterday, ``{session id: {server: calls}}``, as the
    panel's own ``attribution.json`` holds them, read once and never written. The two days are
    the store's own rule (``AttributionStore.mcp_calls_recent``, Z8 of the wave 7 fix round): it
    alone says when both days were counted whole, so no second copy of that rule is kept here.
    ``None`` (each call figure unknown, never 0) when either day was not counted whole, and by the
    rule of :func:`_capacity_spend_index`: the store switched off, the test flag, a file missing
    or unparsed, a store without the counter, or any failure."""
    if not bool(settings.get("cost_by_project_enabled", True)) or not _capacity_live_reads_allowed():
        return None
    try:
        from .attribution import AttributionStore

        store = AttributionStore(path=_data_home() / "attribution.json", projects_dir=None)
        store.load()
        if not store.file_read:
            return None
        return store.mcp_calls_recent(now)
    except Exception:
        return None


def _capacity_mcp_cost(
    snap: Any,
    rows: Iterable[Any],
    settings: Mapping[str, Any],
    *,
    now: float | None = None,
    calls: Any = _CAPACITY_CALLS_UNREAD,
) -> Any:
    """What each session's MCP servers hold, from this pass, the way the worker builds it
    (``mcp.build(capacity, sessions, calls, *, now)``, SPEC-CAPACITY 19.1). ``None`` when it was
    not built: Capacity switched off, a pass that did not read, no ``mcp`` module, or a build
    that failed. A failure is never drawn as "no MCP server": that would be a reading."""
    if not bool(dict(settings).get("capacity_enabled", True)):
        return None
    if snap is None or not getattr(snap, "ok", False):
        return None
    mcp = _mcp_module()
    if mcp is None:
        return None
    at = float(_now_ts() if now is None else now)
    if calls is _CAPACITY_CALLS_UNREAD:
        calls = _capacity_mcp_calls(settings, at)
    try:
        return mcp.build(snap, tuple(rows), calls, now=at)
    except Exception:
        return None


def _capacity_mcp_json(cost: Any) -> Any:
    """``mcp.to_json(cost)``, the model's own allow-list; ``None`` when nothing was built."""
    if cost is None:
        return None
    mcp = _mcp_module()
    if mcp is None:
        return None
    try:
        return mcp.to_json(cost)
    except Exception:
        return None


def _capacity_mcp_idle_line(cost: Any) -> str:
    """``bswap capacity mcp``'s line for ``McpCost.idle_sessions`` (SPEC-CAPACITY 19.1 as joined):
    of the sessions that run servers, how many called no MCP tool since yesterday and, when read,
    what their servers hold. ``None`` (the two days not both counted whole) is said in one line,
    never printed as 0 and never left out. ``""`` when no session runs a server. A figure, not
    a finding: when it is worth saying is :func:`mcp.doctor_finding`'s rule, and only the doctor's line applies it."""
    from . import capacity

    sessions = _optional_int(getattr(cost, "sessions", None))
    if not sessions:
        return ""
    idle = _optional_int(getattr(cost, "idle_sessions", None))
    if idle is None:
        return "MCP tool calls are not counted over two whole days yet, so how many sessions called none is unknown."
    held = _optional_int(getattr(cost, "idle_footprint", None))
    size = f" (about {capacity.fmt_size(held)})" if held is not None else ""
    return f"{idle} of the {sessions} sessions that run them called none since yesterday{size}."


def _capacity_mcp_finding(cost: Any) -> str:
    """``mcp.doctor_finding(cost)``, word for word, or ``""``: the model is the one maker of the
    doctor's MCP sentence and of the rule for when there is one, and no copy of that rule is
    kept here. A finding, never an issue: the panel never edits Claude Code's configuration, so
    there is nothing for the doctor to fix."""
    if cost is None:
        return ""
    mcp = _mcp_module()
    if mcp is None:
        return ""
    try:
        return str(mcp.doctor_finding(cost) or "")
    except Exception:
        return ""


def _capacity_answer(snap: Any, rows: Iterable[Any], room: Any, settings: Mapping[str, Any]) -> tuple[Any, tuple[Any, ...]]:
    """The needs-you answer and the vendor lines from this pass, the way the worker builds them
    (SPEC-CAPACITY 17.1, 17.2). This process reads no account usage, no cost index and no
    Antigravity store, so a session stopped at a limit is blocked with its usage unread (never
    open), a tool's spend is a dash, and Antigravity's own count is not read."""
    needs, vendors = _needs_module(), _vendors_module()
    at = float(getattr(room, "built_at", 0.0) or _now_ts()) if room is not None else _now_ts()
    answer = needs.build(room, tuple(rows), (), now=at, settings=settings)
    capacity_on = bool(dict(settings).get("capacity_enabled", True))
    reading = snap if capacity_on and snap is not None and getattr(snap, "ok", False) else None
    lines = vendors.build(reading, _CapacityParts(), now=at)
    return answer, tuple(lines)


@dataclass(frozen=True)
class _CapacityParts:
    """The parts of a panel snapshot :func:`vendors.build` reads, none of which this process
    reads: no cost index, no Antigravity store."""

    cost: Any = None
    antigravity: Any = None


def _print_capacity_answer(answer: Any, lines: Iterable[Any]) -> None:
    """``bswap capacity sessions``: the needs-you items, each in the model's own words and tip,
    then one line per other AI tool in use."""
    items = tuple(getattr(answer, "items", ()) or ())
    print(f"  {BOLD}{CYAN}Needs you{RESET}")
    if not items:
        print(f"    {DIM}Nothing needs you now.{RESET}")
    for item in items:
        print(f"    {item.name}  {GOLD if item.kind != 'blocked' else DIM}{item.words}{RESET}  {DIM}{item.tip}{RESET}")
    print()
    tools = tuple(lines or ())
    if tools:
        print(f"  {BOLD}{CYAN}Other tools in the room{RESET}")
        for line in tools:
            print(f"    {line.text}")
            print(f"      {DIM}{line.tip}{RESET}")
        print()


def _control_json(room: Any) -> dict[str, Any]:
    from . import control

    return control.to_json(room)


def _print_capacity_machine(snap: Any) -> None:
    from . import capacity

    m = snap.machine
    if m is None:
        return
    print(f"  {BOLD}{CYAN}Machine{RESET}")
    print(
        f"    Memory wanted   {BOLD}{capacity.fmt_gb(m.wanted)}{RESET} of {capacity.fmt_gb(m.ram_total)} RAM"
        f"  ·  {capacity.fmt_gb(m.available)} can be handed out now"
    )
    print(f"    {DIM}                (footprints: a compressed page counts at its size before compression){RESET}")
    growth = f"  ·  {capacity.fmt_size(m.swap_growth_10min)} more in 10 min" if m.swap_growth_10min > 0 else ""
    print(f"    Swap            {capacity.fmt_gb(m.swap_used)} of {capacity.fmt_gb(m.swap_total)} in use{growth}")
    print(
        f"    Compressor      {capacity.fmt_gb(m.compressor_occupied)} of RAM holding "
        f"{capacity.fmt_gb(m.compressor_stored)}"
    )
    share = capacity.wall_share(m)
    if share is not None:
        # SPEC-CAPACITY 15.7: nothing is printed when the counters are unread (no guess).
        print(
            f"    Memory limit    compressed memory at {capacity.wall_pct(share)}% of what macOS allows"
            f"  ·  it ends processes at the limit"
        )
    print(f"    Pressure        {m.pressure}")
    busy = f"{m.cpu_busy_pct:.0f}% busy" if m.cpu_busy_pct is not None else "busy share not rated"
    print(f"    CPU             {busy}  ·  {_machine_load_words(m)}")
    print(f"    Thermal         {m.thermal}")
    if m.disk_total > 0:
        print(f"    Disk            {capacity.fmt_gb(m.disk_free)} free of {capacity.fmt_gb(m.disk_total)}")
    else:
        print(f"    Disk            {DIM}not read{RESET}")
    print()


def _print_capacity_sessions(snap: Any) -> None:
    from . import capacity

    print(f"  {BOLD}{CYAN}Sessions by footprint ({len(snap.sessions)}){RESET}")
    if not snap.sessions:
        print(f"    {DIM}No live Claude Code session.{RESET}")
    for load in snap.sessions:
        status = f"  {load.status}" if load.status else ""
        headless = f"  {DIM}headless (not a seat){RESET}" if load.headless else ""
        print(
            f"    {BOLD}{str(load.name)[:28]:<28}{RESET} {capacity.fmt_size(load.footprint):>8}"
            f"  {load.procs} proc{'s' if load.procs != 1 else ''}  {load.cpu_pct:.0f}% CPU{status}{headless}"
        )
        for child in load.children:
            print(f"      {DIM}└ {child.label} {capacity.fmt_size(child.footprint)}{RESET}")
    print()


def _print_capacity_groups(title: str, groups: Iterable[Any], empty: str) -> None:
    from . import capacity

    groups = list(groups)
    print(f"  {BOLD}{CYAN}{title}{RESET}")
    if not groups:
        print(f"    {DIM}{empty}{RESET}")
    for group in groups:
        top = group.top
        largest = (
            f"  {DIM}largest: {top.label} {capacity.fmt_size(top.footprint)}{RESET}"
            if top is not None and group.procs > 1
            else ""
        )
        print(
            f"    {BOLD}{str(group.label)[:28]:<28}{RESET} {capacity.fmt_size(group.footprint):>8}"
            f"  {group.procs} proc{'s' if group.procs != 1 else ''}  {group.cpu_pct:.0f}% CPU{largest}"
        )
    print()


def _print_capacity_system_big(snap: Any) -> None:
    """Root's and other users' processes holding 1 GB or more (SPEC-CAPACITY 15.7), from one
    ``top`` call: the kernel's short name, the footprint and its compressed part."""
    from . import capacity

    rows = tuple(getattr(snap, "system_big", ()) or ())
    print(f"  {BOLD}{CYAN}System and other users' processes (1 GB or more){RESET}")
    if not rows:
        print(f"    {DIM}None listed.{RESET}")
    for proc in rows:
        print(
            f"    {str(proc.name)[:28]:<28} {capacity.fmt_size(proc.footprint):>8}"
            f"  {DIM}{capacity.fmt_size(proc.compressed)} compressed{RESET}"
        )
    print()


def _print_capacity_busiest_and_runaways(snap: Any) -> None:
    from . import capacity

    print(f"  {BOLD}{CYAN}Busiest processes{RESET}")
    if not snap.top_cpu:
        print(f"    {DIM}Nothing above 1% CPU in this sample.{RESET}")
    for line in snap.top_cpu:
        # The owner is a session's name, cut to the width the rows use: a live name that was
        # the start of a prompt ran past 100 characters here (Z6 of the wave 7 fix round).
        owner = f"  {DIM}{str(line.owner)[:28]}{RESET}" if line.owner else ""
        print(f"    {str(line.label)[:28]:<28} {line.cpu_pct:>5.0f}% CPU  {capacity.fmt_size(line.footprint):>8}{owner}")
    print()
    print(f"  {BOLD}{CYAN}Runaways{RESET}")
    if not snap.runaways:
        # Never "None.": a single sample cannot see growth, and the word would be a claim.
        print(f"    {DIM}Not measured here: growth needs minutes of history.{RESET}")
        print(f"    {DIM}The running panel watches for it and notifies.{RESET}")
    for run in snap.runaways:
        print(
            f"    {RED}⚠ {run.label}{RESET} ({run.owner or 'detached'})  {capacity.fmt_size(run.footprint)}"
            f"  ·  rule {run.rule}  ·  {run.growth_mb_min:+.0f} MB/min  ·  {run.cpu_pct:.0f}% CPU"
        )
    print()


def _print_capacity_notes(notes: Iterable[str]) -> None:
    notes = [str(n) for n in notes]
    if not notes:
        return
    print(f"  {BOLD}{CYAN}Notes{RESET}")
    for note in notes:
        print(f"    {GOLD}ℹ {note}{RESET}")
    print()


def _print_capacity_leftovers(leftovers: Iterable[Any]) -> None:
    """The Leftovers group: one row per leftover (label, tree size, processes, class word,
    evidence) and the token to stop it by. Labels and evidence are the engine's: never an
    argv, a path or an environment value (trap 2.9)."""
    from . import capacity

    leftovers = list(leftovers)
    print(f"  {BOLD}{CYAN}Leftovers ({len(leftovers)}){RESET}")
    for left in leftovers:
        procs_word = f"{left.procs} proc{'s' if left.procs != 1 else ''}"
        print(
            f"    {BOLD}{str(left.label)[:28]:<28}{RESET} {capacity.fmt_size(left.footprint):>8}  {procs_word}"
            f"  {_cap_leftover_why(left)}"
        )
        print(f"      {DIM}bswap capacity stop {left.token}{RESET}")
    print(f"    {DIM}ℹ {_CAPACITY_SINGLE_READING_NOTE[0].upper()}{_CAPACITY_SINGLE_READING_NOTE[1:]}.{RESET}")
    print()


def _print_capacity_why(snap: Any, arith: Mapping[str, Any] | None) -> None:
    """The headroom figure line by line, so a person can redo the sum by hand."""
    from . import capacity

    if arith is None:
        return

    def size(value: int | None) -> str:
        if value is None:
            return "not recorded"
        return capacity.fmt_size(value) if value >= 0 else "-" + capacity.fmt_size(-value)

    print(f"  {BOLD}{CYAN}Why this number (SPEC-CAPACITY 3.2){RESET}")
    print(f"    {'free (incl. speculative)':<26} {size(arith['free_bytes']):>12}")
    print(f"    {'+ purgeable':<26} {size(arith['purgeable_bytes']):>12}")
    print(f"    {'+ file-backed':<26} {size(arith['file_backed_bytes']):>12}")
    print(f"    {'= available':<26} {size(arith['available_bytes']):>12}")
    print(
        f"    {'- reserve':<26} {size(arith['reserve_bytes']):>12}"
        f"   {DIM}capacity_reserve_gb = {arith['reserve_gb']}{RESET}"
    )
    print(f"    {'= room':<26} {size(arith['room_bytes']):>12}")
    basis = (
        f"the default: no interactive session to measure"
        if arith["per_session_is_default"]
        else f"median of {arith['sessions_measured']} interactive session{'s' if arith['sessions_measured'] != 1 else ''}"
    )
    print(f"    {'/ per session':<26} {size(arith['per_session_bytes']):>12}   {DIM}{basis}{RESET}")
    shown, now = arith["headroom"], arith.get("headroom_now")
    reading = shown if now is None else now
    print(
        f"    {'= headroom':<26} {str(reading):>12}   "
        f"{DIM}rounded down, never below 0{RESET}"
    )
    if arith["recomputed_headroom"] != reading:
        print(
            f"    {GOLD}ℹ these lines give {arith['recomputed_headroom']}; the engine reported "
            f"{reading}{RESET}"
        )
    if now is not None and shown != now:
        # SPEC-CAPACITY 12.7: the figure shown is the window's lowest, so it can sit below this sum.
        print(
            f"    {GOLD}ℹ the figure shown is {shown}: the lowest of the readings this command has; "
            f"this reading alone gives {now}{RESET}"
        )
    print(
        f"    {DIM}Inactive pages are not counted: most can only be freed by compressing or swapping them.{RESET}"
    )
    print()


def _capacity_help() -> None:
    keys = ", ".join(_CAPACITY_JSON_KEYS)
    print(
        f"{BOLD}Usage:{RESET} {ORANGE}bswap capacity [sessions|tools|why] [--json]{RESET}  {DIM}(aliases: cap, machine){RESET}\n"
        f"  {DIM}How full this Mac is, who holds the memory, and how many more Claude Code sessions fit.{RESET}\n"
        f"  {DIM}(no subcommand)  the start-another sentence, headline, machine, sessions, sessions by{RESET}\n"
        f"  {DIM}                 footprint, AI tools, other heavy apps, busiest processes, runaways and notes{RESET}\n"
        f"  {DIM}sessions         every live Claude Code session as one row: name, account, spend today,{RESET}\n"
        f"  {DIM}                 memory, state (a dash is a figure that was not read, never a zero); then{RESET}\n"
        f"  {DIM}                 every session by the footprint of its process tree{RESET}\n"
        f"  {DIM}tools            AI tools (desktop apps, Codex, Antigravity, local models, the container VM){RESET}\n"
        f"  {DIM}                 and any other app tree above 1 GB{RESET}\n"
        f"  {DIM}why              the headroom arithmetic line by line: available = free + purgeable +{RESET}\n"
        f"  {DIM}                 file-backed; minus the reserve; divided by the median session; rounded down{RESET}\n"
        f"  {DIM}--json / -j      ANSI-free JSON with the stable keys: {keys}.{RESET}\n"
        f"  {DIM}                 Sizes are bytes; a process is a label and a place, never an argv or a path.{RESET}\n"
        f"  {DIM}                 With \"ok\": false every figure is null and the notes say why.{RESET}\n"
        f"  {DIM}                 \"runaways\" is null: a single sample cannot measure growth; the running{RESET}\n"
        f"  {DIM}                 panel watches for it. \"self_footprint_bytes\" is the running panel's own{RESET}\n"
        f"  {DIM}                 footprint, null when no panel runs.{RESET}\n"
        f"  {DIM}                 \"headroom\" is the figure shown and \"headroom_now\" this reading's own. Here they{RESET}\n"
        f"  {DIM}                 are the same: one command has no history. The running panel shows the{RESET}\n"
        f"  {DIM}                 lowest reading of its last 3 minutes, which can be lower.{RESET}\n"
        f"  {DIM}                 \"leftovers\" lists every leftover with the keys:{RESET}\n"
        f"  {DIM}                 {', '.join(_CAPACITY_LEFTOVER_KEYS)};{RESET}\n"
        f"  {DIM}                 \"class\" is likely, big or listed (never proven here), \"footprint_bytes\" is its{RESET}\n"
        f"  {DIM}                 whole tree; null when the pass did not read.{RESET}\n"
        f"  {DIM}                 \"control\" is the control room (schema bswap.control/1): start_another (verdict{RESET}\n"
        f"  {DIM}                 yes, tight, no or unknown, the number, the reasons, the sentence) and one entry{RESET}\n"
        f"  {DIM}                 per session. Accounts' quota is not read here: its half is the running{RESET}\n"
        f"  {DIM}                 panel's last answer (room.json) while that is under a minute old, else unknown.{RESET}\n"
        f"  {DIM}                 \"needs\" is the needs-you answer: how many sessions wait for you and why.{RESET}\n"
        f"  {DIM}                 \"vendors\" is one line each for Codex and Antigravity: their accounts and sessions.{RESET}\n"
        f"  {DIM}                 \"mcp\" is what each session's MCP servers hold (schema bswap.mcp/1), null when{RESET}\n"
        f"  {DIM}                 it could not be built.{RESET}\n"
        f"  {DIM}Samples once in this process (about half a second); reads today's spend from the panel's{RESET}\n"
        f"  {DIM}attribution.json and writes nothing.{RESET}\n"
        f"\n"
        f"{BOLD}Usage:{RESET} {ORANGE}bswap capacity orphans [--json]{RESET}  {DIM}(alias: leftovers){RESET}\n"
        f"  {DIM}Every developer process nobody is waiting for any more, with its token, label, class,{RESET}\n"
        f"  {DIM}evidence, tree size and number of processes. --json prints {', '.join(_CAPACITY_ORPHANS_JSON_KEYS)}.{RESET}\n"
        f"  {DIM}One reading cannot know a leftover came from an ended session (the running panel can),{RESET}\n"
        f"  {DIM}so nothing here is called proven.{RESET}\n"
        f"\n"
        f"{BOLD}Usage:{RESET} {ORANGE}bswap capacity stop <token> [--force] [--yes]{RESET}\n"
        f"  {DIM}Stop one leftover by the token `bswap capacity orphans` prints (<pid>.<start>; a bare pid{RESET}\n"
        f"  {DIM}is refused). Reads it again, says what it is and why, asks [y/N] on a terminal, and wakes{RESET}\n"
        f"  {DIM}the panel after a stop. Stop asks it to quit and forces nothing; --force ends it and its{RESET}\n"
        f"  {DIM}children at once, and unsaved work in them is lost. With no terminal, --yes is required.{RESET}\n"
        f"  {DIM}Exit 0 only when the signal was sent; 1 when refused or declined; 2 on a usage error.{RESET}\n"
        f"\n"
        f"{BOLD}Usage:{RESET} {ORANGE}bswap capacity end <name>{RESET}\n"
        f"  {DIM}End one idle session by the exact name `bswap capacity sessions` prints (rows marked{RESET}\n"
        f"  {DIM}\"{_CAPACITY_CAN_END_MARK}\": idle 15 minutes or more). Says what it is, asks [y/N] on a terminal, reads{RESET}\n"
        f"  {DIM}the session again and sends it one quit request; nothing is forced. Its conversation is{RESET}\n"
        f"  {DIM}saved: claude --resume in its folder continues it. There is no --yes: with no terminal{RESET}\n"
        f"  {DIM}nothing is ended. Exit 0 only when the request was sent; 1 when refused or declined.{RESET}\n"
        f"\n"
        f"{BOLD}Usage:{RESET} {ORANGE}bswap capacity mcp [--json]{RESET}\n"
        f"  {DIM}The MCP servers every live session started: one line per kind with its sessions, memory and{RESET}\n"
        f"  {DIM}calls since yesterday, and the doctor's finding when a kind runs widely and is seldom called.{RESET}\n"
        f"  {DIM}Reads the calls of today and yesterday from the panel's attribution.json (unknown until both{RESET}\n"
        f"  {DIM}days were counted whole); writes nothing and changes no setting.{RESET}\n"
        f"  {DIM}--json prints the bswap.mcp/1 document. Exit 1 when nothing could be read.{RESET}\n"
        f"\n"
        f"{BOLD}Usage:{RESET} {ORANGE}bswap capacity tuning [--json] [--compare DAYS]{RESET}\n"
        f"  {DIM}Which of three habits fills this Mac (test runners that fork a worker per core, typechecks{RESET}\n"
        f"  {DIM}run again and again, heavy runs around the queue), from the panel's daily counters in{RESET}\n"
        f"  {DIM}tuning.json. A finding needs three days. --compare N (1 to 35) puts the last N calendar{RESET}\n"
        f"  {DIM}days beside the N before them; nothing is called better until the later span has three{RESET}\n"
        f"  {DIM}days. Read-only. Exit 1 when the counters could not be read.{RESET}\n"
        f"\n"
        f"{BOLD}Usage:{RESET} {ORANGE}bswap capacity containers [--json]{RESET}\n"
        f"  {DIM}One read of the containers inside the VM: each one's memory and limit, the total, and{RESET}\n"
        f"  {DIM}advice when they use less than half of what the VM holds; no advice while more than one{RESET}\n"
        f"  {DIM}container product runs, as the VM's size is then not known to be this tool's. Changes{RESET}\n"
        f"  {DIM}nothing. While this Mac's memory is critical no container is read (exit 1). Each run is its{RESET}\n"
        f"  {DIM}own asking: the once-a-minute bound is the panel's alone. Exit 1, with the reason, when{RESET}\n"
        f"  {DIM}the containers could not be listed.{RESET}"
    )


def _cmd_capacity(args: list[str]) -> int:
    """``bswap capacity``: machine headroom and the live AI fleet (SPEC-CAPACITY.md, phase 0),
    and the Stop slice's ``orphans`` and ``stop`` (section 12.6)."""
    action = next((i for i, a in enumerate(args) if not a.startswith("-")), None)
    if action is not None and args[action].lower() in _CAPACITY_ACTION_SUBCOMMANDS:
        rest = args[:action] + args[action + 1 :]
        if args[action].lower() == "stop":
            return _cmd_capacity_stop(rest)
        if args[action].lower() == "end":
            return _cmd_capacity_end(rest)
        if args[action].lower() == "mcp":
            return _cmd_capacity_mcp(rest)
        if args[action].lower() == "tuning":
            return _cmd_capacity_tuning(rest)
        if args[action].lower() == "containers":
            return _cmd_capacity_containers(rest)
        return _cmd_capacity_orphans(rest)

    if any(a in {"-h", "--help", "help"} for a in args):
        _capacity_help()
        return 0

    as_json = False
    sub = ""
    for arg in args:
        low = arg.lower()
        if arg in {"--json", "-j"}:
            as_json = True
        elif not sub and low in _CAPACITY_SUBCOMMANDS:
            sub = low
        else:
            hint = ""
            if not arg.startswith("-"):
                close = difflib.get_close_matches(low, _CAPACITY_SUBCOMMANDS + _CAPACITY_ACTION_SUBCOMMANDS, n=1, cutoff=0.72)
                if close:
                    hint = f" Did you mean `bswap capacity {close[0]}`?"
            print(
                f"{RED}Unknown option for `bswap capacity`: {arg!r}.{hint} "
                f"Usage: bswap capacity [sessions|tools|why|orphans|stop <token>|mcp|tuning|containers] "
                f"[--json]{RESET}",
                file=sys.stderr,
            )
            return 2

    settings = _capacity_settings()
    rows = _capacity_live_fleet_rows()
    snap, host = _capacity_sample(rows, settings)
    room = _capacity_control_room(snap, rows, settings, quota=_capacity_room_quota())
    answer, vendor_lines = _capacity_answer(snap, rows, room, settings)
    extra_notes: list[str] = []
    if not bool(settings.get("capacity_enabled", True)):
        extra_notes.append(
            "capacity_enabled is false: the panel does not sample; this command sampled once because you asked"
        )

    if as_json:
        mcp_cost = _capacity_mcp_cost(snap, rows, settings)
        print(json.dumps(_capacity_payload(snap, host, settings, extra_notes, room, answer, vendor_lines,
                                           mcp_cost), indent=2))
        return 0

    from . import capacity

    print(f"{BOLD}{ORANGE}━━━ CAPACITY · THIS MAC ━━━{RESET}\n")
    # SPEC-CAPACITY 13.7: the command opens with the model's start-another sentence.
    print(f"  {BOLD}{_capacity_sentence_colour(room)}{room.start.sentence}{RESET}")
    # SPEC-CAPACITY 17.1: the needs-you sentence under it, nothing when it is empty.
    if answer.sentence:
        print(f"  {GOLD if answer.count else DIM}{answer.sentence}{RESET}")
    print()
    if not getattr(snap, "ok", False):
        print(f"  {GOLD}Not measured.{RESET}")
        print()
        if sub in ("", "sessions"):
            # The sessions keep everything but memory (SPEC-CAPACITY 13.5).
            _print_capacity_room(room)
        if sub == "sessions":
            _print_capacity_answer(answer, vendor_lines)
        _print_capacity_notes([*(getattr(snap, "notes", ()) or ()), *extra_notes])
        return 0

    severity = capacity.STATE_SEVERITY.get(snap.state, "ok")
    colour = RED if severity == "crit" else (GOLD if severity == "warn" else GREEN)
    # The engine's sentence already says what the figure means ("room for 8 more sessions of
    # about 499 MB"); it is the one owner of those words, so nothing is added to it here.
    print(f"  {BOLD}{colour}{_capacity_headline(snap)}{RESET}")
    print()

    if sub == "why":
        _print_capacity_why(snap, _capacity_arithmetic(snap, host, settings))
    elif sub == "sessions":
        _print_capacity_room(room)
        _print_capacity_answer(answer, vendor_lines)
        _print_capacity_sessions(snap)
    elif sub == "tools":
        _print_capacity_groups("AI tools", snap.tools, "No AI tool running.")
        _print_capacity_groups("Other heavy apps (1 GB or more)", snap.other_apps, "None.")
        _print_capacity_system_big(snap)
    else:
        _print_capacity_machine(snap)
        _print_capacity_room(room)
        _print_capacity_sessions(snap)
        _print_capacity_groups("AI tools", snap.tools, "No AI tool running.")
        _print_capacity_groups("Other heavy apps (1 GB or more)", snap.other_apps, "None.")
        _print_capacity_system_big(snap)
        _print_capacity_busiest_and_runaways(snap)
        if _cap_leftovers(snap):
            _print_capacity_leftovers(_cap_leftovers(snap))
    _print_capacity_notes([*snap.notes, *extra_notes])
    return 0


def _cmd_capacity_orphans(args: list[str]) -> int:
    """``bswap capacity orphans`` (alias ``leftovers``): every leftover of one reading, with the
    token ``bswap capacity stop`` takes (SPEC-CAPACITY 12.6).

    One quick pass: a leftover needs no CPU share. One pass also means no session root can
    be seen to disappear, so no row is ever *proven* here; the output says so once."""
    as_json = False
    for arg in args:
        if arg in {"-h", "--help", "help"}:
            _capacity_help()
            return 0
        if arg in {"--json", "-j"}:
            as_json = True
            continue
        print(
            f"{RED}Unknown option for `bswap capacity orphans`: {arg!r}. "
            f"Usage: bswap capacity orphans [--json]{RESET}",
            file=sys.stderr,
        )
        return 2

    settings = _capacity_settings()
    snap, _host = _capacity_sample(None, settings, quick=True)
    ok = bool(getattr(snap, "ok", False))
    leftovers = _cap_leftovers(snap)
    notes = [str(n) for n in (getattr(snap, "notes", ()) or ())]
    if as_json:
        payload = {
            "ok": ok,
            "sampled_at": float(getattr(snap, "sampled_at", 0.0) or 0.0),
            # null, not []: an unread pass found nothing, which is not "none".
            "leftovers": [_cap_leftover_json(left) for left in leftovers] if ok else None,
            "notes": notes + ([_CAPACITY_SINGLE_READING_NOTE] if ok else []),
        }
        print(json.dumps({key: payload[key] for key in _CAPACITY_ORPHANS_JSON_KEYS}, indent=2))
        return 0

    print(f"{BOLD}{ORANGE}━━━ CAPACITY · LEFTOVERS ━━━{RESET}\n")
    if not ok:
        print(f"  {GOLD}Not measured.{RESET}")
        print()
        _print_capacity_notes(notes)
        return 0
    if not leftovers:
        print(f"  {GREEN}No leftover developer process in this reading.{RESET}")
        print(f"  {DIM}ℹ {_CAPACITY_SINGLE_READING_NOTE[0].upper()}{_CAPACITY_SINGLE_READING_NOTE[1:]}.{RESET}")
        print()
    else:
        _print_capacity_leftovers(leftovers)
    _print_capacity_notes(notes)
    return 0


def _capacity_sub_args(args: list[str], name: str, usage: str) -> tuple[bool, int | None]:
    """``(as_json, exit code or None)`` for a subcommand whose only option is ``--json``:
    help prints the capacity help and exits 0, anything else is a usage error (exit 2)."""
    as_json = False
    for arg in args:
        if arg in {"-h", "--help", "help"}:
            _capacity_help()
            return as_json, 0
        if arg in {"--json", "-j"}:
            as_json = True
            continue
        print(f"{RED}Unknown option for `bswap capacity {name}`: {arg!r}. Usage: {usage}{RESET}", file=sys.stderr)
        return as_json, 2
    return as_json, None


def _cmd_capacity_mcp(args: list[str]) -> int:
    """``bswap capacity mcp [--json]``: what each session's MCP servers hold (SPEC-CAPACITY 19.1).

    One quick Capacity pass (memory only, no CPU share) and the tool calls since yesterday from the panel's
    own ``attribution.json``, read once and never written. The sentence, one line per kind in
    the model's own words, then the doctor's finding when there is one. ``--json`` prints
    ``mcp.to_json``. A pass that did not read, or a count that could not be built, says so
    and exits 1: nothing read is never "no MCP server"."""
    as_json, code = _capacity_sub_args(args, "mcp", "bswap capacity mcp [--json]")
    if code is not None:
        return code
    settings = _capacity_settings()
    # Asked for by name: counted even while the panel's own sampling is switched off.
    asked = dict(settings, capacity_enabled=True)
    rows = _capacity_live_fleet_rows()
    snap, _host = _capacity_sample(rows, asked, quick=True)
    notes = [str(n) for n in (getattr(snap, "notes", ()) or ())]
    if not getattr(snap, "ok", False):
        if as_json:
            print("null")
        print(f"{GOLD}Not measured: the MCP servers were not counted"
              f"{' (' + '; '.join(notes) + ')' if notes else ''}.{RESET}", file=sys.stderr)
        return 1
    cost = _capacity_mcp_cost(snap, rows, asked)
    if cost is None:
        if as_json:
            print("null")
        print(f"{GOLD}The MCP servers could not be counted in this reading.{RESET}", file=sys.stderr)
        return 1
    if as_json:
        print(json.dumps(_capacity_mcp_json(cost), indent=2))
        return 0
    print(f"{BOLD}{ORANGE}━━━ CAPACITY · MCP SERVERS ━━━{RESET}\n")
    sentence = str(getattr(cost, "sentence", "") or "")
    print(f"  {BOLD}{sentence or 'No MCP server runs in a live Claude Code session.'}{RESET}")
    for kind in tuple(getattr(cost, "kinds", ()) or ()):
        print(f"    {getattr(kind, 'text', '')}")
    idle_line = _capacity_mcp_idle_line(cost)
    finding = _capacity_mcp_finding(cost)
    # The model's finding, when it is the one about idle sessions, says the idle figure itself
    # with what to do about it: the same numbers are not printed on two lines. No copy of the
    # finding's rule is kept here: the line is left out only when the finding holds its words.
    if idle_line and idle_line.split(" (")[0].rstrip(".") not in finding:
        print(f"  {idle_line}")
    if finding:
        print(f"  {GOLD}ℹ {finding}{RESET}")
    print()
    return 0


def _tuning_module() -> Any:
    """``cc_usage_widget.tuning`` (SPEC-CAPACITY 19.2), or ``None`` when it cannot be imported."""
    try:
        from . import tuning
    except Exception:
        return None
    return tuning


def _tuning_finding(finding: Any) -> tuple[str, str, str]:
    """A finding's ``(key, text, tip)``, as a tuple or as an object with those three names."""
    try:
        key, text, tip = finding
        return str(key), str(text), str(tip)
    except (TypeError, ValueError):
        return (str(getattr(finding, "key", "")), str(getattr(finding, "text", "")),
                str(getattr(finding, "tip", "")))


def _tuning_findings(report: Any) -> list[tuple[str, str, str]]:
    return [_tuning_finding(f) for f in tuple(getattr(report, "findings", ()) or ())]


_TUNING_DAY_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
"""A tuning record's day as ``tuning`` writes it. ``date.fromisoformat`` alone also takes
``20261205`` and ``2026-12-05T00:00``, which no record of the module's carries."""


def _tuning_record_day(item: Any) -> dt.date | None:
    """The calendar day of one ``tuning.TuningDay``, from its ``day`` field alone; ``None`` when
    that is not a ``YYYY-MM-DD`` date."""
    raw = getattr(item, "day", None)
    if not isinstance(raw, str) or _TUNING_DAY_RE.fullmatch(raw) is None:
        return None
    try:
        return dt.date.fromisoformat(raw)
    except ValueError:
        return None


def _tuning_spans(days: Any, n: int, today: dt.date) -> tuple[list[Any], list[Any]]:
    """``(before, after)``: the records of the last *n* calendar days (today included) and of the
    *n* calendar days before them, oldest first, from what ``tuning.load`` returned (a tuple of
    ``TuningDay``).

    Calendar days, not the last *n* entries: on a Mac where the panel did not run every day
    the later span can hold fewer days of counters than it spans, which is exactly when a
    comparison must not call anything better (SPEC-CAPACITY 19.2). Each record's day is its own
    ``day`` field; a record without a ``YYYY-MM-DD`` day is left out, never a reason to slice by
    position, which would compare spans that are not the same calendar days (Z14 of the wave 7
    fix round). *n* is 1 to 35, which the caller checked: the dates below stay in range."""
    after_from = today - dt.timedelta(days=n - 1)
    before_from = after_from - dt.timedelta(days=n)
    before: list[Any] = []
    after: list[Any] = []
    for item in tuple(days) if isinstance(days, (list, tuple)) else ():
        day = _tuning_record_day(item)
        if day is None:
            continue
        if after_from <= day <= today:
            after.append(item)
        elif before_from <= day < after_from:
            before.append(item)
    return before, after


def _plain_json(value: Any, depth: int = 0) -> Any:
    """Numbers, words, lists and mappings of them, from dataclasses, mappings and sequences;
    anything else is ``None``. For the tuning counters, which hold counts and sums only."""
    if depth > 6:
        return None
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if is_dataclass(value) and not isinstance(value, type):
        return {name: _plain_json(getattr(value, name), depth + 1) for name in value.__dataclass_fields__}
    if isinstance(value, Mapping):
        return {str(k): _plain_json(v, depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain_json(v, depth + 1) for v in value]
    return None


def _tuning_judged_days(span: Any, key: str) -> int:
    """The days of *span* (a ``tuning.TuningSpan``) that can judge the habit *key*: the days the
    queue was on for ``queue_bypass``, which is counted only in such passes, and the measured
    days for the others, as ``tuning.report`` and ``tuning.compare`` count them."""
    field = "queue_days" if key == "queue_bypass" else "days"
    return _optional_int(getattr(span, field, None)) or 0


def _tuning_span_word(findings: Mapping[str, Any], key: str, days: int, min_days: int) -> str:
    if key in findings:
        return str(findings[key][1])
    if days < min_days:
        return f"not judged ({days} day{'s' if days != 1 else ''})"
    return "not seen"


def _cmd_capacity_tuning(args: list[str]) -> int:
    """``bswap capacity tuning [--json] [--compare DAYS]``: which of the three habits fills this
    Mac (SPEC-CAPACITY 19.2), from the panel's own daily counters in ``tuning.json``.

    Read-only: it never observes a pass and never writes the counters (the running panel
    keeps them). A finding needs three days of counters; with fewer it says how many there
    are. ``--compare N`` (1 to :data:`_TUNING_COMPARE_MAX_DAYS`) puts the last N calendar days
    beside the N before them and calls a habit better only when the later span has three days.
    A tuning.json that is there and could not be read (``tuning.load`` gives ``None``) says so
    and exits 1, ``null`` under --json: unread counters are never zero days (Z13 of the wave 7
    fix round)."""
    as_json = False
    compare: int | None = None
    usage = "bswap capacity tuning [--json] [--compare DAYS]"
    index = 0
    while index < len(args):
        arg = args[index]
        if arg in {"-h", "--help", "help"}:
            _capacity_help()
            return 0
        if arg in {"--json", "-j"}:
            as_json = True
        elif arg == "--compare" or arg.startswith("--compare="):
            raw = arg.partition("=")[2] if "=" in arg else (args[index + 1] if index + 1 < len(args) else "")
            index += 0 if "=" in arg else 1
            try:
                compare = int(raw)
            except ValueError:
                compare = 0
            if not 1 <= compare <= _TUNING_COMPARE_MAX_DAYS:
                print(f"{RED}--compare takes a whole number of days, 1 to {_TUNING_COMPARE_MAX_DAYS}. "
                      f"Usage: {usage}{RESET}", file=sys.stderr)
                return 2
        else:
            print(f"{RED}Unknown option for `bswap capacity tuning`: {arg!r}. Usage: {usage}{RESET}",
                  file=sys.stderr)
            return 2
        index += 1

    tuning = _tuning_module()
    if tuning is None:
        print(f"{GOLD}The tuning counters cannot be read: this build has no tuning module.{RESET}", file=sys.stderr)
        return 1
    min_days = int(getattr(tuning, "MIN_DAYS", _TUNING_MIN_DAYS))
    try:
        days = tuning.load(path=str(_data_home() / "tuning.json"))
    except Exception:
        days = None
    if days is None:
        # There and not read (no permission, a folder, not JSON, another schema): unread
        # counters are not zero days, so nothing below may count them.
        if as_json:
            print("null")
        print(f"{GOLD}The tuning counters could not be read.{RESET}", file=sys.stderr)
        return 1
    try:
        # Days of counters are the days with a measured pass, as the module counts them: a day
        # it kept with no pass read is no evidence, and tuning.report makes no finding from it.
        count = int(tuning.span(days).days)
    except Exception as exc:
        print(f"{GOLD}The tuning counters could not be read ({type(exc).__name__}).{RESET}", file=sys.stderr)
        return 1
    schema = str(getattr(tuning, "TUNING_SCHEMA", "bswap.tuning/1"))

    if compare is None:
        try:
            # The module's own rule: no finding from fewer than three days of counters.
            findings = _tuning_findings(tuning.report(days))
        except Exception as exc:
            print(f"{GOLD}The tuning report could not be made ({type(exc).__name__}).{RESET}", file=sys.stderr)
            return 1
        if as_json:
            print(json.dumps({
                "schema": schema,
                "days": count,
                "enough_days": count >= min_days,
                "findings": [{"key": k, "text": t, "tip": p} for k, t, p in findings],
            }, indent=2))
            return 0
        print(f"{BOLD}{ORANGE}━━━ CAPACITY · TUNING ━━━{RESET}\n")
        if count < min_days:
            print(f"  {GOLD}Not three days of counters yet: {count} day{'s' if count != 1 else ''} so far.{RESET}")
            print(f"  {DIM}The running panel counts each day; a finding needs three.{RESET}")
        elif not findings:
            print(f"  {GREEN}None of the three habits shows in {count} days of counters.{RESET}")
        for _key, text, tip in findings:
            print(f"  {text}")
            print(f"    {DIM}{tip}{RESET}")
        print()
        return 0

    before, after = _tuning_spans(days, compare, dt.date.fromtimestamp(_now_ts()))
    try:
        found_before = {k: (k, t, p) for k, t, p in _tuning_findings(tuning.report(before))}
        found_after = {k: (k, t, p) for k, t, p in _tuning_findings(tuning.report(after))}
        # Both spans' counters and each habit's verdict, by the module's own rule (better only
        # when the later span has three days that can judge it); no second copy of it here.
        compared = tuning.compare(before, after)
        verdicts = {str(k): str(v) for k, v in tuple(getattr(compared, "verdicts", ()) or ())}
        span_before, span_after = compared.before, compared.after
    except Exception as exc:
        print(f"{GOLD}The tuning report could not be made ({type(exc).__name__}).{RESET}", file=sys.stderr)
        return 1
    n_before, n_after = _tuning_judged_days(span_before, ""), _tuning_judged_days(span_after, "")
    counters = _plain_json(compared)
    rows = []
    for key in (*_TUNING_KEYS, *sorted((set(found_before) | set(found_after)) - set(_TUNING_KEYS))):
        rows.append({
            "key": key,
            "before": _tuning_span_word(found_before, key, _tuning_judged_days(span_before, key), min_days),
            "after": _tuning_span_word(found_after, key, _tuning_judged_days(span_after, key), min_days),
            "verdict": verdicts.get(key, ""),
        })
    if as_json:
        print(json.dumps({
            "schema": schema,
            "days": count,
            "compare_days": compare,
            "before_days": n_before,
            "after_days": n_after,
            "habits": rows,
            "counters": counters,
        }, indent=2))
        return 0
    print(f"{BOLD}{ORANGE}━━━ CAPACITY · TUNING, BEFORE AND AFTER ━━━{RESET}\n")
    print(f"  The last {compare} day{'s' if compare != 1 else ''} ({n_after} with counters) beside the "
          f"{compare} before them ({n_before} with counters)")
    for row in rows:
        print(f"    {BOLD}{row['key']}{RESET}")
        print(f"      before  {row['before']}")
        print(f"      after   {row['after']}")
        if row["verdict"]:
            colour = GREEN if row["verdict"] == "better" else DIM
            print(f"      {colour}{row['verdict']}{RESET}")
    if n_after < min_days:
        print(f"  {DIM}ℹ Nothing is called better until the later span has three days.{RESET}")
    print()
    return 0


def _containers_module() -> Any:
    """``cc_usage_widget.containers`` (SPEC-CAPACITY 19.3), or ``None`` when it cannot be imported."""
    try:
        from . import containers
    except Exception:
        return None
    return containers


def _containers_vm_held(snap: Any) -> bool:
    """Whether this reading holds a container VM group (``container_vm``) at all: with one and no
    figure from ``containers.vm_bytes_for`` the VM's size is there but not known to be this
    tool's (more than one container product runs, or one whose owner was not read)."""
    if snap is None or getattr(snap, "ok", False) is not True:
        return False
    groups = tuple(getattr(snap, "tools", ()) or ()) + tuple(getattr(snap, "other_apps", ()) or ())
    return any(getattr(group, "key", "") == "container_vm" for group in groups)


def _containers_json(read: Any) -> dict[str, Any]:
    """One read for ``--json``: each row's name, memory and limit (bytes; null when unread)."""
    return {
        "ok": bool(getattr(read, "ok", False)),
        "read_at": _optional_float(getattr(read, "read_at", None)),
        "rows": [
            {"name": str(name), "bytes": _optional_int(size), "limit": _optional_int(limit)}
            for name, size, limit in tuple(getattr(read, "rows", ()) or ())
        ],
        "vm_bytes": _optional_int(getattr(read, "vm_bytes", None)),
        "used_bytes": _optional_int(getattr(read, "used_bytes", None)),
        "advice": str(getattr(read, "advice", "") or ""),
        "note": str(getattr(read, "note", "") or ""),
    }


def _cmd_capacity_containers(args: list[str]) -> int:
    """``bswap capacity containers [--json]``: one read of the containers inside the VM
    (SPEC-CAPACITY 19.3) through ``containers.read``, with the VM's size from one quick pass.

    Each container's name, memory and limit, the totals and the advice. A container's name is
    printed here and nowhere else: never logged, never written. A read that failed says why in
    its own note and exits 1. Nothing here changes the VM.

    While this command's own Capacity reading is critical no container is read (a read is a
    process start): one sentence, exit 1, ``null`` under --json (Z1 of the wave 7 fix round).
    The panel's once-a-minute bound is not kept here: a command a person runs is its own asking.
    The VM's size is ``containers.vm_bytes_for`` alone, one container product's VM; with none
    (two products, an owner not read) there is no advice and the line says the size is not
    known to be this tool's (Z9)."""
    as_json, code = _capacity_sub_args(args, "containers", "bswap capacity containers [--json]")
    if code is not None:
        return code
    from . import capacity

    containers = _containers_module()
    read: Any = None
    note = ""
    vm_unowned = False
    if containers is None:
        note = "this build has no containers reader"
    elif not _capacity_live_reads_allowed():
        note = "containers are not read under CC_USAGE_WIDGET_NO_REVEAL"
    else:
        snap, _host = _capacity_sample((), _capacity_settings(), quick=True)
        if getattr(snap, "state", "") == capacity.STATE_CRITICAL:
            if as_json:
                print("null")
            print(f"{GOLD}The containers are not listed while this Mac's memory is critical.{RESET}",
                  file=sys.stderr)
            return 1
        try:
            vm_bytes = containers.vm_bytes_for(snap)
        except Exception:
            vm_bytes = None  # no figure known to be this tool's: no advice, never a guess
        vm_unowned = vm_bytes is None and _containers_vm_held(snap)
        try:
            read = containers.read(vm_bytes=vm_bytes)
        except Exception as exc:
            note = f"the read failed ({type(exc).__name__})"
    if read is not None and not getattr(read, "ok", False):
        note = str(getattr(read, "note", "") or "") or "the read failed"
    if read is None or not getattr(read, "ok", False):
        if as_json:
            doc = _containers_json(read) if read is not None else {
                "ok": False, "read_at": None, "rows": [], "vm_bytes": None, "used_bytes": None,
                "advice": "", "note": note,
            }
            print(json.dumps(doc, indent=2))
        print(f"{GOLD}The containers could not be listed: {note}.{RESET}", file=sys.stderr)
        return 1
    if as_json:
        print(json.dumps(_containers_json(read), indent=2))
        return 0

    def size(value: Any) -> str:
        known = _optional_int(value)
        return capacity.fmt_size(known) if known is not None and known >= 0 else "–"

    rows = tuple(getattr(read, "rows", ()) or ())
    print(f"{BOLD}{ORANGE}━━━ CAPACITY · CONTAINERS ━━━{RESET}\n")
    if not rows:
        print(f"  {DIM}No container is running.{RESET}")
    else:
        width = min(32, max(len("container"), *(len(str(r[0])) for r in rows)))
        print(f"    {DIM}{'container':<{width}}  {'memory':>9}  {'limit':>9}{RESET}")
        for name, used, limit in rows:
            label = str(name) if len(str(name)) <= width else str(name)[: width - 1] + "…"
            print(f"    {label:<{width}}  {size(used):>9}  {size(limit):>9}")
    vm = getattr(read, "vm_bytes", None)
    if _optional_int(vm) is not None:
        vm_words = f"the VM holds {size(vm)}"
    elif vm_unowned:
        vm_words = "the VM's size is not known to be this tool's"
    else:
        vm_words = "the VM holds an amount that was not read"
    print(f"  Together {size(getattr(read, 'used_bytes', None))}  ·  {vm_words}")
    advice = str(getattr(read, "advice", "") or "")
    if advice:
        print(f"  {GOLD}{advice}{RESET}")
    print()
    return 0


def _capacity_default_waker() -> None:
    """Wake the running panel so its Capacity rows redraw now; a no-op under the test flag."""
    _notify_panel_wake(("capacity",))


def _capacity_ask(prompt: str) -> str:
    return input(prompt)


def _capacity_stdin_is_terminal() -> bool:
    try:
        return bool(sys.stdin is not None and sys.stdin.isatty())
    except (AttributeError, ValueError, OSError):
        return False


def _cmd_capacity_stop(
    args: list[str],
    *,
    table: Any = None,
    killer: Callable[[int, int], None] | None = None,
    ask: Callable[[str], str] | None = None,
    is_terminal: Callable[[], bool] | None = None,
    waker: Callable[[], Any] | None = None,
) -> int:
    """``bswap capacity stop <token> [--force] [--yes]`` (SPEC-CAPACITY 4.10, 12.6).

    A token is ``<pid>.<start in microseconds>`` from ``bswap capacity orphans``; a bare pid is
    a usage error, because a pid alone may belong to another process by now (trap 2.2). The
    command builds its own engine, takes one sample with the fleet's rows (so a live
    session's root is known and refused), judges the identity, says what it is and why, asks,
    and only then calls :func:`capacity_stop.stop` or :func:`capacity_stop.force_stop`, which
    judge again at the moment they signal. Exit 0 only when the signal was sent.

    The keyword arguments are seams for tests and default to the real thing: ``table`` (the
    live process table), ``killer`` (``None`` lets :mod:`capacity_stop` choose, which signals
    nothing under ``CC_USAGE_WIDGET_NO_REVEAL``), ``ask`` (``input``), ``is_terminal``
    (whether stdin is a terminal) and ``waker`` (the ``capacity`` wake of the running panel).
    """
    from . import capacity, capacity_stop

    force = yes = False
    tokens: list[str] = []
    for arg in args:
        if arg in {"-h", "--help", "help"}:
            _capacity_help()
            return 0
        if arg in {"--force", "-f"}:
            force = True
        elif arg in {"--yes", "-y"}:
            yes = True
        elif arg.startswith("-") and not arg[1:2].isdigit():
            print(
                f"{RED}Unknown option for `bswap capacity stop`: {arg!r}. "
                f"Usage: bswap capacity stop <token> [--force] [--yes]{RESET}",
                file=sys.stderr,
            )
            return 2
        else:
            tokens.append(arg)
    usage_hint = "Take the token from `bswap capacity orphans` (it reads <pid>.<start>)."
    if len(tokens) != 1:
        print(
            f"{RED}`bswap capacity stop` takes one token. {usage_hint}{RESET}",
            file=sys.stderr,
        )
        return 2
    ident = capacity_stop.parse_token(tokens[0])
    if ident is None:
        print(
            f"{RED}{tokens[0]!r} is not a token: a process number alone may belong to another "
            f"process by now. {usage_hint}{RESET}",
            file=sys.stderr,
        )
        return 2
    pid, start_us = ident
    token = capacity_stop.format_token(pid, start_us)

    if table is None:
        if not _capacity_live_reads_allowed():
            print(
                f"{GOLD}Nothing was stopped: process readings are not taken under CC_USAGE_WIDGET_NO_REVEAL.{RESET}",
                file=sys.stderr,
            )
            return 1
        table = capacity.default_table()
        if table is None:
            print(f"{GOLD}Nothing was stopped: process readings are not available on this system.{RESET}", file=sys.stderr)
            return 1
    try:
        panel_pid, _stale = _probe_lock_pid()
    except Exception:
        panel_pid = None
    try:
        engine = capacity.CapacityEngine(table, self_pid=int(panel_pid) if panel_pid else 0)
        engine.sample(_capacity_fleet_rows(), _capacity_settings())
        verdict = engine.judge(pid, start_us)
    except Exception as exc:
        # The type only: an exception's message could carry a path.
        print(f"{GOLD}Nothing was stopped: the reading failed ({type(exc).__name__}).{RESET}", file=sys.stderr)
        return 1

    if not verdict.stoppable:
        print(
            f"{RED}✗ {verdict.label or token}: {capacity_stop.refusal_sentence(verdict.refusal)}{RESET}",
            file=sys.stderr,
        )
        return 1

    count = len(verdict.members) or 1
    print(f"{BOLD}{'Force stop' if force else 'Stop'} {verdict.label}{RESET}  {DIM}({token}){RESET}")
    print(f"  Why:   {_cap_leftover_why(verdict)}")
    print(f"  Size:  {capacity.fmt_size(verdict.footprint)} in {count} process{'es' if count != 1 else ''}")
    if force:
        print(f"  {GOLD}Force stop ends it and its children at once. Unsaved work in them is lost.{RESET}")
    else:
        print(f"  {DIM}Stop asks it to quit and forces nothing; its children are left to it.{RESET}")

    if not yes:
        terminal = (is_terminal or _capacity_stdin_is_terminal)()
        if not terminal:
            print(
                f"{GOLD}Nothing was stopped: there is no terminal to ask on. "
                f"Run it again with --yes to {'force stop' if force else 'stop'} it without asking.{RESET}",
                file=sys.stderr,
            )
            return 1
        try:
            answer = (ask or _capacity_ask)(f"{'Force stop' if force else 'Stop'} it? [y/N] ")
        except (EOFError, KeyboardInterrupt):
            answer = ""
        if str(answer or "").strip().lower() not in {"y", "yes"}:
            print("Nothing was stopped.")
            return 1

    if force:
        result = capacity_stop.force_stop(pid, start_us, judge=engine.judge, identity=engine.identity, killer=killer)
    else:
        result = capacity_stop.stop(pid, start_us, judge=engine.judge, identity=engine.identity, killer=killer)

    label = result.label or verdict.label or token
    if result.outcome == capacity_stop.OUTCOME_REFUSED:
        print(f"{RED}✗ {label}: {capacity_stop.refusal_sentence(result.refusal)}{RESET}", file=sys.stderr)
        return 1
    if result.outcome != capacity_stop.OUTCOME_SENT:
        print(f"{GOLD}{label}: {result.message}{RESET}", file=sys.stderr)
        return 1
    extra = f" ({len(result.signalled)} signalled, {len(result.skipped)} already gone)" if force and result.skipped else ""
    print(f"{GREEN}✓ {label}: {result.message}{extra}{RESET}")
    try:
        (waker or _capacity_default_waker)()
    except Exception:
        pass  # best effort: the panel redraws on its own next pass
    return 0


def _capacity_end_matches(room: Any, wanted: str) -> list[Any]:
    """The session lines *wanted* names, as `bswap capacity sessions` prints them: a name
    (or, for a row with none, its place) given whole, else a name that ends with the
    printed ellipsis matches each row whose name starts with the part before it. That
    table cuts a name over 28 characters to 27 and an ellipsis (review C3), so a name copied
    from it must still find its session; a cut name that fits several is refused by the
    caller, never guessed."""
    def shown(line: Any) -> str:
        return str(getattr(line, "name", "") or getattr(line, "place", "") or "")

    exact = [line for line in room.sessions if shown(line) == wanted]
    if exact or not wanted.endswith("…") or len(wanted) < 2:
        return exact
    head = wanted[:-1]
    return [line for line in room.sessions if shown(line).startswith(head) and len(shown(line)) > len(head)]


def _capacity_end_candidates(room: Any) -> list[str]:
    """The sessions `bswap capacity end` would take, one line each: name and idle time."""
    from . import control

    if room is None:
        return []
    return [f"  {line.name}  ({control.state_cell(line, at=room.built_at)})"
            for line in room.sessions if line.can_end]


def _cmd_capacity_end(
    args: list[str],
    *,
    read_sessions: Callable[[], Any] | None = None,
    table: Any = None,
    killer: Callable[[int, int], None] | None = None,
    ask: Callable[[str], str] | None = None,
    is_terminal: Callable[[], bool] | None = None,
    waker: Callable[[], Any] | None = None,
    now: Callable[[], float] | None = None,
) -> int:
    """``bswap capacity end <name>`` (SPEC-CAPACITY 15.6): end one idle session.

    The name is one listed session's, as `bswap capacity sessions` prints it (a name cut
    there with an ellipsis matches by the part before it). None or several: refused, and the
    sessions that can be ended are listed. One that may not be ended (working, waiting, idle
    under 15 minutes...) is refused with the reason. Otherwise the command prints the sheet's
    words, asks ``[y/N]`` on a terminal (there is no ``--yes``: without a terminal nothing is
    ended), reads the registry and the process table again, and :func:`session_end.end`
    sends one SIGTERM only if it is still the same idle session. Exit 0 only when sent.

    The keyword arguments are seams for tests: ``read_sessions`` (the fleet's rows),
    ``table`` (the process table), ``killer`` (``None`` lets :mod:`session_end` choose,
    which signals nothing under ``CC_USAGE_WIDGET_NO_REVEAL``), ``ask``, ``is_terminal``,
    ``waker`` (the panel's ``accounts`` and ``capacity`` wake) and ``now`` (the clock)."""
    from . import capacity, control, session_end

    names: list[str] = []
    for arg in args:
        if arg in {"-h", "--help", "help"}:
            _capacity_help()
            return 0
        if arg in {"--yes", "-y"}:
            print(f"{RED}`bswap capacity end` has no --yes: it always asks, on a terminal.{RESET}", file=sys.stderr)
            return 2
        if arg.startswith("-"):
            print(f"{RED}Unknown option for `bswap capacity end`: {arg!r}. "
                  f"Usage: bswap capacity end <name>{RESET}", file=sys.stderr)
            return 2
        names.append(arg)
    if len(names) != 1:
        print(f"{RED}`bswap capacity end` takes one session name, as `bswap capacity sessions` prints it.{RESET}",
              file=sys.stderr)
        return 2
    wanted = names[0]
    reader = read_sessions if read_sessions is not None else _capacity_live_fleet_rows
    if read_sessions is None and not _capacity_live_reads_allowed():
        print(f"{GOLD}Nothing was ended: sessions are not read under CC_USAGE_WIDGET_NO_REVEAL.{RESET}",
              file=sys.stderr)
        return 1
    clock = now or _now_ts
    settings = _capacity_settings()
    try:
        rows = tuple(reader())
        snap, _host = _capacity_sample(rows, settings, quick=True)
        room = _capacity_control_room(snap, rows, settings, now=float(clock()), spend=None)
    except Exception as exc:
        print(f"{GOLD}Nothing was ended: the reading failed ({type(exc).__name__}).{RESET}", file=sys.stderr)
        return 1
    matches = _capacity_end_matches(room, wanted)
    if len(matches) != 1:
        many = f"{len(matches)} sessions are named {wanted!r}" if matches else f"No live session is named {wanted!r}"
        print(f"{RED}✗ {many}, so nothing was ended.{RESET}", file=sys.stderr)
        candidates = _capacity_end_candidates(room)
        if candidates:
            print("Sessions that can be ended:", file=sys.stderr)
            for text in candidates:
                print(text, file=sys.stderr)
        elif any(line.end_note == control.END_NOTES["process"] for line in room.sessions):
            print("No session can be ended now: the processes of the idle sessions could not be read.", file=sys.stderr)
        else:
            print("No session can be ended now: none has been idle for 15 minutes or more.", file=sys.stderr)
        return 1
    line = matches[0]
    if not line.can_end:
        print(f"{RED}✗ {line.name} cannot be ended from here: {line.end_note or 'not read'}.{RESET}", file=sys.stderr)
        return 1
    title, body, _button = session_end.sheet(line, at=room.built_at)
    print(f"{BOLD}{title}{RESET}")
    for part in body.split("\n\n"):
        print(f"  {part}")
    terminal = (is_terminal or _capacity_stdin_is_terminal)()
    if not terminal:
        print(f"{GOLD}Nothing was ended: there is no terminal to ask on, and ending a session always asks.{RESET}",
              file=sys.stderr)
        return 1
    try:
        answer = (ask or _capacity_ask)("End it? [y/N] ")
    except (EOFError, KeyboardInterrupt):
        answer = ""
    if str(answer or "").strip().lower() not in {"y", "yes"}:
        print("Nothing was ended.")
        return 1
    try:
        fresh = tuple(reader())
        live = table if table is not None else capacity.default_table()
    except Exception:
        fresh, live = None, None
    result = session_end.end(line.pid, line.start_us, sessions=fresh, table=live, killer=killer,
                             now=float(clock()))
    if result.outcome == session_end.OUTCOME_REFUSED:
        print(f"{RED}✗ {line.name}: {result.message}{RESET}", file=sys.stderr)
        return 1
    if result.outcome != session_end.OUTCOME_SENT:
        print(f"{GOLD}{line.name}: {result.message}{RESET}", file=sys.stderr)
        return 1
    print(f"{GREEN}✓ {line.name}: {result.message}{RESET}")
    try:
        (waker or (lambda: _notify_panel_wake(("accounts", "capacity"))))()
    except Exception:
        pass  # best effort: the panel redraws on its own next pass
    return 0


# ---------------------------------------------------------------------------
# Room (SPEC-CAPACITY.md section 16.1): `bswap room`, the panel's answer for agents, read from
# the file the panel writes after each Capacity pass. It never runs a pass of its own: an agent
# that asks every few seconds must not walk the process table each time.
# ---------------------------------------------------------------------------

ROOM_EXIT: Mapping[str, int] = {"yes": 0, "tight": 2, "no": 3, "unknown": 4}
"""``bswap room``'s exit status by the machine half of the answer (SPEC 16.1)."""
ROOM_USAGE_EXIT = 1
"""A usage error: not 2, which here means ``tight``."""
ROOM_REREAD_S = 5.0
"""``--wait`` re-reads the file this often (SPEC 16.1)."""
ROOM_WAIT_CAP_S = 3600.0
_ROOM_USAGE = "Usage: bswap room [--json] [--wait SECONDS] [--max-age SECONDS] [--for session|heavy|fanout:N]"


def _room_help() -> None:
    print(
        f"{BOLD}Usage:{RESET} {ORANGE}bswap room [--json] [--wait SECONDS] [--max-age SECONDS] [--for SCOPE]{RESET}\n"
        "  Whether this Mac has room for one more agent, as the usage bar last answered it.\n"
        "  Reads the panel's answer file; never measures the Mac itself.\n"
        "  --wait S      while the machine says no, read again every 5 s, for at most S seconds\n"
        "  --max-age S   an answer older than S seconds (default 60) is unknown\n"
        "  --for SCOPE   session (the default answer), heavy (no while a heavy check waits for a lane)\n"
        "                or fanout:N (N from 1 to 64: yes when N more fit, tight when at least one does)\n"
        "  Exit status (the machine half): 0 yes, 2 tight, 3 no, 4 unknown; 1 a usage error."
    )


def _room_seconds(value: str, low: float, high: float) -> float | None:
    try:
        number = float(value)
    except ValueError:
        return None
    return number if math.isfinite(number) and low <= number <= high else None


def _cmd_room(
    args: list[str],
    *,
    path: str | None = None,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
    clock: Callable[[], float] = time.time,
) -> int:
    """``bswap room [--json] [--wait SECONDS] [--max-age SECONDS]`` (SPEC-CAPACITY 16.1).

    The keyword arguments are seams: *path* the answer file (default the panel's), *sleep*,
    *monotonic* and *clock* the waits and the age, so a test runs a 90 s wait in no time."""
    from . import room as room_mod

    as_json = False
    wait = 0.0
    max_age = room_mod.MAX_AGE_SECONDS
    scope: str | None = None
    i = 0
    while i < len(args):
        arg = args[i]
        if arg in {"-h", "--help", "help"}:
            _room_help()
            return 0
        if arg in {"--json", "-j"}:
            as_json = True
        elif arg.split("=", 1)[0] == "--for":
            if "=" in arg:
                value = arg.split("=", 1)[1]
            else:
                value = args[i + 1] if i + 1 < len(args) else ""
                i += 1
            try:
                room_mod.parse_scope(value)
            except ValueError:
                print(f"{RED}`--for` takes session, heavy or fanout:N with N from 1 to {room_mod.FANOUT_MAX}, "
                      f"not {value!r}. {_ROOM_USAGE}{RESET}", file=sys.stderr)
                return ROOM_USAGE_EXIT
            scope = value
        elif arg.split("=", 1)[0] in {"--wait", "--max-age"}:
            flag = arg.split("=", 1)[0]
            if "=" in arg:
                value = arg.split("=", 1)[1]
            else:
                value = args[i + 1] if i + 1 < len(args) else ""
                i += 1
            if flag == "--wait":
                parsed = _room_seconds(value, 0.0, ROOM_WAIT_CAP_S)
            else:
                parsed = _room_seconds(value, 1.0, 86400.0)
            if parsed is None:
                bounds = f"0 to {ROOM_WAIT_CAP_S:.0f}" if flag == "--wait" else "1 to 86400"
                print(f"{RED}`{flag}` takes a number of seconds from {bounds}, not {value!r}. {_ROOM_USAGE}{RESET}",
                      file=sys.stderr)
                return ROOM_USAGE_EXIT
            if flag == "--wait":
                wait = parsed
            else:
                max_age = parsed
        else:
            print(f"{RED}Unknown option for `bswap room`: {arg!r}. {_ROOM_USAGE}{RESET}", file=sys.stderr)
            return ROOM_USAGE_EXIT
        i += 1

    def read() -> dict[str, Any] | None:
        found = room_mod.read_room(path, max_age=max_age, now=clock())
        # The scoped answer (SPEC 18.3): its machine half is what --wait waits on and what the
        # exit status follows. Without --for the answer is read exactly as before.
        return found if scope is None else room_mod.answer_for(found, scope)

    def machine_of(doc: dict[str, Any] | None) -> str:
        return "unknown" if doc is None else str(doc.get("machine") or "unknown")

    doc = read()
    if wait > 0 and machine_of(doc) == "no":
        deadline = monotonic() + wait
        while machine_of(doc) == "no":
            left = deadline - monotonic()
            if left <= 0:
                break
            sleep(min(ROOM_REREAD_S, left))
            doc = read()
    status = ROOM_EXIT.get(machine_of(doc), ROOM_EXIT["unknown"])
    if as_json:
        print(json.dumps(doc if doc is not None else {"schema": room_mod.ROOM_SCHEMA, "machine": "unknown",
                                                      "verdict": "unknown"}, indent=2))
        return status
    if scope is not None and doc is not None and "written_at" not in doc:
        # A scoped unknown carries no answer: the words are the unknown answer's own.
        lines = room_mod.room_words(None, now=clock())
    else:
        lines = room_mod.room_words(doc, now=clock())
    if scope is not None:
        lines.insert(1, room_mod.scope_words(scope))
    for line in lines:
        print(line)
    return status


# ---------------------------------------------------------------------------
# Apps (SPEC-CAPACITY.md section 16.3): `bswap apps`, `bswap apps quit|restart <name>`. The
# words and the rules are :mod:`apps`'s: what is printed names an app by its own name, never a
# path. A quit is polite (the app may ask to save); a restart opens the app again only once it
# has quit. Both always ask, on a terminal: there is no --yes.
# ---------------------------------------------------------------------------


def _apps_help() -> None:
    print(f"{BOLD}bswap apps{RESET} [--json]  The apps holding the most memory, and whether Quit and Restart are offered")
    print(f"{BOLD}bswap apps quit <name>{RESET}     Ask one app to quit, as its own Quit does, after saying what stops and asking")
    print(f"{BOLD}bswap apps restart <name>{RESET}  Quit it, wait up to a minute for it to quit, then open it again")
    print(f"  {DIM}<name> is the app's name as `bswap apps` prints it. Asks [y/N] on a terminal; there is no --yes.{RESET}")


def _apps_live_reads() -> tuple[Any, Any, Any, Any]:
    """``(capacity reading, running apps, (hosts, parent_of), process table)`` read now,
    read-only, with one process table for the listing, the hosts and each app's own figure."""
    from . import apps, capacity

    rows = _capacity_live_fleet_rows()
    snap, _host = _capacity_sample(rows, _capacity_settings(), quick=True)
    table = capacity.default_table()
    return (snap, apps.list_running_apps(table=table), (apps.session_hosts(table, rows), apps.table_parent_of(table)),
            table)


def _apps_fresh_hosts(table: Any) -> Any:
    """The session hosts read now, right before a quit or restart is sent: the fleet rows and
    the process table, nothing more (no Capacity sample and no second app listing between the
    person's yes and the send). *table* is the one the list was read with; a live table reads
    the kernel at each call, so it is fresh. ``None``: open the live one."""
    from . import apps, capacity

    return apps.session_hosts(table if table is not None else capacity.default_table(), _capacity_live_fleet_rows())


def _apps_row_words(offer: Any) -> str:
    if offer.can_quit:
        return "Quit, Restart"
    return f"not offered: {offer.note}" if offer.note else "not offered"


def _cmd_apps(
    args: list[str],
    *,
    reads: Callable[[], tuple[Any, Any, Any]] | None = None,
    running: Callable[[], Any] | None = None,
    hosts: Callable[[], Any] | None = None,
    terminator: Callable[[Any], bool] | None = None,
    opener: Callable[[str], bool] | None = None,
    waiter: Callable[[Any, float], bool] | None = None,
    ask: Callable[[str], str] | None = None,
    is_terminal: Callable[[], bool] | None = None,
    waker: Callable[[], Any] | None = None,
) -> int:
    """``bswap apps [--json]`` and ``bswap apps quit|restart <name>`` (SPEC-CAPACITY 16.3).

    The list prints every group of 1 GiB or more with its memory, its process count, and
    whether Quit and Restart are offered and why not. The actions take one app's name as the
    list prints it, refuse one that is not offered with the reason, print the sheet's words,
    ask ``[y/N]`` on a terminal (no terminal: nothing is sent), list the running apps again
    and act only on the same app. Exit 0 only when sent.

    Two offers may share a title (the container VM's row and Docker Desktop's own row are
    both "Docker Desktop"): the one that allows the verb asked is acted on, and the name is
    refused as shared only when more than one does.

    Seams for tests: ``reads`` (the reading, the running apps, the hosts, and optionally the
    process table they were read with, at once),
    ``running`` and ``hosts`` (the fresh reads at the moment of acting), ``terminator``,
    ``opener`` and ``waiter`` (``None`` lets :mod:`apps` choose: nothing is sent or opened
    under ``CC_USAGE_WIDGET_NO_REVEAL``), ``ask``, ``is_terminal`` and ``waker``."""
    from . import apps, capacity

    verb = ""
    want_json = False
    words: list[str] = []
    for arg in args:
        if arg in {"-h", "--help", "help"}:
            _apps_help()
            return 0
        if arg in {"--yes", "-y"}:
            print(f"{RED}`bswap apps` has no --yes: Quit and Restart always ask, on a terminal.{RESET}", file=sys.stderr)
            return 2
        if arg == "--json":
            want_json = True
            continue
        if arg.startswith("-"):
            print(f"{RED}Unknown option for `bswap apps`: {arg!r}. Usage: bswap apps [quit|restart <name>]{RESET}",
                  file=sys.stderr)
            return 2
        if not verb and not words and arg.lower() in {"quit", "restart"}:
            verb = arg.lower()
            continue
        words.append(arg)
    if not verb and words:
        print(f"{RED}Unknown `bswap apps` command: {words[0]!r}. Usage: bswap apps [quit|restart <name>]{RESET}",
              file=sys.stderr)
        return 2
    if verb and (not words or want_json):
        print(f"{RED}`bswap apps {verb}` takes one app's name, as `bswap apps` prints it.{RESET}", file=sys.stderr)
        return 2
    if reads is None and not _capacity_live_reads_allowed():
        print(f"{GOLD}Nothing was read: apps are not listed under CC_USAGE_WIDGET_NO_REVEAL.{RESET}", file=sys.stderr)
        return 1
    try:
        got = tuple((reads or _apps_live_reads)())
        snap, listed, (host_pids, parent_of) = got[:3]
        table = got[3] if len(got) > 3 else None
        offers = apps.offers(snap, host_pids, listed, parent_of=parent_of, table=table)
    except Exception as exc:
        print(f"{GOLD}Nothing was read: the reading failed ({type(exc).__name__}).{RESET}", file=sys.stderr)
        return 1
    if not verb:
        if want_json:
            print(json.dumps({"schema": "bswap.apps/1", "apps": [
                {"key": o.key, "name": o.title, "footprint": o.footprint, "procs": o.procs,
                 "can_quit": o.can_quit, "can_restart": o.can_restart, "note": o.note,
                 "figure_note": str(getattr(o, "figure_note", "") or "")} for o in offers]}, indent=2))
            return 0
        if not bool(getattr(snap, "ok", False)):
            print(f"{GOLD}The memory reading failed, so no app is listed.{RESET}")
            return 1
        if listed is None:
            print(f"{GOLD}The running apps could not be listed, so none is offered.{RESET}")
        if not offers:
            print("No app holds 1 GB or more.")
            return 0
        print(f"{BOLD}Apps holding the most memory{RESET}")
        for offer in offers:
            size = "—" if offer.footprint is None else capacity.fmt_size(offer.footprint)
            procs = f"{offer.procs} process{'' if offer.procs == 1 else 'es'}"
            print(f"  {offer.title:<24} {size:>8}  {procs:<14} {_apps_row_words(offer)}")
            figure_note = str(getattr(offer, "figure_note", "") or "")
            if figure_note:
                print(f"  {'':<24} {DIM}{figure_note}{RESET}")
        return 0
    wanted = " ".join(words)
    matches = [o for o in offers if o.title == wanted] or [o for o in offers if o.title.casefold() == wanted.casefold()]
    if len(matches) > 1:
        able = [o for o in matches if (o.can_restart if verb == "restart" else o.can_quit)]
        if len(able) == 1:
            matches = able
    if len(matches) != 1:
        many = f"{len(matches)} apps are named {wanted!r}" if matches else f"No listed app is named {wanted!r}"
        print(f"{RED}✗ {many}, so nothing was sent.{RESET}", file=sys.stderr)
        offered = [o.title for o in offers if o.can_quit]
        if offered:
            print("Apps that can be quit or restarted: " + ", ".join(offered), file=sys.stderr)
        return 1
    offer = matches[0]
    allowed = offer.can_restart if verb == "restart" else offer.can_quit
    if not allowed:
        print(f"{RED}✗ {offer.title} is not offered: {offer.note or 'not read'}{RESET}", file=sys.stderr)
        return 1
    title, body, _button = apps.sheet(offer, verb)
    print(f"{BOLD}{title}{RESET}")
    for part in body.split("\n\n"):
        print(f"  {part}")
    if not (is_terminal or _capacity_stdin_is_terminal)():
        print(f"{GOLD}Nothing was sent: there is no terminal to ask on, and {verb} always asks.{RESET}",
              file=sys.stderr)
        return 1
    try:
        answer = (ask or _capacity_ask)(f"{verb.capitalize()} it? [y/N] ")
    except (EOFError, KeyboardInterrupt):
        answer = ""
    if str(answer or "").strip().lower() not in {"y", "yes"}:
        print("Nothing was sent.")
        return 1
    fresh_running = running or (lambda: apps.list_running_apps(table=table))
    fresh_hosts = hosts or (lambda: _apps_fresh_hosts(table))
    if verb == "restart":
        print(f"{DIM}Waiting up to a minute for {offer.title} to quit…{RESET}")
        result = apps.restart(offer.identity, running_apps=fresh_running, terminator=terminator, opener=opener,
                              waiter=waiter, hosts=fresh_hosts)
    else:
        result = apps.quit(offer.identity, running_apps=fresh_running, terminator=terminator, hosts=fresh_hosts)
    if result.outcome == apps.OUTCOME_REFUSED:
        print(f"{RED}✗ {offer.title}: {result.message}{RESET}", file=sys.stderr)
        return 1
    if result.outcome != apps.OUTCOME_SENT:
        print(f"{GOLD}{offer.title}: {result.message}{RESET}", file=sys.stderr)
        return 1
    print(f"{GREEN}✓ {offer.title}: {result.message}{RESET}")
    try:
        (waker or (lambda: _notify_panel_wake(("capacity",))))()
    except Exception:
        pass  # best effort: the panel redraws on its own next pass
    return 0


# ---------------------------------------------------------------------------
# Worktrees (SPEC-CAPACITY.md section 14): `bswap worktrees`, `why`, `trash`, and the doctor's
# line. Everything here goes through the engine's public names (:mod:`worktrees`) and the
# move's (:mod:`worktrees_trash`). What is printed names a worktree by its repository's folder
# name, its own folder name and its token: never a path, a branch name or a file name (14.2).
# A full read took 242 s on a busy Mac (probe of 4 Dec 2026), so a plain run reads for a
# bounded time and says plainly when it stopped early.
# ---------------------------------------------------------------------------

_WORKTREES_SCHEMA = "bswap.worktrees/1"

_WORKTREES_WAIT_S: float = 20.0
"""How long ``bswap worktrees`` reads by default before it prints what it has."""

_WORKTREES_ALL_CAP_S: float = 3600.0
"""``--all`` reads to the end; this backstop only ends a read that never finishes."""

_WORKTREES_PROGRESS_S: float = 5.0
"""``--all`` writes a progress line on stderr this often."""

_WORKTREES_SUBCOMMANDS: tuple[str, ...] = ("why", "trash")

_WORKTREES_JSON_KEYS: tuple[str, ...] = (
    "schema",
    "ok",
    "read_at",
    "partial",
    "repos",
    "repos_holding",
    "sources",
    "total",
    "counts",
    "rows",
    "notes",
    "sizes_left",
    "moving",
)
"""The top-level keys of ``bswap worktrees --json`` (schema ``bswap.worktrees/1``), in order.
Wave 3 (SPEC 15.4, 15.5) added ``sizes_left`` and ``moving`` at the end and changed none."""

_WORKTREES_ROW_KEYS: tuple[str, ...] = (
    "token",
    "repo",
    "name",
    "maker",
    "state",
    "evidence",
    "age_seconds",
    "size_min",
    "size_partial",
    "offered",
    "refusal",
    "tier",
    "on_branch",
    "local_count",
)
"""The keys of one row of ``bswap worktrees --json``. No path and no branch name: a row is the
repository's folder name, the worktree's own folder name and its token. Wave 3 added ``tier``,
``on_branch`` and ``local_count``; the names of ignored files (``local_names``) are never here:
they reach one folder's ``why`` and the question of ``trash`` only (SPEC 15.2)."""

_WORKTREES_TIER_WORDS: dict[str, str] = {
    "safe": "Safe: made by Claude Code, clean, its commits on a branch that stays, only caches ignored",
    "yours": "Yours: made by you or another tool, otherwise as safe",
    "local": "Holds ignored files that are not caches",
    "work": "Holds work only that folder has (one folder at a time)",
}
"""The groups of SPEC 15.2, in the order of ``worktrees.WORKTREE_TIERS``."""

_WORKTREES_GROUP_TIERS: tuple[str, ...] = ("safe", "yours", "local")
"""What ``trash --tier`` may move: never ``work`` (SPEC 15.4)."""

_WORKTREES_AT_RISK: tuple[str, ...] = ("only_here", "changes", "unmerged")
"""What could be lost, in the order the view leads with (SPEC 14.8)."""

_WORKTREES_STATE_WORDS: dict[str, str] = {
    "in_use": "in use",
    "leased": "kept by the app",
    "locked": "locked",
    "recent": "changed in the last 2 hours",
    "changes": "uncommitted changes",
    "only_here": "commits only this folder holds",
    "unmerged": "commits not in main",
    "merged": "merged, kept",
    "gone": "folder gone",
    "unknown": "could not be read",
}

_WORKTREES_MAKER_WORDS: dict[str, str] = {
    "claude_code": "Claude Code",
    "codex": "Codex",
    "app": "the app",
    "unknown": "you, or unknown",
}
"""Who made it, as SPEC 14.3 words it; never guessed."""

_WORKTREES_SOURCE_WORDS: dict[str, str] = {
    "sessions": "live sessions' folders",
    "processes": "your processes' folders",
    "codex": "Codex's worktree folder",
    "root": "the worktree_root folder",
    "app": "the desktop app's list",
}

_WORKTREES_RULE_WORDS: dict[str, str] = {
    "registered": "a registered worktree, not the main checkout: a real folder whose .git points back to its own record",
    "maker": "made by Claude Code (it sits in the repository's .claude/worktrees folder)",
    "unlocked": "not locked, and not kept by the app for a session",
    "status_clean": "git status is clean: no uncommitted or untracked file",
    "merged": "its commit is already in the default branch (as of the last fetch)",
    "ignored_caches": "every ignored file is a cache that can be rebuilt (node_modules, .next and the like)",
    "not_nested": "nothing else lives inside it: no other worktree, repository or mounted disk",
    "no_process": "no process of yours works inside it",
    "untouched": "nothing in it, or in git's record of it, changed in the last 2 hours",
    "same_volume": "it is on the same disk as the Trash it would go to",
}
"""One line per rule of SPEC 14.4, in the order of ``worktrees.TRASH_RULES``."""

_WORKTREES_OUTCOME_WORDS: dict[Any, str] = {True: "held", False: "did not hold", None: "could not be read"}

_WORKTREES_TOKEN_HINT = "Take the token from `bswap worktrees` (it reads wt: and ten letters or digits)."

_WORKTREES_NO_REVEAL_NOTE = "worktrees are not read under CC_USAGE_WIDGET_NO_REVEAL"

_WORKTREES_COSTS: tuple[str, ...] = (
    "Its branch stays reserved: git still lists this worktree, so that branch cannot be checked out "
    "anywhere else until git's record of it is pruned.",
    "Putting it back works only until something prunes that record (git worktree prune, or a tool "
    "that runs it); after that the folder would no longer be a worktree.",
)
"""The two costs of a move, in plain words (SPEC 14.5)."""

_WORKTREES_NOTHING_DELETED = (
    "Nothing is deleted: the folder goes to the Trash, and git's record and the branch are left alone."
)


def _worktrees_settings() -> dict[str, Any]:
    """The settings, with the two worktree keys read by name and their defaults when absent."""
    cfg = _capacity_settings()
    cfg.setdefault("worktrees_enabled", True)
    cfg.setdefault("worktree_root", "")
    return cfg


def _worktrees_root(settings: Mapping[str, Any]) -> str:
    """``worktree_root`` as an absolute folder, or empty, by the setting's own rule
    (:func:`contracts.normalize_worktree_root`): a second, hand-written copy of that rule
    would drift from it, and a value the settings store refuses must not be walked here."""
    from .contracts import normalize_worktree_root

    return normalize_worktree_root(settings.get("worktree_root", ""))


def _worktrees_engine() -> Any:
    """The real engine, discovered over the live sources: the fleet rows' session folders, the
    folder of every process of the user, ``~/.codex/worktrees`` and ``worktree_root``.

    ``None`` under ``CC_USAGE_WIDGET_NO_REVEAL``: a test never reads this Mac's repositories.
    The flag ``BELKINS_TEST_CAPACITY`` does not open this gate (a full read takes minutes)."""
    from . import procs, worktrees

    if os.environ.get("CC_USAGE_WIDGET_NO_REVEAL") == "1":
        return None
    settings = _worktrees_settings()
    table = procs.default_table()
    session_dirs = _worktrees_session_dirs()
    process_dirs: list[str | None] = []
    if table is not None:
        try:
            for pid in table.pids():
                process_dirs.append(table.cwd(pid))
        except Exception:
            pass  # a table that fails mid-read leaves the folders found so far
    engine = worktrees.WorktreeEngine(table=table, root=_worktrees_root(settings))
    engine.discover(session_dirs, process_dirs)
    _worktrees_load_sizes(engine)
    return engine


def _worktrees_load_sizes(engine: Any, home: Path | None = None) -> bool:
    """Give *engine* the sizes the panel measured (``worktree_sizes.json`` in the data home, the
    file the panel's job keeps), read only: a run starts from what is known instead of walking
    every worktree's whole tree again. A missing or broken file is sizes not walked yet; this
    writes nothing and prints nothing. Returns whether the file was read."""
    from .worktrees_job import SIZES_FILE, load_sizes

    try:
        return load_sizes(engine, str((home or _data_home()) / SIZES_FILE))
    except Exception:
        return False  # a size not read is a dash, never a failed command


def _worktrees_session_dirs() -> list[tuple[str | None, float | None]]:
    """The live sessions, read now: each one's working folder WITH its start (the fleet row's
    ``started_at``), because SPEC 17.6 keeps a worktree made after a live session of its
    repository started, and a folder alone would be a session of unknown start."""
    return [(getattr(row, "cwd", None), getattr(row, "started_at", None)) for row in _capacity_fleet_rows()]


def _worktrees_open(engine_factory: Callable[[], Any] | None) -> tuple[Any, str]:
    """``(engine, note)``: the engine, or ``None`` and the reason in plain words. Never raises:
    an exception's text could carry a path, so only its type is kept."""
    try:
        engine = (engine_factory or _worktrees_engine)()
    except Exception as exc:
        return None, f"the worktrees could not be searched ({type(exc).__name__})"
    if engine is None:
        return None, _WORKTREES_NO_REVEAL_NOTE
    return engine, ""


def _worktrees_unread(snap: Any) -> int:
    from . import worktrees

    return sum(1 for item in getattr(snap, "items", ()) if item.evidence == worktrees.EVIDENCE_NOT_READ)


def _worktrees_read(
    engine: Any,
    wait: float | None,
    *,
    progress: Callable[[str], None] | None = None,
    monotonic: Callable[[], float] = time.monotonic,
    size_tier: str | None = None,
) -> tuple[Any, float]:
    """Read in the engine's own slices until the read is complete or *wait* seconds pass
    (``None``: to the end). Returns ``(the last snapshot, seconds spent)``. Each slice is at
    most the engine's slice (2 s), so a run stops close to *wait*; a slice that a short wait
    cuts leaves its rows ``not read yet``, never guessed.

    Once the states are read, sizes are walked (SPEC 15.5), never past the read's wait: up to
    *wait* from the start, or, with no wait, for :data:`_WORKTREES_WAIT_S` more. A whole-tree
    walk of every worktree runs at about 4,000 entries a second and could hold a question
    for minutes. With *size_tier* only that group's rows are walked: the rows a move is about
    to list. A row still unsized is drawn with a dash, and its group's figure says at least."""
    from . import worktrees

    start = monotonic()
    limit = _WORKTREES_ALL_CAP_S if wait is None else max(0.0, float(wait))
    last_note = start
    while True:
        spent = monotonic() - start
        budget = min(worktrees.SLICE_SECONDS, max(0.0, limit - spent))
        snap = engine.read_slice(budget)
        spent = monotonic() - start
        if not getattr(snap, "ok", False) or spent >= limit:
            return snap, spent
        if not getattr(snap, "partial", False):
            break
        if progress is not None and monotonic() - last_note >= _WORKTREES_PROGRESS_S:
            last_note = monotonic()
            total = len(getattr(snap, "items", ()))
            progress(f"worktrees: {total - _worktrees_unread(snap)} of {total} read, {spent:.0f} s so far")
    walk = getattr(engine, "walk_sizes", None)
    if walk is None:
        return snap, spent
    size_end = limit if wait is not None else min(limit, spent + _WORKTREES_WAIT_S)
    if size_tier is None:
        tokens = None
        left = int(getattr(snap, "sizes_left", 0) or 0)
    else:
        tokens = tuple(str(w.token) for w in getattr(snap, "items", ()) if getattr(w, "tier", "") == size_tier)
        left = len(tokens)  # walk_sizes says how many of them are still due
    walked = False
    while left > 0:
        spent = monotonic() - start
        if spent >= size_end:
            break
        step = min(worktrees.SIZE_STEP_SECONDS, size_end - spent)
        left = int(walk(step) if tokens is None else walk(step, tokens=tokens))
        walked = True
    if walked:
        # One more slice puts the walked sizes on the rows; cached rows cost a stat each. Its
        # budget is the states' (a row whose key moved meanwhile is read, not left partial).
        # Always a real slice: one with no budget reads nothing and calls a complete read partial
        # (the re-read of 5 Dec 2026); a slice is bounded, so this costs at most its 2 s.
        snap = engine.read_slice(worktrees.SLICE_SECONDS)
        spent = monotonic() - start
    return snap, spent


def _wt_age(seconds: float | None) -> str:
    """``34 min``, ``5 h``, ``12 d``; a dash when the age could not be read (never a zero)."""
    if seconds is None:
        return "—"
    value = max(0.0, float(seconds))
    if value < 3600:
        return f"{int(value // 60)} min"
    if value < 48 * 3600:
        return f"{int(value // 3600)} h"
    return f"{int(value // 86400)} d"


def _wt_oldest(items: Iterable[Any]) -> float | None:
    ages = [float(i.age_seconds) for i in items if i.age_seconds is not None]
    return max(ages) if ages else None


def _wt_size_words(items: Iterable[Any]) -> str:
    """SPEC 14.7's words for the offered folders: ``at least X in these folders, released when
    you empty the Trash, possibly less``; ``(partial)`` when a walk or a size did not finish."""
    from . import capacity

    items = list(items)
    known = [int(i.size_min) for i in items if i.size_min is not None]
    if not known:
        return "size not read"
    partial = any(i.size_partial for i in items) or len(known) < len(items)
    text = f"at least {capacity.fmt_size(sum(known))} in these folders, released when you empty the Trash, possibly less"
    return text + (" (partial)" if partial else "")


def _wt_group_size(rows: list[Any]) -> str:
    """A group's figure (SPEC 15.5): the sum of its sized rows, ``at least`` always, and
    ``(partial)`` while a row in it is unsized or its walk is under way; a dash when none is."""
    from . import capacity

    known = [int(i.size_min) for i in rows if i.size_min is not None]
    if not known:
        return "size: —"
    partial = len(known) < len(rows) or any(i.size_partial for i in rows)
    return f"at least {capacity.fmt_size(sum(known))}{' (partial)' if partial else ''}"


def _wt_row_json(item: Any) -> dict[str, Any]:
    row = {
        "token": str(item.token),
        "repo": str(item.repo),
        "name": str(item.name),
        "maker": str(item.maker),
        "state": str(item.state),
        "evidence": str(item.evidence),
        "age_seconds": None if item.age_seconds is None else round(float(item.age_seconds), 1),
        "size_min": None if item.size_min is None else int(item.size_min),
        "size_partial": bool(item.size_partial),
        "offered": bool(item.offered),
        "refusal": str(item.refusal or ""),
    }
    row["tier"] = str(getattr(item, "tier", "") or "")
    on_branch = getattr(item, "on_branch", None)
    row["on_branch"] = None if on_branch is None else bool(on_branch)
    row["local_count"] = int(getattr(item, "local_count", 0) or 0)
    return {key: row[key] for key in _WORKTREES_ROW_KEYS}


def _worktrees_payload(snap: Any, notes: Iterable[str]) -> dict[str, Any]:
    from . import worktrees

    ok = bool(getattr(snap, "ok", False)) if snap is not None else False
    items = tuple(getattr(snap, "items", ()) or ()) if ok else ()
    payload = {
        "schema": _WORKTREES_SCHEMA,
        "ok": ok,
        "read_at": float(getattr(snap, "read_at", 0.0) or 0.0) if snap is not None else None,
        "partial": bool(getattr(snap, "partial", False)) if ok else None,
        "repos": int(snap.repos) if ok else None,
        "repos_holding": int(getattr(snap, "repos_holding", 0) or 0) if ok else None,
        "sources": [str(s) for s in snap.sources] if ok else [],
        "total": len(items) if ok else None,
        # Every state, zeros included, so a reader can tell "none" from "not a state"; null when
        # nothing was read, since a count of an unread view would be a claim.
        "counts": {state: sum(1 for i in items if i.state == state) for state in worktrees.WORKTREE_STATES} if ok else None,
        "rows": [_wt_row_json(i) for i in items] if ok else None,
        "notes": [str(n) for n in notes],
        "sizes_left": int(getattr(snap, "sizes_left", 0) or 0) if ok else None,
        "moving": list(snap.moving) if ok and getattr(snap, "moving", None) else None,
    }
    return {key: payload[key] for key in _WORKTREES_JSON_KEYS}


def _wt_name(item: Any) -> str:
    return f"{item.repo} / {item.name}"


def _print_wt_rows(items: Iterable[Any], *, offered: bool = False) -> None:
    from . import capacity, worktrees_trash

    for item in items:
        maker = _WORKTREES_MAKER_WORDS.get(item.maker, _WORKTREES_MAKER_WORDS["unknown"])
        print(f"      {BOLD}{_wt_name(item)[:44]:<44}{RESET} {maker:<16} {item.evidence}  {DIM}{_wt_age(item.age_seconds)}{RESET}")
        if offered:
            size = (
                f"at least {capacity.fmt_size(item.size_min)}{' (partial)' if item.size_partial else ''}"
                if item.size_min is not None
                else "size not read"
            )
            print(f"        {DIM}{size} · bswap worktrees trash {item.token}{RESET}")
        elif getattr(item, "tier", ""):
            print(f"        {DIM}group: {item.tier} · {item.token}{RESET}")
        elif item.state in ("merged", "unmerged", "changes", "only_here") and item.refusal and not item.offered:
            print(f"        {DIM}kept: {worktrees_trash.refusal_sentence(item.refusal)} · {item.token}{RESET}")
        elif item.state in ("merged", "unmerged", "changes", "only_here"):
            print(f"        {DIM}not judged yet: `bswap worktrees why {item.token}` · {item.token}{RESET}")
        else:
            print(f"        {DIM}{item.token}{RESET}")


def _worktrees_help() -> None:
    from . import worktrees

    print(
        f"{BOLD}Usage:{RESET} {ORANGE}bswap worktrees [--json] [--wait SECONDS] [--all] [--group GROUP]{RESET}\n"
        f"  {DIM}Every git worktree the panel can find, by what could be lost first. It looks in the folders of{RESET}\n"
        f"  {DIM}live sessions and of every process of yours, in Codex's worktree folder and in the folder the{RESET}\n"
        f"  {DIM}worktree_root setting names; a repository none of these lead to is not counted.{RESET}\n"
        f"  {DIM}It reads for {_WORKTREES_WAIT_S:.0f} s and prints what it has, saying when the read is partial.{RESET}\n"
        f"  {DIM}--wait SECONDS  read for this long instead{RESET}\n"
        f"  {DIM}--all           read to the end (minutes on a busy Mac), with a progress line on stderr{RESET}\n"
        f"  {DIM}--group GROUP   only safe, yours, local, work or kept (rows and counts alike){RESET}\n"
        f"  {DIM}--json / -j     schema {_WORKTREES_SCHEMA}: {', '.join(_WORKTREES_JSON_KEYS)};{RESET}\n"
        f"  {DIM}                \"counts\" has every state ({', '.join(worktrees.WORKTREE_STATES)}),{RESET}\n"
        f"  {DIM}                each row has {', '.join(_WORKTREES_ROW_KEYS)}.{RESET}\n"
        f"  {DIM}                No path and no branch name. With \"ok\": false the counts and rows are null.{RESET}\n"
        f"\n"
        f"{BOLD}Usage:{RESET} {ORANGE}bswap worktrees why <token>{RESET}\n"
        f"  {DIM}Every rule for the Trash, in order, with its outcome for that folder now (held, did not hold,{RESET}\n"
        f"  {DIM}could not be read), and why it is kept; then its size measured now (du, at most 10 s){RESET}\n"
        f"  {DIM}beside the at-least figure of the last walk.{RESET}\n"
        f"\n"
        f"{BOLD}Usage:{RESET} {ORANGE}bswap worktrees trash <token>{RESET}\n"
        f"  {DIM}Moves one folder of any group to the Trash, after saying what it is, what only it holds and{RESET}\n"
        f"  {DIM}what it costs, and asking [y/N] on a terminal. There is no --yes: with no terminal nothing moves.{RESET}\n"
        f"  {DIM}Nothing is deleted and git's record is left alone. Exit 0 only when the folder moved.{RESET}\n"
        f"\n"
        f"{BOLD}Usage:{RESET} {ORANGE}bswap worktrees trash --tier safe|yours|local{RESET}\n"
        f"  {DIM}Reads every worktree to the end, lists that group with its size, asks one [y/N] on a terminal{RESET}\n"
        f"  {DIM}and moves each folder that is still in the group when it is read again. Never work, no --yes.{RESET}"
    )


def _wt_usage_error(message: str) -> int:
    print(f"{RED}{message}{RESET}", file=sys.stderr)
    return 2


def _cmd_worktrees(
    args: list[str],
    *,
    engine_factory: Callable[[], Any] | None = None,
    trasher: Callable[[str], str] | None = None,
    ask: Callable[[str], str] | None = None,
    is_terminal: Callable[[], bool] | None = None,
    monotonic: Callable[[], float] = time.monotonic,
    sessions_now: Callable[[], Iterable[str | None]] | None = None,
) -> int:
    """``bswap worktrees [--json] [--wait SECONDS] [--all]``, ``why <token>``, ``trash <token>``
    (SPEC-CAPACITY 14.8).

    The keyword arguments are seams that default to the real thing, so a test reaches neither a
    real repository nor the real Trash: ``engine_factory`` returns a discovered
    :class:`worktrees.WorktreeEngine` (``None`` for "not read"), ``trasher`` is handed to
    :func:`worktrees_trash.trash` (``None`` lets it choose, which moves nothing under
    ``CC_USAGE_WIDGET_NO_REVEAL``), ``ask`` reads the answer and ``is_terminal`` says whether
    stdin is a terminal; ``monotonic`` paces the bounded read."""
    action = next((i for i, a in enumerate(args) if not a.startswith("-")), None)
    if action is not None and args[action].lower() in _WORKTREES_SUBCOMMANDS:
        rest = args[:action] + args[action + 1 :]
        if args[action].lower() == "why":
            return _cmd_worktrees_why(rest, engine_factory=engine_factory)
        return _cmd_worktrees_trash(
            rest, engine_factory=engine_factory, trasher=trasher, ask=ask, is_terminal=is_terminal, sessions_now=sessions_now
        )

    as_json = read_all = False
    wait = _WORKTREES_WAIT_S
    group: str | None = None
    i = 0
    while i < len(args):
        arg = args[i]
        low = arg.lower()
        if arg in {"-h", "--help", "help"}:
            _worktrees_help()
            return 0
        if arg in {"--json", "-j"}:
            as_json = True
        elif arg == "--all":
            read_all = True
        elif arg == "--group" or arg.startswith("--group="):
            value = arg.split("=", 1)[1] if "=" in arg else (args[i + 1] if i + 1 < len(args) else "")
            if "=" not in arg:
                i += 1
            if value.strip().lower() not in _WORKTREES_GROUPS:
                return _wt_usage_error(
                    f"`--group` takes one of {', '.join(_WORKTREES_GROUPS)}, not {value!r}."
                )
            group = value.strip().lower()
        elif arg == "--wait" or arg.startswith("--wait="):
            value = arg.split("=", 1)[1] if "=" in arg else (args[i + 1] if i + 1 < len(args) else "")
            if "=" not in arg:
                i += 1
            try:
                wait = float(value)
            except ValueError:
                wait = -1.0
            if not 0 <= wait <= _WORKTREES_ALL_CAP_S:
                return _wt_usage_error(
                    f"`--wait` takes a number of seconds from 0 to {_WORKTREES_ALL_CAP_S:.0f}, not {value!r}."
                )
        else:
            hint = ""
            if not arg.startswith("-"):
                close = difflib.get_close_matches(low, _WORKTREES_SUBCOMMANDS, n=1, cutoff=0.6)
                if close:
                    hint = f" Did you mean `bswap worktrees {close[0]}`?"
            return _wt_usage_error(
                f"Unknown option for `bswap worktrees`: {arg!r}.{hint} "
                f"Usage: bswap worktrees [--json] [--wait SECONDS] [--all] | why <token> | trash <token>"
            )
        i += 1

    settings = _worktrees_settings()
    notes: list[str] = []
    if not bool(settings.get("worktrees_enabled", True)):
        notes.append("worktrees_enabled is false: the panel does not look; this command looked once because you asked")
    engine, why_not = _worktrees_open(engine_factory)
    snap: Any = None
    spent = 0.0
    if engine is not None:
        progress = (lambda line: print(f"{DIM}{line}{RESET}", file=sys.stderr, flush=True)) if read_all else None
        try:
            snap, spent = _worktrees_read(engine, None if read_all else wait, progress=progress, monotonic=monotonic)
        except Exception as exc:
            snap, why_not = None, f"the read failed ({type(exc).__name__})"
    if why_not:
        notes.insert(0, why_not)
    ok = bool(getattr(snap, "ok", False)) if snap is not None else False
    if ok:
        notes = [*(str(n) for n in snap.notes), *notes]
        if snap.partial:
            unread = _worktrees_unread(snap)
            notes.insert(
                0,
                f"partial read: {len(snap.items) - unread} of {len(snap.items)} read in {spent:.0f} s; "
                "run `bswap worktrees --all` to read to the end (it can take minutes), or give --wait SECONDS",
            )
    elif snap is not None:
        notes = [*(str(n) for n in snap.notes), *notes]
    if ok and group is not None:
        snap = _wt_only_group(snap, group)

    if as_json:
        print(json.dumps(_worktrees_payload(snap if ok else None, notes), indent=2))
        return 0

    print(f"{BOLD}{ORANGE}━━━ WORKTREES ━━━{RESET}\n")
    if not ok:
        print(f"  {GOLD}Not read.{RESET}")
        print()
        _print_capacity_notes(notes)
        return 0
    if group is not None:
        print(f"  {DIM}Only the group {group}: {_WORKTREES_GROUP_WORDS[group]}.{RESET}")
    _print_worktrees_view(snap)
    _print_capacity_notes(notes)
    return 0


_WORKTREES_GROUPS: tuple[str, ...] = ("safe", "yours", "local", "work", "kept")
"""What ``--group`` takes: the four tiers of ``worktrees.WORKTREE_TIERS`` and ``kept`` (no
tier: kept, or not judged yet)."""
_WORKTREES_GROUP_WORDS: dict[str, str] = {
    "safe": "made by Claude Code and safe to move",
    "yours": "made by you or another tool, otherwise safe",
    "local": "holding ignored files that are not caches",
    "work": "holding work only that folder has",
    "kept": "kept, or not judged yet",
}


def _wt_only_group(snap: Any, group: str) -> Any:
    """*snap* with only the rows of *group*, so every count and list drawn from it (the text,
    the JSON's ``total``, ``counts`` and ``rows``) is the group's and nothing else's."""
    import dataclasses

    wanted = "" if group == "kept" else group
    items = tuple(i for i in (getattr(snap, "items", ()) or ()) if str(getattr(i, "tier", "") or "") == wanted)
    if dataclasses.is_dataclass(snap) and not isinstance(snap, type):
        return dataclasses.replace(snap, items=items)
    clone = SimpleNamespace(**vars(snap))
    clone.items = items
    return clone


def _wt_aside_line(snap: Any) -> str | None:
    """``Moved aside earlier: 3 folders, at least 1.2 GB`` for the ``.ccd-trash`` folders an
    earlier tool left (``WorktreeSnapshot.aside``, read with a default: another lane adds it).
    ``None`` when the snapshot has none. No name of theirs is ever printed."""
    from . import capacity

    aside = getattr(snap, "aside", None)
    if aside is None:
        return None
    count = getattr(aside, "count", None)
    if isinstance(count, bool) or not isinstance(count, int) or count <= 0:
        return None
    noun = "folder" if count == 1 else "folders"
    size = getattr(aside, "size_min", None)
    if isinstance(size, int) and not isinstance(size, bool) and size >= 0:
        words = f"at least {capacity.fmt_size(size)}" + (" (partial)" if getattr(aside, "partial", False) else "")
    else:
        words = "size not read"
    return f"Moved aside earlier: {count} {noun}, {words}"


def _print_worktrees_view(snap: Any) -> None:
    """The header, what could be lost first, what may go to the Trash, then the rest by state."""
    from . import worktrees

    items = list(snap.items)
    sources = ", ".join(_WORKTREES_SOURCE_WORDS.get(s, s) for s in snap.sources) or "no source"
    noun = "worktree" if len(items) == 1 else "worktrees"
    partial = f"  {GOLD}(partial){RESET}" if snap.partial else ""
    # "in 23 of 85 repositories": most repositories a source leads to hold no worktree.
    print(f"  {BOLD}{len(items)} {noun} in {worktrees.repos_phrase(snap)}{RESET}{partial}")
    print(f"  {DIM}Looked in: {sources}. A repository none of these lead to is not counted.{RESET}")
    aside = _wt_aside_line(snap)
    if aside:
        print(f"  {DIM}{aside}. Nothing here offers to delete them.{RESET}")
    print()

    by_state: dict[str, list[Any]] = {state: [] for state in worktrees.WORKTREE_STATES}
    for item in items:
        by_state.setdefault(item.state, []).append(item)
    at_risk = [s for s in _WORKTREES_AT_RISK if by_state.get(s)]
    print(f"  {BOLD}{CYAN}Could be lost{RESET}")
    if not at_risk:
        print(f"    {DIM}Nothing read so far holds commits or changes that only a worktree holds.{RESET}")
    for state in _WORKTREES_AT_RISK:
        rows = by_state.get(state) or []
        print(
            f"    {RED if rows else DIM}{_WORKTREES_STATE_WORDS[state]:<32} {len(rows):>4}{RESET}"
            f"  {DIM}oldest {_wt_age(_wt_oldest(rows)) if rows else '—'}{RESET}"
        )
    for state in at_risk:
        print()
        print(f"    {BOLD}{_WORKTREES_STATE_WORDS[state].capitalize()} ({len(by_state[state])}){RESET}")
        rows = sorted(by_state[state], key=lambda w: (-(w.age_seconds or 0.0), w.repo, w.name))
        _print_wt_rows(rows)
    print()

    tiered = [i for i in items if getattr(i, "tier", "")]
    print(f"  {BOLD}{CYAN}May go to the Trash, by group ({len(tiered)}){RESET}")
    if not tiered:
        print(f"    {DIM}None so far (`bswap worktrees why <token>` says what keeps a folder).{RESET}")
    for tier in worktrees.WORKTREE_TIERS:
        rows = sorted((i for i in tiered if i.tier == tier), key=lambda w: (w.repo, w.name))
        if not rows:
            continue
        print(f"    {BOLD}{_WORKTREES_TIER_WORDS[tier]} ({len(rows)}){RESET}  {DIM}{_wt_group_size(rows)}{RESET}")
        _print_wt_rows(rows, offered=True)
    left = int(getattr(snap, "sizes_left", 0) or 0)
    if tiered and left:
        noun = "folder" if left == 1 else "folders"
        print(f"    {DIM}Sizes are still being measured: {left} {noun} to go.{RESET}")
    if any(i.tier in _WORKTREES_GROUP_TIERS for i in tiered):
        print(f"    {DIM}A group moves with `bswap worktrees trash --tier safe|yours|local`, after one question.{RESET}")
    print()

    rest_states = [s for s in worktrees.WORKTREE_STATES if s not in _WORKTREES_AT_RISK]
    rest = {s: [i for i in by_state.get(s, []) if not getattr(i, "tier", "")] for s in rest_states}
    # A row this read did not reach is "not read yet", which is not the same as a failed read.
    not_read = [i for i in rest.get("unknown", []) if i.evidence == worktrees.EVIDENCE_NOT_READ]
    rest["unknown"] = [i for i in rest.get("unknown", []) if i.evidence != worktrees.EVIDENCE_NOT_READ]
    groups = [(_WORKTREES_STATE_WORDS[s].capitalize(), rest[s]) for s in rest_states if rest[s]]
    if not_read:
        groups.append(("Not read yet", not_read))
    print(f"  {BOLD}{CYAN}The rest{RESET}")
    if not groups:
        print(f"    {DIM}None.{RESET}")
    for heading, rows in groups:
        print(f"    {BOLD}{heading} ({len(rows)}){RESET}")
        _print_wt_rows(sorted(rows, key=lambda w: (w.repo, w.name)))
    print()


def _wt_parse_token(args: list[str], verb: str) -> tuple[str | None, int]:
    """``(token, 0)``, or ``(None, exit code)`` after printing the usage error or the help."""
    tokens: list[str] = []
    for arg in args:
        if arg in {"-h", "--help", "help"}:
            _worktrees_help()
            return None, 0
        if arg in {"--yes", "-y"} and verb == "trash":
            return None, _wt_usage_error(
                "`bswap worktrees trash` has no --yes: it moves a folder only after a yes typed on a terminal."
            )
        if arg.startswith("-"):
            return None, _wt_usage_error(
                f"Unknown option for `bswap worktrees {verb}`: {arg!r}. Usage: bswap worktrees {verb} <token>"
            )
        tokens.append(arg)
    if len(tokens) != 1:
        return None, _wt_usage_error(f"`bswap worktrees {verb}` takes one token. {_WORKTREES_TOKEN_HINT}")
    from .worktrees import TOKEN_RE  # the shape token_for gives, checked before anything is read

    token = tokens[0].strip().lower()
    if not TOKEN_RE.fullmatch(token):
        return None, _wt_usage_error(f"{tokens[0]!r} is not a worktree token. {_WORKTREES_TOKEN_HINT}")
    return token, 0


def _wt_engine_for_token(token: str, verb: str, engine_factory: Callable[[], Any] | None) -> tuple[Any, int]:
    """``(engine, 0)`` when *token* names a worktree found now; otherwise ``(None, exit code)``."""
    engine, why_not = _worktrees_open(engine_factory)
    if engine is None:
        print(f"{GOLD}Nothing was read: {why_not}.{RESET}", file=sys.stderr)
        return None, 1
    try:
        repo, name = engine.names_of(token)
    except Exception:
        repo, name = "", ""
    if not repo and not name:
        return None, _wt_usage_error(
            f"{token} names no worktree found now. {_WORKTREES_TOKEN_HINT} "
            f"It may have moved or gone since that list was printed."
        )
    return engine, 0


def _print_wt_verdict(verdict: Any) -> None:
    from . import worktrees

    for n, rule in enumerate(worktrees.TRASH_RULES, start=1):
        outcome = verdict.check(rule)
        colour = GREEN if outcome is True else (RED if outcome is False else GOLD)
        print(f"  {n:>2}. {colour}{_WORKTREES_OUTCOME_WORDS[outcome]:<17}{RESET} {_WORKTREES_RULE_WORDS.get(rule, rule)}")


WORKTREES_DU_TIMEOUT_S = 10.0
"""``bswap worktrees why`` measures one folder with ``du`` for at most this long (SPEC 18.2)."""


def _wt_measure_du(path: str, *, timeout: float = WORKTREES_DU_TIMEOUT_S) -> int | None:
    """The bytes ``du -sk`` counts in *path*, or ``None``: it did not finish inside *timeout*,
    failed, or printed something that is not a number. An argv list, never a shell string: a
    folder name is never read as a command. Nothing is written."""
    try:
        done = subprocess.run(["du", "-sk", path], capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if done.returncode != 0:
        return None
    first = (done.stdout or "").split("\t", 1)[0].split(None, 1)
    if not first or not first[0].isdigit():
        return None
    return int(first[0]) * 1024


def _wt_size_lines(engine: Any, token: str, measure: Callable[[str], int | None]) -> list[str]:
    """``Size: measured 1.3 GB now · at least 1.2 GB by the last walk``. Each half is said to be
    unknown when it was not read: no zero, no guess. The folder's path goes to *measure* only."""
    from . import capacity

    measured: int | None = None
    path_of = getattr(engine, "path_of", None)
    path = path_of(token) if callable(path_of) else None
    if path:
        try:
            measured = measure(str(path))
        except Exception:
            measured = None
    walked: int | None = None
    try:
        rec = (engine.export_sizes() or {}).get(token) if callable(getattr(engine, "export_sizes", None)) else None
        value = rec.get("bytes") if isinstance(rec, Mapping) else None
        walked = value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None
    except Exception:
        walked = None
    now_words = f"measured {capacity.fmt_size(measured)} now" if measured is not None else "not measured"
    walk_words = f"at least {capacity.fmt_size(walked)} by the last walk" if walked is not None else "not walked yet"
    return [f"  Size: {now_words} · {walk_words}"]


def _cmd_worktrees_why(
    args: list[str],
    *,
    engine_factory: Callable[[], Any] | None = None,
    measure: Callable[[str], int | None] | None = None,
) -> int:
    """``bswap worktrees why <token>``: every rule of SPEC 14.4 in order, from a fresh judge,
    then the folder's size measured now (*measure*, ``du`` by default) beside the last walk's."""
    from . import worktrees_trash

    token, rc = _wt_parse_token(args, "why")
    if token is None:
        return rc
    engine, rc = _wt_engine_for_token(token, "why", engine_factory)
    if engine is None:
        return rc
    verdict = engine.judge(token)
    print(f"{BOLD}{verdict.repo} / {verdict.name}{RESET}  {DIM}({token}){RESET}")
    print(f"  {DIM}The ten rules for the Trash, read now; all must hold.{RESET}")
    _print_wt_verdict(verdict)
    if verdict.offered:
        print(f"  {GREEN}✓ It may go to the Trash: `bswap worktrees trash {token}`.{RESET}")
    else:
        print(f"  {GOLD}Kept: {worktrees_trash.refusal_sentence(verdict.refusal)}{RESET}")
    _print_wt_tier(verdict, token)
    for line in _wt_size_lines(engine, token, measure or _wt_measure_du):
        print(line)
    return 0


_WT_ON_BRANCH_WORDS: dict[Any, str] = {
    True: "yes: a branch or a remote ref holds its commit, and it stays when the folder goes",
    False: "no: HEAD is on no branch, and only this folder's record keeps its commits",
    None: "could not be read",
}


def _wt_holds(verdict: Any) -> list[str]:
    """What only this folder holds, in plain words (SPEC 15.4), from a fresh verdict: changes
    nobody committed, commits on no branch, ignored files that are not caches (with at most three
    names, the last path part only), and a line when whether HEAD is on a branch could not be
    read. Empty when it holds none of these."""
    lines: list[str] = []
    if verdict.check("status_clean") is False:
        lines.append("uncommitted or untracked files: they exist only in this folder")
    on_branch = getattr(verdict, "on_branch", None)
    if on_branch is False:
        lines.append("commits on no branch: only this folder's record of them keeps them")
    elif on_branch is None:
        # Not read is not "none": a dirty folder is ``work`` before this is read (SPEC 15.2
        # line c), so the question must not read as if its commits were known to be safe.
        lines.append("whether its commits are on a branch could not be read: it may also hold commits "
                     "only this folder keeps")
    count = int(getattr(verdict, "local_count", 0) or 0)
    if count:
        names = ", ".join(getattr(verdict, "local_names", ()) or ())
        noun = "ignored entry that is not a cache" if count == 1 else "ignored entries that are not caches"
        more = f" (among them {names})" if names else ""
        lines.append(f"{count} {noun}{more}: they could be secrets or work, and git cannot bring them back")
    return lines


def _print_wt_tier(verdict: Any, token: str) -> None:
    """The group a fresh verdict puts the folder in (SPEC 15.2), whether HEAD is on a branch, and
    what only it holds. The names of ignored files are printed here and in ``trash``'s question
    for one folder, and nowhere else."""
    tier = str(getattr(verdict, "tier", "") or "")
    print(f"  Group: {_WORKTREES_TIER_WORDS.get(tier, 'kept: no action moves it from here')}")
    print(f"  On a branch: {_WT_ON_BRANCH_WORDS.get(getattr(verdict, 'on_branch', None), 'could not be read')}")
    holds = _wt_holds(verdict)
    if holds:
        print("  Only this folder holds:")
        for line in holds:
            print(f"    {line}")
    if tier:
        print(f"  {DIM}`bswap worktrees trash {token}` moves it after one question.{RESET}")


def _cmd_worktrees_trash(
    args: list[str],
    *,
    engine_factory: Callable[[], Any] | None = None,
    trasher: Callable[[str], str] | None = None,
    ask: Callable[[str], str] | None = None,
    is_terminal: Callable[[], bool] | None = None,
    sessions_now: Callable[[], Iterable[str | None]] | None = None,
) -> int:
    """``bswap worktrees trash <token>`` (SPEC 14.5, 14.8): says what it is, why it may go and the
    two costs, asks ``[y/N]`` on a terminal, and only then calls :func:`worktrees_trash.trash`,
    which judges every rule again at the moment of the move. No ``--yes``. Exit 0 only when the
    folder moved."""
    from . import worktrees_trash

    tier_arg = [a for a in args if a == "--tier" or a.startswith("--tier=")]
    if tier_arg:
        return _cmd_worktrees_trash_tier(args, engine_factory=engine_factory, trasher=trasher, ask=ask,
                                         is_terminal=is_terminal, sessions_now=sessions_now)
    token, rc = _wt_parse_token(args, "trash")
    if token is None:
        return rc
    engine, rc = _wt_engine_for_token(token, "trash", engine_factory)
    if engine is None:
        return rc
    verdict = engine.judge(token)
    stamp = engine.created_of(token)  # the row as read with this verdict: handed to the move below
    label = f"{verdict.repo} / {verdict.name}"
    tier = str(getattr(verdict, "tier", "") or "")
    if not tier and verdict.offered:
        tier = "safe"
    if not tier:
        print(f"{RED}✗ {label}: kept. {worktrees_trash.refusal_sentence(verdict.refusal)}{RESET}", file=sys.stderr)
        print(f"{DIM}  `bswap worktrees why {token}` shows every rule.{RESET}", file=sys.stderr)
        return 1

    print(f"{BOLD}Move to the Trash: {label}{RESET}  {DIM}({token}){RESET}")
    if verdict.offered:
        print(f"  Why it may go: made by Claude Code, clean, already in the default branch (as of the last fetch),")
        print(f"  only caches among its ignored files, nobody works in it, untouched for 2 hours: all ten rules held.")
    else:
        print(f"  Group: {_WORKTREES_TIER_WORDS[tier]}.")
        print(f"  Nobody works in it and nothing in it changed in the last 2 hours.")
        holds = _wt_holds(verdict)
        if holds:
            print(f"  {GOLD}Only this folder holds:{RESET}")
            for line in holds:
                print(f"    {GOLD}{line}{RESET}")
        else:
            print(f"  It holds nothing that only it has: its commits stay on their branch.")
    print(f"  {_WORKTREES_NOTHING_DELETED}")
    for cost in _WORKTREES_COSTS:
        print(f"  {GOLD}{cost}{RESET}")
    terminal = (is_terminal or _capacity_stdin_is_terminal)()
    if not terminal:
        print(
            f"{GOLD}Nothing was moved: there is no terminal to ask on, and this command has no --yes.{RESET}",
            file=sys.stderr,
        )
        return 1
    try:
        answer = (ask or _capacity_ask)("Move it to the Trash? [y/N] ")
    except (EOFError, KeyboardInterrupt):
        answer = ""
    if str(answer or "").strip().lower() not in {"y", "yes"}:
        print("Nothing was moved.")
        return 1

    # The verdict printed above may be minutes old by now: the one that moves the folder is
    # taken inside trash(), after the yes (SPEC 14.5). Never call the trasher on `verdict`.
    # The live sessions are read again for it too: one that opened in this folder while the
    # question waited must be seen (rule 8 reads sessions as well as processes).
    if sessions_now is None and engine_factory is None:
        sessions_now = _worktrees_session_dirs
    if sessions_now is not None:
        engine.set_session_dirs([d for d in sessions_now() if d])
    # The person agreed to this folder as it is now: the same tier, read again after the yes.
    # An offered folder keeps today's rule (all ten, read again); any other keeps its tier.
    # It judges and moves in one call, so the stamp is the one read now, with the verdict
    # printed above in hand: a folder made under the same token while the question waited is
    # refused as changed.
    result = worktrees_trash.trash(token, engine=engine, allow=None if verdict.offered else (tier,), trasher=trasher,
                                   expect_created=stamp)
    name = result.name or verdict.name
    if result.outcome == worktrees_trash.OUTCOME_MOVED:
        print(f"{GREEN}✓ {result.repo or verdict.repo} / {name}: {result.message}{RESET}")
        print(
            f"  To put it back, drag the folder {name} out of the Trash to where it was, in "
            f"{result.repo or verdict.repo}'s .claude/worktrees folder. This command does not remember "
            f"where the Trash put it."
        )
        return 0
    if result.outcome == worktrees_trash.OUTCOME_REFUSED:
        # Read again after the yes, a rule no longer held: kept, with that rule's sentence.
        print(f"{RED}✗ {label}: kept, read again after your answer. {result.message}{RESET}", file=sys.stderr)
        print(f"{DIM}  `bswap worktrees why {token}` shows every rule.{RESET}", file=sys.stderr)
        return 1
    print(f"{GOLD}✗ {label}: {result.message}{RESET}", file=sys.stderr)
    return 1


def _cmd_worktrees_trash_tier(
    args: list[str],
    *,
    engine_factory: Callable[[], Any] | None = None,
    trasher: Callable[[str], str] | None = None,
    ask: Callable[[str], str] | None = None,
    is_terminal: Callable[[], bool] | None = None,
    sessions_now: Callable[[], Iterable[str | None]] | None = None,
) -> int:
    """``bswap worktrees trash --tier safe|yours|local`` (SPEC 15.4): reads every worktree to the
    end, lists that group with its size, asks one ``[y/N]`` on a terminal, then moves each folder
    with :func:`worktrees_trash.trash` while its fresh verdict is still in that group. No
    ``--yes``, no terminal no move, never ``work``. Exit 0 only when every folder of the group
    moved."""
    from . import capacity, worktrees_trash

    tier = ""
    i = 0
    while i < len(args):
        arg = args[i]
        if arg in {"-h", "--help", "help"}:
            _worktrees_help()
            return 0
        if arg in {"--yes", "-y"}:
            return _wt_usage_error(
                "`bswap worktrees trash` has no --yes: it moves folders only after a yes typed on a terminal."
            )
        if arg == "--tier" or arg.startswith("--tier="):
            value = arg.split("=", 1)[1] if "=" in arg else (args[i + 1] if i + 1 < len(args) else "")
            i += 0 if "=" in arg else 1
            tier = value.strip().lower()
        else:
            return _wt_usage_error(
                f"Unknown argument for `bswap worktrees trash --tier`: {arg!r}. "
                f"Usage: bswap worktrees trash --tier safe|yours|local"
            )
        i += 1
    if tier == "work":
        return _wt_usage_error(
            "Folders that hold work go one at a time: `bswap worktrees trash <token>`, after a question about that folder."
        )
    if tier not in _WORKTREES_GROUP_TIERS:
        return _wt_usage_error(f"`--tier` takes safe, yours or local, not {tier!r}.")
    engine, why_not = _worktrees_open(engine_factory)
    if engine is None:
        print(f"{GOLD}Nothing was read: {why_not}.{RESET}", file=sys.stderr)
        return 1
    progress = lambda line: print(f"{DIM}{line}{RESET}", file=sys.stderr, flush=True)  # noqa: E731
    snap, _spent = _worktrees_read(engine, None, progress=progress, size_tier=tier)
    if not getattr(snap, "ok", False) or getattr(snap, "partial", False):
        print(f"{GOLD}Nothing was moved: the worktrees could not be read to the end.{RESET}", file=sys.stderr)
        return 1
    rows = sorted((w for w in snap.items if getattr(w, "tier", "") == tier), key=lambda w: (w.repo, w.name))
    if not rows:
        print(f"No folder is in that group now ({_WORKTREES_TIER_WORDS[tier]}).")
        return 1
    noun = "folder" if len(rows) == 1 else "folders"
    print(f"{BOLD}Move to the Trash: {len(rows)} {noun}{RESET}  {DIM}{_WORKTREES_TIER_WORDS[tier]}{RESET}")
    for w in rows:
        maker = _WORKTREES_MAKER_WORDS.get(w.maker, _WORKTREES_MAKER_WORDS["unknown"])
        size = f"at least {capacity.fmt_size(w.size_min)}" if w.size_min is not None else "size: —"
        print(f"  {_wt_name(w)[:44]:<44} {maker:<16} {w.evidence}  {DIM}{size} · {w.token}{RESET}")
    print(f"  {DIM}{_wt_group_size(rows)} in these {noun}, released when you empty the Trash, possibly less.{RESET}")
    if tier == "yours":
        print("  None of them was made by Claude Code: you, Codex or another tool made them.")
    if tier == "local":
        print(f"  {GOLD}Each holds ignored files that are not caches: they could be secrets or work, and git cannot bring them back.{RESET}")
    print("  Each one's commits stay on their branch. Each folder is read again just before it moves.")
    print(f"  {_WORKTREES_NOTHING_DELETED}")
    for cost in _WORKTREES_COSTS:
        print(f"  {GOLD}{cost}{RESET}")
    if not (is_terminal or _capacity_stdin_is_terminal)():
        print(
            f"{GOLD}Nothing was moved: there is no terminal to ask on, and this command has no --yes.{RESET}",
            file=sys.stderr,
        )
        return 1
    try:
        answer = (ask or _capacity_ask)(f"Move these {len(rows)} to the Trash? [y/N] ")
    except (EOFError, KeyboardInterrupt):
        answer = ""
    if str(answer or "").strip().lower() not in {"y", "yes"}:
        print("Nothing was moved.")
        return 1
    if sessions_now is None and engine_factory is None:
        sessions_now = _worktrees_session_dirs
    moved = 0
    for w in rows:
        if sessions_now is not None:
            engine.set_session_dirs([d for d in sessions_now() if d])
        result = worktrees_trash.trash(w.token, engine=engine, allow=(tier,), trasher=trasher)
        if result.outcome == worktrees_trash.OUTCOME_MOVED:
            moved += 1
            print(f"{GREEN}✓ {_wt_name(w)}: {result.message}{RESET}")
        else:
            print(f"{GOLD}✗ {_wt_name(w)}: kept. {result.message}{RESET}", file=sys.stderr)
    print(f"{moved} of {len(rows)} moved. To put one back, drag its folder out of the Trash to where it was.")
    return 0 if moved == len(rows) else 1


def _worktrees_doctor_view(
    settings: Mapping[str, Any] | None = None,
    *,
    engine_factory: Callable[[], Any] | None = None,
) -> dict[str, Any] | None:
    """The doctor's worktree finding: ``None`` when the feature is off, else ``{"snap",
    "note"}``. It raises no issue: a worktree that could lose work is the owner's to judge.

    It discovers and reads no worktree's state: no ``git status``, no slice with a budget.
    Measured on a real Mac (4 December 2026) the doctor took 0.9 s without this line and
    5.6 s with a 4 s read, and the line still said partial (20 of 141 read). The one slice
    taken has a zero budget, which runs no git call and only counts what discovery found;
    ``bswap worktrees`` reads what could be lost."""
    cfg = dict(settings) if settings is not None else _worktrees_settings()
    if not bool(cfg.get("worktrees_enabled", True)):
        return None
    engine, note = _worktrees_open(engine_factory)
    if engine is None:
        return {"snap": None, "note": note}
    try:
        snap = engine.read_slice(0.0)
    except Exception as exc:
        return {"snap": None, "note": f"the search failed ({type(exc).__name__})"}
    return {"snap": snap, "note": ""}


def _worktrees_doctor_line(view: Mapping[str, Any] | None) -> str | None:
    """One line, ANSI-free: how many worktrees were found, in the engine's own phrase for the
    repositories, and where to look for what could be lost. ``None`` when the feature is off
    (no line at all)."""
    from . import worktrees

    if view is None:
        return None
    snap = view.get("snap")
    if snap is None or not getattr(snap, "ok", False):
        return f"Worktrees: not read ({view.get('note') or 'nothing was found'})"
    found = len(tuple(getattr(snap, "items", ())))
    return (f"Worktrees: {found} found in {worktrees.repos_phrase(snap)} "
            f"(bswap worktrees reads what could be lost)")


def _print_worktrees_doctor_line(view: Mapping[str, Any] | None) -> None:
    line = _worktrees_doctor_line(view)
    if line is not None:
        print(f"     {DIM if line.startswith('Worktrees: not read') else ''}{line}{RESET}")


def _capacity_doctor_json(view: Mapping[str, Any]) -> dict[str, Any]:
    """The ``machine`` key of ``bswap doctor --json``: labels, names and bytes only."""
    from . import capacity

    snap = view["snap"]
    panel = view["panel"]
    cap_mb = _capacity_self_cap_mb(view["settings"])
    budget_mb = _capacity_self_budget_mb(view["settings"])
    ok = bool(getattr(snap, "ok", False)) if snap is not None else False
    machine = snap.machine if ok else None
    largest = _capacity_largest(snap) if ok else None
    footprint = panel.get("footprint")
    return {
        "enabled": bool(view["enabled"]),
        "ok": ok if view["enabled"] else None,
        "token": capacity.headroom_token(snap) if snap is not None else "",
        "headline": _capacity_headline(snap) if view["enabled"] else "switched off",
        "headroom": snap.headroom if ok else None,
        "state": str(snap.state) if ok else None,
        "reason": str(snap.reason) if ok else "",
        "wanted_bytes": int(machine.wanted) if machine is not None else None,
        "ram_total_bytes": int(machine.ram_total) if machine is not None else None,
        "swap_used_bytes": int(machine.swap_used) if machine is not None else None,
        "swap_total_bytes": int(machine.swap_total) if machine is not None else None,
        "largest": (
            {"label": largest[0], "kind": largest[1], "footprint_bytes": int(largest[2])}
            if largest is not None
            else None
        ),
        "runaways": [_cap_runaway_json(r) for r in snap.runaways] if ok else [],
        # null when the pass did not read; a list (maybe empty) when it did.
        "leftovers": (
            {
                "count": len(_cap_leftovers(snap)),
                "footprint_bytes": sum(int(left.footprint) for left in _cap_leftovers(snap)),
                "items": [_cap_leftover_json(left) for left in _cap_leftovers(snap)],
            }
            if ok
            else None
        ),
        "panel": {
            "running": panel.get("running"),
            "pid": panel.get("pid"),
            "footprint_bytes": footprint,
            "self_cap_mb": cap_mb,
            "over_cap": bool(footprint is not None and int(footprint) > cap_mb * capacity.MIB),
            # SPEC-CAPACITY 19.5; null when the footprint was not read (never "within").
            "self_budget_mb": budget_mb,
            "over_budget": None if footprint is None else int(footprint) > budget_mb * capacity.MIB,
        },
        "issues": list(view["issues"]),
        "notes": [str(n) for n in (getattr(snap, "notes", ()) or ())] if snap is not None else [],
        # SPEC-CAPACITY 19.1: the doctor's MCP finding, "" when none; it is never an issue.
        "mcp_finding": str(view.get("mcp_finding", "") or ""),
    }


def _capacity_panel_text(view: Mapping[str, Any]) -> str:
    from . import capacity

    panel = view["panel"]
    if panel.get("running") is None:
        return "not read"
    if not panel.get("running"):
        return "not running"
    footprint = panel.get("footprint")
    if footprint is None:
        return f"PID {panel.get('pid')} · footprint could not be read"
    return (
        f"PID {panel.get('pid')} · {capacity.fmt_size(footprint)} "
        f"(cap {_capacity_self_cap_mb(view['settings'])} MB)"
    )


def _capacity_budget_text(view: Mapping[str, Any]) -> str:
    """The doctor's one line on the panel's footprint against ``capacity_self_budget_mb``
    (SPEC-CAPACITY 19.5). An unread footprint is said to be unread, never within budget."""
    from . import capacity

    budget = _capacity_self_budget_mb(view["settings"])
    panel = view["panel"]
    if panel.get("running") is None:
        return f"Panel budget: {budget} MB (capacity_self_budget_mb); the footprint was not read"
    if not panel.get("running"):
        return f"Panel budget: {budget} MB (capacity_self_budget_mb); no panel runs to compare"
    footprint = panel.get("footprint")
    if footprint is None:
        return f"Panel budget: {budget} MB (capacity_self_budget_mb); the footprint could not be read"
    if int(footprint) > budget * capacity.MIB:
        return f"Panel budget: {capacity.fmt_size(footprint)}, above its {budget} MB (capacity_self_budget_mb)"
    return f"Panel budget: {capacity.fmt_size(footprint)} of {budget} MB (capacity_self_budget_mb)"


def _print_capacity_doctor_section(view: Mapping[str, Any]) -> None:
    """Section 5 of ``bswap doctor``: one pass, the headline, memory, swap, the largest holder, the panel."""
    from . import capacity

    print(f"  {BOLD}{CYAN}5. Machine (Capacity){RESET}")
    if not view["enabled"]:
        print(f"     {DIM}Switched off (capacity_enabled is false in settings.json).{RESET}")
        return
    snap = view["snap"]
    if snap is None or not getattr(snap, "ok", False):
        print(f"     {GOLD}Not measured.{RESET}")
    else:
        severity = capacity.STATE_SEVERITY.get(snap.state, "ok")
        colour = RED if severity == "crit" else (GOLD if severity == "warn" else GREEN)
        print(f"     {colour}{_capacity_headline(snap)}{RESET}  {DIM}(more sessions that fit; `bswap capacity why`){RESET}")
        m = snap.machine
        if m is not None:
            print(
                f"     Memory wanted {capacity.fmt_gb(m.wanted)} of {capacity.fmt_gb(m.ram_total)} RAM"
                f"  │  swap {capacity.fmt_gb(m.swap_used)} of {capacity.fmt_gb(m.swap_total)}"
            )
            if _optional_float(getattr(m, "load15", None)) is not None:
                # SPEC-CAPACITY 19.5: only when the 15-minute load was read.
                words = _machine_load_words(m)
                print(f"     {words[0].upper()}{words[1:]}")
        largest = _capacity_largest(snap)
        if largest is not None:
            print(f"     Largest holder: {largest[0]} ({largest[1]}) {capacity.fmt_size(largest[2])}")
        leftovers = _cap_leftovers(snap)
        if leftovers:
            total = sum(int(left.footprint) for left in leftovers)
            print(
                f"     Leftovers: {len(leftovers)} · {capacity.fmt_size(total)} together  "
                f"{DIM}(`bswap capacity orphans`){RESET}"
            )
    print(f"     Panel footprint: {_capacity_panel_text(view)}")
    print(f"     {_capacity_budget_text(view)}")
    for note in (getattr(snap, "notes", ()) or ()) if snap is not None else ():
        print(f"     {DIM}ℹ {note}{RESET}")
    finding = str(view.get("mcp_finding", "") or "")
    if finding:
        # A finding, not an issue (SPEC-CAPACITY 19.1): it is counted nowhere and changes no exit code.
        print(f"     {DIM}ℹ {finding}{RESET}")
    for issue in view["issues"]:
        print(f"     {RED}⚠ {issue}{RESET}")
    if not view["issues"] and snap is not None and getattr(snap, "ok", False):
        # Not "no runaway": one sample cannot see growth, and the doctor must not vouch for it.
        print(f"     {GREEN}✓ No critical pressure, panel within its cap{RESET}")
        print(f"     {DIM}ℹ Runaway growth is watched by the running panel, not by this check{RESET}")


def _capacity_menu_entries(view: Mapping[str, Any]) -> list[tuple[str, str]]:
    """The Mission Control Capacity submenu, from one Machine view (the doctor's).

    Returns rows without the trailing Back entry: ``_BACK`` belongs to the
    claude_swap TUI, which this module imports only inside the TUI builder.
    """
    from . import capacity

    entries: list[tuple[str, str]] = []
    room = view.get("room")

    def room_entries() -> None:
        # SPEC-CAPACITY 13.7: the same joined rows as the panel's menus, from control.row_cells.
        entries.append(("SESSIONS", "__section__:capacity-sessions"))
        entries.extend((f"  {line}", "capacity-refresh") for line in _capacity_room_lines(room))

    if not view["enabled"]:
        entries.append(("Capacity is switched off (capacity_enabled: false in settings.json)", "capacity-refresh"))
        if room is not None:
            entries.append((str(room.start.sentence), "capacity-refresh"))
            room_entries()
    else:
        snap = view["snap"]
        entries.append((f"Headroom: {_capacity_headline(snap)}", "capacity-refresh"))
        if room is not None:
            entries.append((str(room.start.sentence), "capacity-refresh"))
        if snap is None or not getattr(snap, "ok", False):
            room_entries()
        if snap is not None and getattr(snap, "ok", False):
            m = snap.machine
            if m is not None:
                entries.append(
                    (
                        f"Memory {capacity.fmt_gb(m.wanted)} wanted of {capacity.fmt_gb(m.ram_total)} RAM  │  "
                        f"swap {capacity.fmt_gb(m.swap_used)}  │  pressure {m.pressure}  │  {m.thermal}",
                        "capacity-refresh",
                    )
                )
            entries.append((f"Panel footprint: {_capacity_panel_text(view)}", "capacity-refresh"))
            room_entries()
            entries.append(("AI TOOLS & HEAVY APPS", "__section__:capacity-tools"))
            groups = list(snap.tools) + list(snap.other_apps)
            if not groups:
                entries.append(("No AI tool or heavy app running", "capacity-refresh"))
            for group in groups:
                entries.append(
                    (
                        f"  {str(group.label)[:24]:<24} {capacity.fmt_size(group.footprint):>8}  {group.procs} procs",
                        "capacity-refresh",
                    )
                )
            if snap.runaways:
                entries.append(("RUNAWAYS", "__section__:capacity-runaways"))
                for run in snap.runaways:
                    entries.append(
                        (
                            f"  ⚠ {run.label} ({run.owner or 'detached'}) {capacity.fmt_size(run.footprint)} · rule {run.rule}",
                            "capacity-refresh",
                        )
                    )
            leftovers = _cap_leftovers(snap)
            if leftovers:
                # Display only: a stop is asked and signalled by `bswap capacity stop`, never from a keypress here.
                entries.append(("LEFTOVERS", "__section__:capacity-leftovers"))
                for left in leftovers:
                    entries.append(
                        (
                            f"  {str(left.label)[:24]:<24} {capacity.fmt_size(left.footprint):>8}  "
                            f"{_cap_leftover_why(left)}  [{left.token}]",
                            "capacity-refresh",
                        )
                    )
                entries.append(("  To stop one: bswap capacity stop <token> (it asks first)", "capacity-refresh"))
        for note in (getattr(snap, "notes", ()) or ()) if snap is not None else ():
            entries.append((f"Note: {note}", "capacity-refresh"))
        for issue in view["issues"]:
            entries.append((f"⚠ {issue}", "capacity-refresh"))
    entries.append(("ACTIONS", "__section__:capacity-actions"))
    entries.append(("Refresh now (one new sample)", "capacity-refresh"))
    return entries


def _cmd_status(args: list[str]) -> int:
    """Print Companion HUD + Claude + Codex + Reset Radar + Antigravity + Panel & Policy summary."""
    now_ts = _now_ts()
    if "--json" in args or "-j" in args:
        from . import antigravity as agy_mod

        raw_buf = io.StringIO()
        with contextlib.redirect_stdout(raw_buf):
            rc = _run_cswap(["status", *args], show_banner=False)
        raw_text = raw_buf.getvalue().strip()
        base_payload: dict[str, Any] = {}
        if raw_text:
            try:
                parsed = json.loads(raw_text)
                if isinstance(parsed, Mapping):
                    base_payload = dict(parsed)
                else:
                    sys.stdout.write(raw_text + "\n")
                    return rc
            except Exception:
                sys.stdout.write(raw_text + "\n")
                return rc

        codex_rows: list[AccountRow] = []
        try:
            codex_rows = _collect_codex_quota_rows(now=now_ts)
        except Exception:
            codex_rows = []

        radar_json: Any = None
        try:
            radar = _load_live_reset_radar(now=now_ts)
            radar_json = _radar_to_json(radar, now_ts=now_ts)
        except Exception:
            radar_json = None

        agy_json: Any = None
        try:
            agy_snap = _load_antigravity_snapshot(
                live=False,
                respect_disabled=True,
                probe_gcp=False,
            )
            if agy_snap is not None:
                agy_json = agy_mod.snapshot_to_dict(agy_snap)
        except Exception:
            agy_json = None

        rt = _probe_panel_runtime()
        policy, _ = _read_autoswitch_policy(_backup_dir())
        base_payload["codex"] = _codex_rows_to_json(codex_rows)
        base_payload["antigravity"] = agy_json
        base_payload["reset_radar"] = radar_json
        base_payload["panel"] = {
            "brand": APP_BRAND,
            "version": WIDGET_VERSION,
            "runtime_version": rt["runtime_version"],
            "status": rt["status"],
            "running": bool(rt["running"]),
            "pid": rt["pid"],
            "update_available": bool(rt["update_available"]),
            "latest_version": rt["latest_version"],
        }
        base_payload["policy"] = {
            "fable_guard": bool(rt["fable_guard"]),
            "autoswitch_enabled": bool(policy.get("enabled", False)),
            "strategy": str(policy.get("strategy") or "best"),
            "threshold": policy.get("threshold"),
            "weekly_threshold": policy.get("weeklyThreshold"),
            "model": policy.get("model"),
        }
        print(json.dumps(base_payload, indent=2))
        return rc

    rc = _run_cswap(["status", *args], show_banner=True)
    try:
        codex_rows = _collect_codex_quota_rows(now=now_ts)
        codex_lines = _format_status_codex_lines(codex_rows, now_ts=now_ts)
        if codex_lines:
            print()
            for ln in codex_lines:
                print(ln)
    except Exception:
        pass
    try:
        radar = _load_live_reset_radar(now=now_ts)
        line1, line2 = _format_status_radar_lines(radar)
        print()
        print(line1)
        print(line2)
    except Exception:
        pass
    try:
        agy_snap = _load_antigravity_snapshot(
            live=False,
            respect_disabled=True,
            probe_gcp=False,
        )
        agy_line = _format_status_antigravity_line(agy_snap)
        if agy_line:
            print(agy_line)
    except Exception:
        pass
    try:
        rt = _probe_panel_runtime()
        policy, _ = _read_autoswitch_policy(_backup_dir())
        print(_format_status_panel_footer(rt, policy))
    except Exception:
        pass
    return rc


def _cmd_version(args: list[str]) -> int:
    """Print Belkins Usage Panel version (and underlying runtime engine version when present)."""
    as_json = any(a in {"--json", "-j"} for a in args)
    raw_cswap = _installed_claude_swap_version()
    cswap_ver = updater.normalize_version(raw_cswap) if raw_cswap else None
    if as_json:
        print(
            json.dumps(
                {
                    "brand": APP_BRAND,
                    "version": WIDGET_VERSION,
                    "runtime_version": cswap_ver,
                },
                indent=2,
            )
        )
        return 0
    if cswap_ver:
        print(f"{APP_BRAND} v{WIDGET_VERSION} (runtime v{cswap_ver})")
    else:
        print(f"{APP_BRAND} v{WIDGET_VERSION}")
    return 0


def _maybe_print_update_notice(args: list[str]) -> None:
    """Print a single Belkins Usage Panel update notice to stderr on normal CLI runs."""
    try:
        if any(a in {"--json", "-j", "--raw", "-h", "--help"} for a in args):
            return
        cmd = args[0].lower() if args else ""
        if cmd in _UPDATE_NOTICE_SKIP_COMMANDS:
            return
        enabled = True
        try:
            enabled = bool(_widget_settings_store().get("update_check_enabled", True))
        except Exception:
            enabled = True
        cache_env = (os.environ.get("CC_USAGE_WIDGET_UPDATE_CHECK") or "").strip()
        cache_override = None if cache_env else (_data_home() / "update_check.json")
        info = updater.check_for_updates(
            enabled=enabled,
            cache_path=cache_override,
        )
        notice = updater.format_cli_update_notice(info)
        if notice:
            print(f"\n{DIM}{GOLD}{notice}{RESET}", file=sys.stderr)
    except Exception:
        pass


_COMPLETION_SUBCOMMANDS: dict[str, tuple[str, ...]] = {
    "bar": ("status", "on", "start", "off", "stop", "restart", "reload", "refresh", "logs", "open", "check-update"),
    "widget": ("status", "on", "start", "off", "stop", "restart", "reload", "refresh", "logs", "open", "check-update"),
    "menubar": ("status", "on", "start", "off", "stop", "restart", "reload", "refresh", "logs", "open", "check-update"),
    "codex": ("list", "status", "switch", "login", "add", "adopt", "enable", "disable", "alias", "best", "probe", "probe-refresh", "link"),
    "agy": ("status", "models", "key", "hook"),
    "antigravity": ("status", "models", "key", "hook"),
    "gemini": ("status", "models", "key", "hook"),
    "strategy": KNOWN_AUTOSWITCH_STRATEGIES,
    "strat": KNOWN_AUTOSWITCH_STRATEGIES,
    "fable-guard": ("on", "off", "status"),
    "fable": ("on", "off", "status"),
    "shim": ("on", "off", "status"),
    "hooks": ("on", "off", "status", "--with-memory-gate"),
    "setup": (
        "--apply",
        "--yes",
        "--dry-run",
        "--json",
        "--strategy",
        "--with-memory-gate",
        "--no-memory-gate",
        "--with-dialog-off",
        "--no-dialog-off",
        "--with-codex-auto",
        "--no-codex-auto",
        "--skip-runtime-update",
    ),
    "handoff": ("--install-skill", "--note", "--slot"),
    "account-dialog": ("on", "off", "status"),
    "doctor": ("--fix", "--json", "--strict"),
    "capacity": ("sessions", "tools", "why", "orphans", "leftovers", "stop", "end", "mcp", "tuning", "containers", "--json", "--force", "--yes", "--compare"),
    "cap": ("sessions", "tools", "why", "orphans", "leftovers", "stop", "end", "mcp", "tuning", "containers", "--json", "--force", "--yes", "--compare"),
    "machine": ("sessions", "tools", "why", "orphans", "leftovers", "stop", "end", "mcp", "tuning", "containers", "--json", "--force", "--yes", "--compare"),
    "worktrees": ("why", "trash", "--json", "--wait", "--all", "--group"),
    "room": ("--json", "--wait", "--max-age", "--for"),
    "apps": ("quit", "restart", "--json"),
    "dashboard": ("--no-open", "--path"),
    "update": ("--force", "--no-runtime"),
    "upgrade": ("--force", "--no-runtime"),
    "completions": ("zsh", "bash", "fish"),
    "uninstall": ("--purge-data",),
    "status": ("--json",),
    "resets": ("--json",),
    "version": ("--json",),
    "best": ("--dry-run",),
    "priority": ("--unset",),
    "claude": ("--no-share-history", "--share-history"),
}


def _render_completions(shell: str) -> str:
    """Generate clean shell completion script for ``zsh``, ``bash``, or ``fish``."""
    top_cmds = " ".join(_ALL_KNOWN_COMMANDS)
    if shell == "zsh":
        sub_cases = []
        for cmd_name, subs in sorted(_COMPLETION_SUBCOMMANDS.items()):
            joined = " ".join(subs)
            sub_cases.append(f"      {cmd_name}) compadd -- {joined} ;;")
        case_body = "\n".join(sub_cases)
        return "\n".join(
            [
                f"#compdef bswap belkins",
                f"# {APP_BRAND} ({WIDGET_VERSION}) zsh completions — eval \"$(bswap completions zsh)\"",
                "_bswap_complete() {",
                "  local -a top_cmds",
                f"  top_cmds=({top_cmds})",
                "  if (( CURRENT == 2 )); then",
                "    compadd -- $top_cmds",
                "    return",
                "  fi",
                "  case $words[2] in",
                case_body,
                "  esac",
                "}",
                "compdef _bswap_complete bswap belkins",
                "",
            ]
        )
    if shell == "bash":
        sub_cases = []
        for cmd_name, subs in sorted(_COMPLETION_SUBCOMMANDS.items()):
            joined = " ".join(subs)
            sub_cases.append(f'      {cmd_name}) COMPREPLY=( $(compgen -W "{joined}" -- "$cur") ); return 0 ;;')
        case_body = "\n".join(sub_cases)
        return "\n".join(
            [
                f"# {APP_BRAND} ({WIDGET_VERSION}) bash completions — eval \"$(bswap completions bash)\"",
                "_bswap_complete() {",
                '  local cur="${COMP_WORDS[COMP_CWORD]}"',
                '  if [[ $COMP_CWORD -eq 1 ]]; then',
                f'    COMPREPLY=( $(compgen -W "{top_cmds}" -- "$cur") )',
                "    return 0",
                "  fi",
                '  case "${COMP_WORDS[1]}" in',
                case_body,
                "  esac",
                "}",
                "complete -F _bswap_complete bswap belkins",
                "",
            ]
        )
    # fish
    lines = [
        f"# {APP_BRAND} ({WIDGET_VERSION}) fish completions — bswap completions fish | source",
    ]
    for bin_name in ("bswap", "belkins"):
        lines.append(
            f"complete -c {bin_name} -f -n '__fish_use_subcommand' -a '{top_cmds}'"
        )
        for cmd_name, subs in sorted(_COMPLETION_SUBCOMMANDS.items()):
            joined = " ".join(subs)
            lines.append(
                f"complete -c {bin_name} -f -n '__fish_seen_subcommand_from {cmd_name}' -a '{joined}'"
            )
    lines.append("")
    return "\n".join(lines)


def _cmd_completions(args: list[str]) -> int:
    """Emit shell completion definitions for ``zsh``, ``bash``, or ``fish``."""
    if any(a in {"-h", "--help", "help"} for a in args):
        print(
            f"{BOLD}Usage:{RESET} {ORANGE}bswap completions [zsh|bash|fish]{RESET}\n"
            f"  {DIM}Example (zsh):  eval \"$(bswap completions zsh)\"{RESET}\n"
            f"  {DIM}Example (bash): eval \"$(bswap completions bash)\"{RESET}\n"
            f"  {DIM}Example (fish): bswap completions fish | source{RESET}"
        )
        return 0
    if args:
        shell = args[0].strip().lower()
    else:
        shell_env = Path(os.environ.get("SHELL") or "zsh").name.lower()
        shell = shell_env if shell_env in {"zsh", "bash", "fish"} else "zsh"
    if shell not in {"zsh", "bash", "fish"}:
        print(
            f"{RED}✗ Unsupported shell {shell!r}. Choose from: zsh, bash, fish{RESET}",
            file=sys.stderr,
        )
        return 2
    sys.stdout.write(_render_completions(shell))
    return 0


def _cmd_uninstall(args: list[str]) -> int:
    """Delegate cleanly to ``uninstall.sh`` (supporting ``--purge-data``)."""
    if any(a in {"-h", "--help", "help"} for a in args):
        print(
            f"{BOLD}Usage:{RESET} {ORANGE}bswap uninstall [--purge-data]{RESET}\n"
            f"  {DIM}Removes LaunchAgent, venv, launchers, shims & runtime caches via uninstall.sh.{RESET}\n"
            f"  {DIM}--purge-data  Also delete credentials, history.sqlite & backups.{RESET}"
        )
        return 0
    forward: list[str] = []
    for arg in args:
        if arg == "--purge-data":
            forward.append(arg)
        else:
            print(
                f"{RED}✗ Unknown option for `bswap uninstall`: {arg!r}. Usage: bswap uninstall [--purge-data]{RESET}",
                file=sys.stderr,
            )
            return 2
    script = WIDGET_DIR / "uninstall.sh"
    if not script.is_file():
        print(f"{RED}✗ Uninstaller not found at {script}.{RESET}", file=sys.stderr)
        return 1
    return subprocess.run(["bash", str(script), *forward]).returncode


def _cmd_help() -> int:
    lo_5h = int(round(_threshold_floor("autoswitch.threshold")))
    _print_banner()
    print(f"{BOLD}Usage:{RESET} {ORANGE}bswap{RESET} [command]   (or {ORANGE}belkins{RESET} [command])")
    print()
    print(f"{BOLD}Fleet (Claude · Codex · Antigravity · Reset Radar):{RESET}")
    print(f"  {ORANGE}bswap status [--json]{RESET}      Unified Claude + Codex + Reset Radar + AGY + Panel & Policy status")
    print(f"  {ORANGE}bswap resets [--json]{RESET}      Unified Claude + Codex reset timeline, banked credits & advisor (aliases: schedule, calendar, unlocks)")
    print(f"  {ORANGE}bswap agy [status|models|key|hook]{RESET} Antigravity & Gemini models availability, 0600 API key & hook (aliases: antigravity, gemini)")
    print(f"  {ORANGE}bswap codex{RESET} [list|switch|login|add|enable|disable|alias|adopt|best|probe] Manage Codex accounts")
    print(f"  {ORANGE}bswap <slot|alias>{RESET}         Switch active Claude account to slot number or alias")
    print(f"  {ORANGE}bswap best [--dry-run]{RESET}     Switch to the healthiest Fable-safe, same-org & perishable-quota account")
    print(f"  {ORANGE}bswap list{RESET}                 List all registered Claude accounts")
    print(f"  {ORANGE}bswap login [slot]{RESET}         Sign in to a Claude account in an isolated profile without switching active login")
    print(f"  {ORANGE}bswap add{RESET} / {ORANGE}bswap remove <slot>{RESET} Register or remove a Claude slot from rotation")
    print(f"  {ORANGE}bswap enable|disable <s|a>{RESET} Enable or disable a Claude slot for auto-switch")
    print()
    print(f"{BOLD}Panel & System:{RESET}")
    print(f"  {ORANGE}bswap setup [--apply|--dry-run] [--json]{RESET}   One-command guided setup (shims, hooks, memory gate, handoff & strategy; Codex auto-switch only when asked)")
    print(f"  {ORANGE}bswap bar{RESET} [status|on|off|restart|reload|refresh|logs|open|check-update]  Control {APP_BRAND}")
    print(f"  {ORANGE}bswap dashboard [--no-open] [--path <file>]{RESET} Build fresh HTML Command Center & open in browser")
    print(f"  {ORANGE}bswap doctor [--fix] [--json] [--strict]{RESET}   Diagnose & auto-heal fleet, permissions, LaunchAgent & sessions")
    print(f"  {ORANGE}bswap capacity [sessions|tools|why] [--json]{RESET} How full this Mac is, who holds it & how many more sessions fit (aliases: cap, machine)")
    print(f"  {ORANGE}bswap capacity orphans [--json]{RESET} Developer processes nobody is waiting for, each with its token (alias: leftovers)")
    print(f"  {ORANGE}bswap capacity stop <token> [--force] [--yes]{RESET} Stop one leftover by its token, after it says what and why and asks")
    print(f"  {ORANGE}bswap capacity mcp [--json]{RESET} The MCP servers every session starts: sessions, memory and calls since yesterday")
    print(f"  {ORANGE}bswap capacity tuning [--json] [--compare DAYS]{RESET} Which habit fills this Mac, from three days of the panel's counters")
    print(f"  {ORANGE}bswap capacity containers [--json]{RESET} The containers inside the VM: memory, limits and whether the VM is too big")
    print(f"  {ORANGE}bswap room [--json] [--wait SECONDS] [--max-age SECONDS] [--for session|heavy|fanout:N]{RESET} Whether this Mac has room for one more agent, a heavy check or N more agents (exit 0 yes, 2 tight, 3 no, 4 unknown)")
    print(f"  {ORANGE}bswap worktrees [--json] [--wait SECONDS] [--all] [--group safe|yours|local|work|kept]{RESET} Git worktrees by what could be lost, and which may go to the Trash")
    print(f"  {ORANGE}bswap worktrees why <token>{RESET} Every rule for the Trash with its outcome for one folder")
    print(f"  {ORANGE}bswap worktrees trash <token>{RESET} Move one folder every rule allows to the Trash, after asking (no --yes)")
    print(f"  {ORANGE}bswap apps [--json]{RESET} The apps holding the most memory, and whether Quit and Restart are offered")
    print(f"  {ORANGE}bswap apps quit|restart <name>{RESET} Quit or restart one app by its name, after saying what stops and asking (no --yes)")
    print(f"  {ORANGE}bswap update{RESET} / {ORANGE}bswap upgrade{RESET} Pull latest {APP_BRAND} & runtime engine, refresh launchers/plist & restart")
    print(f"  {ORANGE}bswap version [--json]{RESET}     Show {APP_BRAND} & runtime version (aliases: --version, -V)")
    print(f"  {ORANGE}bswap completions [zsh|bash|fish]{RESET} Print shell completion script")
    print(f"  {ORANGE}bswap uninstall [--purge-data]{RESET} Uninstall {APP_BRAND} cleanly via uninstall.sh")
    print()
    print(f"{BOLD}Auto-Switch & Safety:{RESET}")
    print(f"  {ORANGE}bswap fable-guard [on|off|status]{RESET} Inspect or toggle Fable Guard (skip non-Fable Team/Pro seats)")
    print(f"  {ORANGE}bswap threshold [{lo_5h}..99]{RESET}   View or set live Claude 5h & weekly/Fable auto-switch threshold %")
    print(f"  {ORANGE}bswap model [all|Fable|off]{RESET} Configure per-model weekly auto-switch limits (default: `all`)")
    print(f"  {ORANGE}bswap strategy [best|weekly-first|consume-first|priority-consume-first]{RESET} Set auto-switch rotation strategy")
    print(f"  {ORANGE}bswap priority [slot] [0..1000|--unset]{RESET} List or set per-account priority tiers (auto-switch policy)")
    print(f"  {ORANGE}bswap claude [slot] [--no-share-history] [args]{RESET} Launch Claude Code in a Fable-safe org-locked profile")
    print(f"  {ORANGE}bswap shim [on|off|status]{RESET} Install/remove auto-isolating `claude` & `codex` CLI shims")
    print(f"  {ORANGE}bswap hooks [on|off|status] [--with-memory-gate]{RESET} Install/remove Claude Code PreCompact, SessionStart & Memory Gate hooks")
    print(f"  {ORANGE}bswap handoff <session> [--note <file>] [--slot <N>] [--install-skill]{RESET} Hand off a session cleanly to a fresh pinned slot")
    print(f"  {ORANGE}bswap account-dialog [on|off|status]{RESET} Opt-in toggle for CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG (>= 2.1.337)")
    print(f"  {ORANGE}bswap sessions{RESET} / {ORANGE}bswap fix-thinking{RESET} Inspect & restore live Claude Preserved-Thinking orgs")
    print(f"  {ORANGE}bswap unpin [dir]{RESET}          Remove workspace directory pin (defaults to current directory)")
    print()
    print(f"{BOLD}Companion & Cyber-Forge:{RESET}")
    print(f"  {ORANGE}bswap{RESET} / {ORANGE}bswap tui{RESET}          Launch interactive Mission Control TUI (Fleet, Codex, AGY, Panel, Vault, Raid)")
    print(f"  {ORANGE}bswap watch{RESET}                Launch live multi-account Watch monitor in TUI (with Reset Radar & AGY)")
    print(f"  {ORANGE}bswap evo{RESET} / {ORANGE}bswap dex{RESET}      Inspect 8-Stage Cyber-Forms, Boss Raid Arena & 14 Hall of Fame Trophies")
    print(f"  {ORANGE}bswap claim{RESET}                Claim your Daily Supply Crate (+150..300 CR & +15K..45K XP)")
    print(f"  {ORANGE}bswap raid [strikes]{RESET}       Attack the active Raid Boss for SparkCoins & Bonus XP")
    print(f"  {ORANGE}bswap morph <1..8|auto>{RESET}    Morph your active Companion into any unlocked Cyber-Form")
    print(f"  {ORANGE}bswap vault{RESET} / {ORANGE}bswap buy <item>{RESET} Open the 12-item Spark Vault & buy/equip/inject relics")
    print(f"  {ORANGE}bswap roi [monthly_usd]{RESET}    Show 30-day Subscription ROI & Prompt-Cache Scorecard")
    return 0


def _run_prompt_interactive(cmd: list[str]) -> int:
    """Run an interactive prompt command with inherited stdin/stdout and filtered stderr."""
    err_stream = sys.stderr
    proc = subprocess.Popen(
        cmd,
        stdin=None,
        stdout=None,
        stderr=subprocess.PIPE,
        text=True,
        errors="replace",
        bufsize=1,
    )

    def _drain_stderr() -> None:
        pipe = proc.stderr
        if pipe is None:
            return
        pending_blank: list[str] = []
        saw_notice = False
        try:
            for line in pipe:
                plain = _ANSI_RE.sub("", line).strip()
                if _UPSTREAM_UPDATE_NOTICE_RE.match(plain):
                    saw_notice = True
                    pending_blank.clear()
                    continue
                if not plain:
                    pending_blank.append(line)
                    continue
                if pending_blank:
                    for b_line in pending_blank:
                        err_stream.write(b_line)
                    pending_blank.clear()
                cleaned = sanitize_cswap_output(line, is_json=False)
                if cleaned:
                    err_stream.write(cleaned)
                err_stream.flush()
            if pending_blank and not saw_notice:
                for b_line in pending_blank:
                    err_stream.write(b_line)
                err_stream.flush()
        except Exception:
            pass

    reader = threading.Thread(
        target=_drain_stderr,
        name="bswap-stderr-filter",
        daemon=True,
    )
    reader.start()
    try:
        rc = proc.wait()
    except KeyboardInterrupt:
        try:
            proc.terminate()
        except Exception:
            pass
        rc = proc.wait()
    finally:
        reader.join(timeout=2.0)
        if proc.stderr is not None:
            try:
                proc.stderr.close()
            except Exception:
                pass
    return int(rc)


def _run_cswap(args: list[str], *, show_banner: bool = False) -> int:
    if show_banner:
        _print_banner()
    cswap_bin = _find_cswap()
    if cswap_bin is None:
        print(
            f"{RED}{APP_BRAND} runtime (`cswap`) not found. Install with: uv tool install claude-swap{RESET}",
            file=sys.stderr,
        )
        return 1

    cmd0 = args[0].lower() if args else ""
    if cmd0 in _TTY_PASSTHROUGH_COMMANDS:
        real_args = [] if cmd0 == "tui" else args
        return subprocess.run([str(cswap_bin), *real_args]).returncode

    if cmd0 in _PROMPT_INTERACTIVE_COMMANDS or cmd0 in _PROMPT_INTERACTIVE_FLAGS:
        return _run_prompt_interactive([str(cswap_bin), *args])

    is_json = "--json" in args
    proc = subprocess.run(
        [str(cswap_bin), *args],
        capture_output=True,
        text=True,
    )
    # The runtime's own colours go when ours do (RESET blanked = colour off for this process).
    plain = (lambda text: _ANSI_RE.sub("", text)) if not RESET else (lambda text: text)
    if proc.stdout:
        sys.stdout.write(plain(sanitize_cswap_output(proc.stdout, is_json=is_json)))
    if proc.stderr:
        cleaned_err = plain(sanitize_cswap_output(proc.stderr, is_json=False))
        if cleaned_err:
            sys.stderr.write(cleaned_err)
    return proc.returncode


_PASSTHROUGH_ACCOUNT_MUTATIONS: frozenset[str] = frozenset(
    {
        "enable",
        "disable",
        "add",
        "login",
        "add-token",
        "remove",
        "rm",
        "alias",
        "map",
        "swap",
        "move",
        "import",
        "import-usage",
    }
)


def _dispatch_command(args: list[str]) -> tuple[int, bool]:
    """Dispatch parsed CLI *args* and return ``(exit_code, allow_update_notice)``."""
    raw_cmd = args[0]
    cmd = raw_cmd.lower()

    if raw_cmd in {"-V", "--version"} or cmd == "version":
        return _cmd_version(args[1:]), True
    if cmd == "tui":
        return _run_belkins_tui(start="dashboard"), False
    if cmd == "watch" and len(args) == 1 and sys.stdin.isatty() and sys.stdout.isatty():
        return _run_belkins_tui(start="watch"), False
    if cmd == "status":
        return _cmd_status(args[1:]), True
    if cmd in {"resets", "schedule", "calendar", "unlocks"}:
        return _cmd_resets(args[1:]), True
    if cmd in {"agy", "antigravity", "gemini"}:
        return _cmd_agy(args[1:]), True
    if cmd == "best":
        return _cmd_best(args[1:]), True
    if cmd == "setup":
        return _cmd_setup(args[1:]), False
    if cmd in {"doctor", "diag", "diagnose", "health"}:
        return _cmd_doctor(args[1:]), True
    if cmd in {"capacity", "cap", "machine"}:
        return _cmd_capacity(args[1:]), True
    if cmd == "worktrees":
        return _cmd_worktrees(args[1:]), True
    if cmd == "room":
        # No update notice: agents poll this, and the notice may reach the network.
        return _cmd_room(args[1:]), False
    if cmd == "apps":
        return _cmd_apps(args[1:]), True
    if cmd in {"fable-guard", "fable_guard", "fableguard", "fable"}:
        return _cmd_fable_guard(args[1:]), True
    if cmd.isdigit():
        from . import accounts

        accounts.record_cli_switch_marker(_backup_dir(), args[0])
        rc = _run_cswap(["switch", args[0], *args[1:]], show_banner=True)
        if rc == 0:
            _notify_panel_wake(("accounts",))
        return rc, True
    if cmd == "switch":
        from . import accounts

        target_hint = args[1] if len(args) > 1 and args[1].isdigit() else "*"
        accounts.record_cli_switch_marker(_backup_dir(), target_hint)
        rc = _run_cswap(["switch", *args[1:]], show_banner=True)
        if rc == 0:
            _notify_panel_wake(("accounts",))
        return rc, True
    if cmd in {"-h", "--help", "help"}:
        return _cmd_help(), False
    if cmd in {"completions", "completion"}:
        return _cmd_completions(args[1:]), False
    if cmd == "uninstall":
        return _cmd_uninstall(args[1:]), False
    if cmd in {"evo", "dex", "trophies", "companion", "badges", "pokedex", "forms"}:
        return _cmd_dex(), True
    if cmd in {"claim", "daily", "crate", "drop"}:
        ok, msg = belkins_game.claim_daily_supply_drop()
        if ok:
            _notify_panel_wake(("game",))
        print(f"{GREEN if ok else GOLD}{msg}{RESET}\n")
        _print_banner()
        return 0, True
    if cmd in {"raid", "attack", "strike", "boss", "battle"}:
        return _cmd_raid(args[1:]), True
    if cmd in {"morph", "evolve", "stage"}:
        return _cmd_morph(args[1:]), True
    if cmd in {"vault", "shop", "mart", "store", "armory"}:
        return _cmd_shop(args[1:]), True
    if cmd in {"buy", "equip", "unequip", "feed", "inject", "use"}:
        return _cmd_shop(args), True
    if cmd in {"dashboard", "dash"}:
        return _cmd_dashboard(args[1:]), True
    if cmd in {"bar", "widget", "menubar"}:
        return _cmd_bar(args[1:]), True
    if cmd in {"update", "upgrade", "self-update"}:
        return _cmd_update(args[1:]), False
    if cmd == "codex":
        return _cmd_codex(args[1:]), True
    if cmd in {"claude", "isolate", "locked"}:
        return _cmd_claude_session(args[1:]), False
    if cmd in {"shim", "shims"}:
        return _cmd_shim(args[1:]), True
    if cmd in {"hooks", "hook"}:
        return _cmd_hooks(args[1:]), True
    if cmd == "handoff":
        return _cmd_handoff(args[1:]), False
    if cmd in {"account-dialog", "account_dialog", "account-dialog-off"}:
        return _cmd_account_dialog(args[1:]), True
    if cmd in {"roi", "value", "savings"}:
        return _cmd_roi(args[1:]), True
    if cmd in {"threshold", "thresh"}:
        return _cmd_threshold(args[1:]), True
    if cmd in {"model", "models"}:
        return _cmd_model(args[1:]), True
    if cmd in {"strategy", "strat"}:
        return _cmd_strategy(args[1:]), True
    if cmd in {"priority", "prio"}:
        return _cmd_priority(args[1:]), True
    if cmd in {"unpin", "unmap"}:
        return _cmd_unpin(args[1:]), True
    if cmd in {"sessions", "session", "thinking"}:
        return _cmd_sessions(args[1:]), True
    if cmd in {"fix-thinking", "sync-org", "restore-org"}:
        return _cmd_sessions(["--fix", *args[1:]]), True

    # Friendly typo suggestions before falling through to underlying cswap
    if cmd not in _ALL_KNOWN_COMMANDS and not raw_cmd.startswith("-"):
        matches = difflib.get_close_matches(cmd, _ALL_KNOWN_COMMANDS, n=2, cutoff=0.72)
        if matches:
            if matches[0] == "upgrade" and "update" not in matches:
                matches = ["upgrade", "update"]
            suggestions = " or ".join(f"`bswap {m}`" for m in matches[:2])
            print(
                f"{RED}✗ Unknown command '{raw_cmd}'. Did you mean {suggestions}?{RESET}",
                file=sys.stderr,
            )
            return 2, False

    rc = _run_cswap(args, show_banner=False)
    if rc == 0:
        if cmd in _PASSTHROUGH_ACCOUNT_MUTATIONS:
            _notify_panel_wake(("accounts",))
        elif cmd == "config" and len(args) >= 2 and args[1].lower() in {"set", "unset", "reset", "enable", "disable"}:
            _notify_panel_wake(("accounts", "settings"))
        elif cmd == "auto" and len(args) >= 2 and args[1].lower() in {"on", "off", "enable", "disable"}:
            _notify_panel_wake(("accounts", "settings"))
    return rc, True


def main(argv: list[str] | None = None) -> int:
    saved = _colours_off_unless_wanted()
    try:
        return _main(argv)
    finally:
        if saved is not None:
            globals().update(saved)


def _main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)

    # Bare `bswap` in an interactive terminal launches the full arrow-key TUI
    # (just like `cswap`), with both Claude account switching and Belkins submenus.
    if not args:
        if sys.stdin.isatty() and sys.stdout.isatty():
            return _run_belkins_tui(start="dashboard")
        rc = _cmd_status([])
        _maybe_print_update_notice(["status"])
        return rc

    rc, allow_notice = _dispatch_command(args)
    if allow_notice:
        _maybe_print_update_notice(args)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
