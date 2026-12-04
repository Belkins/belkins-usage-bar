"""Menu-bar icon + rich attributed menu rendering.

Two jobs, both deliberately cheap (SPEC 2.1):

1. :func:`status_icon` — an SF Symbol **template** image for the status item, so
   the menu bar shows a real icon that follows light/dark automatically instead
   of a text glyph. Costs one NSImage at startup.
2. :func:`account_block` / :func:`apply_attributed` — per-account multi-line
   rows with Unicode block bars and severity colour, mirroring ``cswap watch``.

A second vendor (SPEC-CODEX) adds **no** second bar renderer: a Codex quota
block is the same :func:`window_line` under a :func:`quota_header` instead of an
:func:`account_header`, so the two sections cannot drift apart in bar geometry,
severity thresholds or the ``(!)`` marker. The only genuinely new thing here is
:func:`window_minutes_label`, which turns a reported window *width* into its
name — ``10080`` -> ``weekly`` — so no caller has to hardcode the word.

Why this is not heavy: every figure rendered here is **already computed** by the
worker. This module does string formatting and builds one NSAttributedString per
account per repaint (3 accounts, twice a minute) — microseconds, no I/O, no
allocation that outlives the menu. Bars are plain text, not views, so there is
no per-frame drawing and nothing to invalidate.

Everything degrades: if pyobjc/AppKit is unavailable or a symbol is missing, the
caller falls back to the plain-text labels it already had.
"""

from __future__ import annotations

import datetime as dt
import re
import textwrap
from typing import Any, Iterable, Sequence

from .bridge import ns
from .contracts import ATTENTION_PCT

# Bars are drawn with block glyphs so they align in any monospaced font and
# cost nothing to render. Eighth-blocks give sub-cell resolution.
_FULL = "█"  # █
_EMPTY = "░"  # ░
_PARTIALS = ("", "▏", "▎", "▍", "▌", "▋", "▊", "▉")

BAR_WIDTH = 18

# Severity thresholds. Matches the palette in `cswap watch`: green while there
# is room, amber when it is getting close, red at the wall.
WARN_PCT = 70.0
CRIT_PCT = 90.0


def bar(pct: float | None, width: int = BAR_WIDTH) -> str:
    """``████████░░░░░░░░`` for *pct* (0-100). ``None`` renders as all-empty.

    Sub-cell precision via eighth-block glyphs, so 3% on an 18-cell bar is a
    visible sliver rather than nothing.
    """
    if pct is None:
        return _EMPTY * width
    clamped = max(0.0, min(100.0, float(pct)))
    eighths = int(round(clamped / 100.0 * width * 8))
    full, rem = divmod(eighths, 8)
    full = min(full, width)
    out = _FULL * full
    if rem and full < width:
        out += _PARTIALS[rem]
    return out.ljust(width, _EMPTY)


def severity(pct: float | None) -> str:
    """``"ok" | "warn" | "crit"`` — the colour bucket for *pct*."""
    if pct is None:
        return "ok"
    if pct >= CRIT_PCT:
        return "crit"
    if pct >= WARN_PCT:
        return "warn"
    return "ok"


# Window widths that have a name rather than a number. Anything else is
# rendered as a duration, so an unfamiliar width is still legible.
_MINUTES_PER_HOUR = 60
_MINUTES_PER_DAY = 1_440
_MINUTES_PER_WEEK = 10_080
_NAMED_WINDOWS = {
    _MINUTES_PER_HOUR: "hourly",
    _MINUTES_PER_DAY: "daily",
    _MINUTES_PER_WEEK: "weekly",
}


def window_minutes_label(minutes: float | int | None) -> str:
    """Name a quota window from its **width**: ``10080`` -> ``"weekly"``.

    The Codex quota record reports ``rate_limits.primary.window_minutes``, and
    the menu must say what that window *is*. Deriving the word here rather than
    writing ``"weekly"`` at the call site is the difference between a widget
    that keeps telling the truth when OpenAI ships a second window and one that
    silently mislabels a 5-hour bar as a week (SPEC-CODEX 1, and the
    ``CODEX_WINDOW_MINUTES_WEEKLY`` note in ``contracts``).

    ``60`` / ``1440`` / ``10080`` get their names; everything else gets a
    compact duration (``300`` -> ``"5h"``, ``20160`` -> ``"2w"``, ``90`` ->
    ``"90m"``). ``None`` or a non-positive width yields ``""`` — an unreported
    window has no name and the caller must not invent one.
    """
    try:
        total = int(minutes)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return ""
    if total <= 0:
        return ""
    named = _NAMED_WINDOWS.get(total)
    if named is not None:
        return named
    for size, suffix in (
        (_MINUTES_PER_WEEK, "w"),
        (_MINUTES_PER_DAY, "d"),
        (_MINUTES_PER_HOUR, "h"),
    ):
        if total % size == 0:
            return f"{total // size}{suffix}"
    return f"{total}m"


TITLE_RESET_GLYPH = "↺"
"""Marks a countdown to a reset in the menu bar. One glyph, no word: the bar
has no room for "resets in", and the arrow is the shape the account rows
already use for the same fact."""

TITLE_RESET_NOW = f"{TITLE_RESET_GLYPH}now"
"""Replaces the ``↺<duration>`` countdown when the ACTIVE Codex account is
capped and holds a reset credit it can use right now (design wave 2). Four
characters: the whole :data:`TITLE_RESET_SUFFIX_MAX` budget, never more."""

TITLE_RESET_SUFFIX_MAX = 4
"""Hard ceiling on the width :func:`title_reset_suffix` may add to the title.

The title measures 187 pt today and every component competes for the same bar.
Four characters is the whole budget for "and when does it reopen", which is why
the duration below is ONE unit and the glyph carries no space."""


COMPACT_TITLE_SEPARATOR = "\u00b7"
"""Joins the vendor initials in the compact title: ``V\u00b7C``.

A middle dot, not a slash: the slash already separates the two *figures*, and
one glyph doing both jobs made ``V/C 100/100`` read as four numbers."""

COMPACT_TITLE_MAX = 12
"""Hard ceiling on :func:`compact_title`'s output (roadmap 16).

The full title runs to five components and 187 pt; compact exists for a menu
bar that has no room for it. Worst case here is ``V\u00b7C 100/100`` \u2014 11
characters \u2014 and the budget is checked by a test rather than trusted,
because every previous title widening was also "just two more characters"."""


def compact_title(figures: Sequence[tuple[str, str]]) -> str:
    """``"V\u00b7C 100/100"`` \u2014 initials, then their figures, in one order.

    *figures* is ``(initial, figure)`` per vendor, already formatted by the
    caller: this module has no opinion about rounding, and reusing the caller's
    ``format_pct`` is what keeps the compact title from disagreeing with the
    menu about 99.5%.

    The initials come first as a group so the reader learns the column order
    once (``V\u00b7C`` \u2192 Claude then Codex) and then reads two bare
    numbers, instead of scanning ``V100 C100`` for where one figure ends and
    the next letter begins. One vendor renders ``"V 100"``; none renders ``""``,
    and the caller decides what an empty title means (an icon-only status item,
    per ``render_title``).

    A *figure* may be any short string, not only a percentage \u2014 ``"\u26a0"``
    is what the caller passes when a standing verdict has REPLACED the number
    (SPEC 4.3): the compact title must never be the one surface that keeps
    showing a percentage for an account that cannot report one.
    """
    pairs = [(initial, figure) for initial, figure in figures if initial and figure]
    if not pairs:
        return ""
    initials = COMPACT_TITLE_SEPARATOR.join(initial for initial, _figure in pairs)
    values = "/".join(figure for _initial, figure in pairs)
    return f"{initials} {values}"


def coarse_duration(seconds: float) -> str:
    """``"4d"`` / ``"18h"`` / ``"35m"`` — one unit, at most three characters.

    The menu-bar twin of the two-unit countdown the menu rows use (``"1d 4h"``,
    ``codex_accounts._format_duration``), which can afford a second unit
    because a menu row is wider than a status item. Rounding is DOWN, so a
    countdown never claims more time than was reported; ``"<1m"`` is the floor
    and ``"99d"`` the ceiling — no rate-limit window is remotely that wide, so
    the clamp exists only to stop a junk epoch widening the bar.
    """
    total = int(max(0.0, seconds))
    if total >= 86_400:
        return f"{min(99, total // 86_400)}d"
    if total >= 3_600:
        return f"{total // 3_600}h"
    if total >= 60:
        return f"{total // 60}m"
    return "<1m"


def wrap_note(text: str, width: int) -> list[str]:
    """*text* as menu lines of at most *width* characters, cut between words.

    A note that fits comes back as its one line, unchanged. A longer one is
    wrapped instead of sliced: a slice at *width* cut the SMC-4 cold-429 note
    mid-sentence and took its remedy (the ``cswap add`` / ``cswap remove``
    commands) with it. The remedy after the first `` — `` starts its own line,
    so the statement of what is wrong stays whole on the first.
    """
    width = max(1, int(width))
    if len(text) <= width:
        return [text]
    head, dash, rest = text.partition(" — ")
    parts = [head, f"— {rest}"] if dash else [head]
    lines: list[str] = []
    for part in parts:
        lines.extend(
            textwrap.wrap(part, width, break_long_words=True, break_on_hyphens=False)
            or [part[:width]]
        )
    return lines


def title_reset_suffix(reset_at: float | None, now: float) -> str:
    """``"↺4d"`` for the menu bar, or ``""`` when there is no reported reset.

    Never longer than :data:`TITLE_RESET_SUFFIX_MAX`, and never a lone glyph:
    an arrow with no duration would say "something resets" without saying when,
    which is decoration rather than information (SPEC 4.3). A reset already in
    the past yields ``""`` too — the caller's window is then overdue, and the
    menu row is where that is explained.
    """
    if reset_at is None:
        return ""
    remaining = reset_at - now
    if remaining <= 0:
        return ""
    suffix = f"{TITLE_RESET_GLYPH}{coarse_duration(remaining)}"
    return suffix if len(suffix) <= TITLE_RESET_SUFFIX_MAX else ""


def fleet_reset_label(reset_at: float | None, now: float) -> str:
    """``"09:00"`` today, ``"Sat 09:00"`` inside the week, ``"Sep 15 09:00"``
    beyond it — the fleet line's "when does the next room open".

    A weekday is the right unit for a weekly window: "Sat 09:00" is how a
    person plans around a reset four days out, while a bare clock would read as
    today and a full date is noise inside the same week. Past seven days the
    date returns, because "Sat" would then name the wrong Saturday. ``None`` —
    a window whose reset the source did not report — renders ``""``; the caller
    must not substitute a guess.

    A reset **already in the past** renders ``""`` too, exactly as
    :func:`title_reset_suffix` does. A capped row whose epoch has passed and
    whose source has not yet re-read is a window that is overdue, not one that
    opens on Saturday: printing the stale instant would put "next Sat 09:00"
    over a Saturday that has been and gone, which is the one thing a "when does
    the next room open" line must never say (SPEC 4.3 — no invented number, and
    a stale one is invented by omission).
    """
    if reset_at is None:
        return ""
    if reset_at <= now:
        return ""
    try:
        when = dt.datetime.fromtimestamp(reset_at)
        today = dt.datetime.fromtimestamp(now).date()
    except (OSError, OverflowError, ValueError):  # pragma: no cover - absurd epoch
        return ""
    days = (when.date() - today).days
    if days == 0:
        return when.strftime("%H:%M")
    if 0 < days < 7:
        return f"{when:%a} {when:%H:%M}"
    return f"{when:%b} {when.day} {when:%H:%M}"


RESET_MARK_OVERDUE = f"{TITLE_RESET_GLYPH} overdue"
"""A reset instant that has already passed: the window is overdue, not
reopening at a time we could print (the expired-window vocabulary)."""


def reset_mark(reset_at: float | None, now: float) -> str:
    """``"↺ 14:50"`` / ``"↺ Thu 20:25"`` / ``"↺ Oct 2 10:49"`` — the ONE reset
    format the glance menu uses on every surface (design wave 2, spec §3).

    Built on :func:`fleet_reset_label`, so a reset reads the same on a row, a
    section header and a card. ``None`` — a reset the source did not report —
    is ``""``: the caller omits the note and nothing invents a time (SPEC 4.3).
    A reset already in the past is :data:`RESET_MARK_OVERDUE`. The time is kept
    even beyond a week (the brief's example ``↺ Oct 1`` dropped it): a weekly
    window's hour matters and one formatter serves every surface.
    """
    if reset_at is None:
        return ""
    if reset_at <= now:
        return RESET_MARK_OVERDUE
    label = fleet_reset_label(reset_at, now)
    return f"{TITLE_RESET_GLYPH} {label}" if label else ""


PLAN_LABELS: dict[str, str] = {
    "pro": "Pro",
    "self_serve_business_prolite": "Business",
    "claude_max_20x": "Max 20x",
    "claude_team": "Team",
}
"""Display names for the plan strings the Codex endpoint and claude-swap's
stored Claude logins have actually been seen to carry (UX-9; the Claude pair
2026-09-30). Only OBSERVED values are mapped: an opaque slug such as
``self_serve_business_prolite`` renamed from a guess would be wrong. Claude's
own ``claude_<plan>[_<N>x]`` slugs are the exception - they name the plan, so
:func:`plan_label` spells them by rule. Anything else is printed verbatim."""

_CLAUDE_PLAN_RE = re.compile(r"^claude_([a-z]+(?:_[a-z]+)*)(?:_(\d+x))?$")


def plan_label(raw: str | None) -> str:
    """``"pro"`` -> ``"Pro"``, ``"self_serve_business_prolite"`` -> ``"Business"``,
    ``"claude_max_5x"`` -> ``"Max 5x"``, ``"claude_team_premium"`` -> ``"Team
    Premium"``; anything else verbatim; ``None``/empty -> ``""``."""
    if not raw:
        return ""
    if raw in PLAN_LABELS:
        return PLAN_LABELS[raw]
    match = _CLAUDE_PLAN_RE.match(raw)
    if match:
        words = " ".join(word.capitalize() for word in match.group(1).split("_"))
        return f"{words} {match.group(2)}" if match.group(2) else words
    return raw


# --------------------------------------------------------------------------
# AppKit-dependent parts. Imported lazily and never fatal.
# --------------------------------------------------------------------------


def _appkit() -> Any | None:
    try:
        import AppKit  # noqa: PLC0415
    except Exception:
        return None
    return AppKit


ICON_STYLE_SYMBOLS: dict[str, tuple[str, ...]] = {
    "bolt": ("bolt.fill", "bolt.horizontal.fill"),
    "bars": ("chart.bar.fill", "chart.bar"),
    "flame": ("flame.fill", "flame"),
    "cpu": ("gamecontroller.fill", "arcade.stick.console.fill", "shield.lefthalf.filled"),
    "game": ("gamecontroller.fill", "arcade.stick.console.fill", "crown.fill"),
    "crown": ("crown.fill", "crown", "star.fill"),
    "shield": ("shield.lefthalf.filled", "bolt.shield.fill", "shield.fill"),
    "sparkles": ("sparkles", "wand.and.stars", "star.fill"),
    "arrows": ("arrow.left.arrow.right", "arrow.triangle.2.circlepath"),
}


def companion_sprite_icon(stage_num: int = 1, *, mono: bool = False) -> Any | None:
    """Render the active Belkins Companion 14x14 pixel sprite as a menu-bar NSImage."""
    AppKit = _appkit()
    if AppKit is None:
        return None
    try:
        from .belkins_game import EVOLUTION_LINE, load_game_save
    except Exception:
        return status_icon()

    idx = max(0, min(len(EVOLUTION_LINE) - 1, int(stage_num or 1) - 1))
    stage = EVOLUTION_LINE[idx]
    grid = stage.sprite
    if not grid:
        return status_icon()

    shiny = False
    if not mono:
        try:
            shiny = "shiny_core" in (load_game_save().get("equipped") or ())
        except Exception:
            shiny = False

    if shiny:
        b_rgb = (245 / 255.0, 196 / 255.0, 48 / 255.0)
        a_rgb = (224 / 255.0, 242 / 255.0, 254 / 255.0)
        c_rgb = (192 / 255.0, 132 / 255.0, 252 / 255.0)
        s_rgb = (56 / 255.0, 189 / 255.0, 248 / 255.0)
        o_rgb = (54 / 255.0, 46 / 255.0, 82 / 255.0)
    else:
        b_rgb = tuple(v / 255.0 for v in stage.body_rgb)
        a_rgb = tuple(v / 255.0 for v in stage.accent_rgb)
        c_rgb = tuple(v / 255.0 for v in stage.crest_rgb)
        s_rgb = tuple(v / 255.0 for v in stage.spark_rgb)
        o_rgb = (0.14, 0.16, 0.24)

    rows = len(grid)
    cols = len(grid[0]) if rows else 14
    size = 16.0
    px = 1.05
    ox = (size - cols * px) / 2.0
    oy = (size - rows * px) / 2.0
    try:
        image = AppKit.NSImage.alloc().initWithSize_(AppKit.NSMakeSize(size, size))
        image.lockFocus()
        try:
            for r_idx, row_str in enumerate(reversed(grid)):
                for c_idx, ch in enumerate(row_str):
                    if ch == ".":
                        continue
                    if mono:
                        if ch == "E":
                            continue
                        col = AppKit.NSColor.blackColor()
                    elif ch == "O":
                        col = AppKit.NSColor.colorWithSRGBRed_green_blue_alpha_(*o_rgb, 1.0)
                    elif ch == "B":
                        col = AppKit.NSColor.colorWithSRGBRed_green_blue_alpha_(*b_rgb, 1.0)
                    elif ch == "A":
                        col = AppKit.NSColor.colorWithSRGBRed_green_blue_alpha_(*a_rgb, 1.0)
                    elif ch == "C":
                        col = AppKit.NSColor.colorWithSRGBRed_green_blue_alpha_(*c_rgb, 1.0)
                    elif ch == "S":
                        col = AppKit.NSColor.colorWithSRGBRed_green_blue_alpha_(*s_rgb, 1.0)
                    elif ch == "E":
                        col = AppKit.NSColor.colorWithSRGBRed_green_blue_alpha_(1.0, 1.0, 1.0, 1.0)
                    else:
                        continue
                    col.setFill()
                    rect = AppKit.NSMakeRect(ox + c_idx * px, oy + r_idx * px, px + 0.12, px + 0.12)
                    AppKit.NSBezierPath.fillRect_(rect)
        finally:
            image.unlockFocus()
        image.setTemplate_(bool(mono))
        return image
    except Exception:
        return status_icon()


def game_crest_status_icon() -> Any | None:
    """Render a 16x16pt luxury Game Controller + Sovereign Crown Crest template NSImage."""
    AppKit = _appkit()
    if AppKit is None:
        return None
    try:
        w, h = 16.0, 16.0
        image = AppKit.NSImage.alloc().initWithSize_(AppKit.NSMakeSize(w, h))
        image.lockFocus()
        try:
            col = AppKit.NSColor.blackColor()
            col.setFill()
            col.setStroke()

            # 1. Sovereign Crown / Mecha Crest along top ridge (y: 11.0 -> 14.8)
            crown = AppKit.NSBezierPath.bezierPath()
            crown.moveToPoint_(AppKit.NSMakePoint(3.4, 10.6))
            crown.lineToPoint_(AppKit.NSMakePoint(2.6, 13.8))
            crown.lineToPoint_(AppKit.NSMakePoint(5.6, 11.9))
            crown.lineToPoint_(AppKit.NSMakePoint(8.0, 14.9))
            crown.lineToPoint_(AppKit.NSMakePoint(10.4, 11.9))
            crown.lineToPoint_(AppKit.NSMakePoint(13.4, 13.8))
            crown.lineToPoint_(AppKit.NSMakePoint(12.6, 10.6))
            crown.closePath()
            crown.fill()

            # 2. Sleek Gamepad Body + Ergonomic Grips (y: 1.6 -> 11.0)
            body = AppKit.NSBezierPath.bezierPath()
            body.moveToPoint_(AppKit.NSMakePoint(3.6, 10.8))
            body.lineToPoint_(AppKit.NSMakePoint(12.4, 10.8))
            # Right shoulder & grip
            body.curveToPoint_controlPoint1_controlPoint2_(
                AppKit.NSMakePoint(14.9, 4.2),
                AppKit.NSMakePoint(14.5, 10.8),
                AppKit.NSMakePoint(15.3, 7.2),
            )
            body.curveToPoint_controlPoint1_controlPoint2_(
                AppKit.NSMakePoint(11.4, 2.0),
                AppKit.NSMakePoint(14.6, 2.0),
                AppKit.NSMakePoint(12.5, 1.4),
            )
            # Bottom arch between grips
            body.lineToPoint_(AppKit.NSMakePoint(10.0, 4.6))
            body.lineToPoint_(AppKit.NSMakePoint(6.0, 4.6))
            # Left grip & shoulder
            body.lineToPoint_(AppKit.NSMakePoint(4.6, 2.0))
            body.curveToPoint_controlPoint1_controlPoint2_(
                AppKit.NSMakePoint(1.1, 4.2),
                AppKit.NSMakePoint(3.5, 1.4),
                AppKit.NSMakePoint(1.4, 2.0),
            )
            body.curveToPoint_controlPoint1_controlPoint2_(
                AppKit.NSMakePoint(3.6, 10.8),
                AppKit.NSMakePoint(0.7, 7.2),
                AppKit.NSMakePoint(1.5, 10.8),
            )
            body.closePath()
            body.fill()

            # 3. Crisp Negative-Space Cutouts (D-Pad + Action Buttons + Crown Seam)
            ctx = AppKit.NSGraphicsContext.currentContext()
            old_op = ctx.compositingOperation()
            ctx.setCompositingOperation_(AppKit.NSCompositingOperationDestinationOut)

            # Crown separator seam
            AppKit.NSBezierPath.fillRect_(AppKit.NSMakeRect(4.0, 10.55, 8.0, 0.85))

            # Left D-Pad cross cutout
            AppKit.NSBezierPath.fillRect_(AppKit.NSMakeRect(2.7, 7.1, 3.3, 1.15))
            AppKit.NSBezierPath.fillRect_(AppKit.NSMakeRect(3.78, 6.02, 1.15, 3.3))

            # Right A/B action button cutouts
            btn_a = AppKit.NSBezierPath.bezierPathWithOvalInRect_(
                AppKit.NSMakeRect(11.2, 7.8, 1.45, 1.45)
            )
            btn_a.fill()
            btn_b = AppKit.NSBezierPath.bezierPathWithOvalInRect_(
                AppKit.NSMakeRect(9.5, 6.2, 1.45, 1.45)
            )
            btn_b.fill()

            ctx.setCompositingOperation_(old_op)
        finally:
            image.unlockFocus()
        image.setTemplate_(True)
        return image
    except Exception:
        return status_icon(("gamecontroller.fill", "crown.fill"))


# Keep backwards-compatible alias if any caller imports clean_mac_status_icon
clean_mac_status_icon = game_crest_status_icon


def status_icon_for_style(style: str = "bolt", *, stage_num: int = 1) -> Any | None:
    """Resolve the status-bar NSImage for the chosen ``title_icon_style``."""
    if style == "none":
        return None
    if style in ("cpu", "game"):
        return game_crest_status_icon()
    if style == "companion":
        return companion_sprite_icon(stage_num, mono=False)
    if style == "companion_mono":
        return companion_sprite_icon(stage_num, mono=True)
    symbols = ICON_STYLE_SYMBOLS.get(style, ICON_STYLE_SYMBOLS["bolt"])
    return status_icon(symbols)


def status_icon(symbols: Sequence[str] = ()) -> Any | None:
    """A template NSImage for the status item, or ``None`` to keep text.

    Tries each SF Symbol in turn — symbol availability is macOS-version
    dependent, so the first that resolves wins. ``setTemplate_(True)`` is what
    makes it invert correctly on a light vs dark menu bar.
    """
    AppKit = _appkit()
    if AppKit is None:
        return None
    # Order matters: EVERY one of these resolves on macOS 15+, so the first
    # entry is what ships. Chosen for legibility at 17 pt in the menu bar —
    # `gauge.with.dots.needle.33percent` resolves fine but renders as an
    # unrecognisable box-with-a-line at that size. Three ascending bars read
    # instantly and match what the dropdown shows.
    candidates = tuple(symbols) or (
        "bolt.fill",
        "chart.bar.fill",
        "chart.bar",
        "speedometer",
        "gauge",
        "bolt.horizontal.fill",
    )
    getter = getattr(AppKit.NSImage, "imageWithSystemSymbolName_accessibilityDescription_", None)
    if getter is None:  # pre-11.0; no SF Symbols
        return None
    for name in candidates:
        try:
            image = getter(name, "Belkins usage")
        except Exception:
            image = None
        if image is not None:
            try:
                image.setTemplate_(True)
                image.setSize_(AppKit.NSMakeSize(14.5, 14.5))
            except Exception:
                pass
            return image
    return None


def _color(kind: str) -> Any | None:
    AppKit = _appkit()
    if AppKit is None:
        return None
    try:
        if kind == "crit":
            return AppKit.NSColor.systemRedColor()
        if kind == "warn":
            return AppKit.NSColor.systemOrangeColor()
        if kind == "dim":
            return AppKit.NSColor.secondaryLabelColor()
        if kind == "accent":
            return AppKit.NSColor.controlAccentColor()
        if kind == "good":
            # Green is RESERVED for the one positive signal the menu has: a
            # reset credit that is usable right now (design wave 2). A healthy
            # percentage is not news, so it draws in the ordinary label colour.
            return AppKit.NSColor.systemGreenColor()
        # "ok" and any unknown kind: the label colour, which follows light/dark.
        return AppKit.NSColor.labelColor()
    except Exception:
        return None


def _mono_font(size: float = 12.0, bold: bool = False) -> Any | None:
    AppKit = _appkit()
    if AppKit is None:
        return None
    try:
        weight = AppKit.NSFontWeightBold if bold else AppKit.NSFontWeightRegular
        return AppKit.NSFont.monospacedSystemFontOfSize_weight_(size, weight)
    except Exception:
        try:
            return AppKit.NSFont.userFixedPitchFontOfSize_(size)
        except Exception:
            return None


def attributed(segments: Iterable[tuple[str, str | None]]) -> Any | None:
    """Build one NSAttributedString from ``(text, colour_kind)`` segments.

    A monospaced font is applied to the whole string so columns line up. Returns
    ``None`` when AppKit is unavailable, so callers keep their plain label.
    """
    AppKit = _appkit()
    if AppKit is None:
        return None
    try:
        out = AppKit.NSMutableAttributedString.alloc().init()
        font = _mono_font()
        # A little leading stops a 4-line block reading as a wall of text; the
        # head indent keeps wrapped/continuation lines under the first column.
        para = None
        try:
            para = AppKit.NSMutableParagraphStyle.alloc().init()
            para.setLineSpacing_(2.0)
            para.setParagraphSpacing_(3.0)
        except Exception:
            para = None
        for text, kind in segments:
            if not text:
                continue
            attrs: dict[Any, Any] = {}
            if font is not None:
                attrs[AppKit.NSFontAttributeName] = font
            if para is not None:
                attrs[AppKit.NSParagraphStyleAttributeName] = para
            col = _color(kind) if kind else None
            if col is not None:
                attrs[AppKit.NSForegroundColorAttributeName] = col
            out.appendAttributedString_(
                AppKit.NSAttributedString.alloc().initWithString_attributes_(ns(text), attrs)
            )
        return out
    except Exception:
        return None


def apply_attributed(menu_item: Any, segments: Iterable[tuple[str, str | None]]) -> bool:
    """Set an attributed title on a ``rumps.MenuItem``. ``True`` if it took.

    Reaches the underlying NSMenuItem through rumps' ``_menuitem``; if that
    attribute ever goes away the plain title already set on the item stands.
    """
    string = attributed(segments)
    if string is None:
        return False
    native = getattr(menu_item, "_menuitem", None)
    if native is None:
        return False
    try:
        native.setAttributedTitle_(string)
        return True
    except Exception:
        return False


def bar_pct_text(pct: float | None) -> str:
    """``" 27%"`` — the right-aligned figure beside a bar, ``"  --"`` for None.

    "100%" is reserved for pct >= 100 (same boundary-honesty rule as
    contracts.format_pct): the engine's at-limit escape can land on a 99.x%
    account, and a rounded-up 100% here contradicted that switch.
    """
    if pct is None:
        return "  --"
    if pct < 100 and round(pct) >= 100:
        return f"{99:>3d}%"
    return f"{pct:>3.0f}%"


def window_line(
    label: str,
    pct: float | None,
    note: str = "",
    label_width: int = 5,
    note_column: int = 0,
    ahead: bool | None = None,
    expired: bool = False,
) -> list[tuple[str, str | None]]:
    """One window row: ``  5h    ████░░░░   27%  resets 54m``.

    The bar and the percentage carry the severity colour; the label and the
    trailing note stay dimmed so the eye lands on the number. An exhausted
    window gets a ``(!)`` so it reads at a glance even in greyscale — colour
    alone is not an accessible signal.

    The ``(!)`` boundary is :data:`~cc_usage_widget.contracts.ATTENTION_PCT`
    (100), the one the title, the Switch account submenu and the VoiceOver
    label already use; until 2026-09-25 this line marked it at
    :data:`CRIT_PCT` (90), so one account read "at limit" here and fine one
    row away. The colour still turns red at :data:`CRIT_PCT` — that is the
    early warning, the marker is the wall.

    *expired* means the window's reset instant has already passed
    (``AccountRow.expired_windows``): the figure describes a window that has
    ENDED, so the whole line renders dimmed and the live ``(!)``/severity
    treatment is withheld — a dead window must not shout "you are capped now"
    (its note carries the ``resets overdue (…)`` explanation instead).

    *label_width* and *note_column* are passed in by the caller so every
    account lines up on one vertical edge, rather than each block aligning only
    with itself.
    """
    kind = "dim" if expired else severity(pct)
    pct_text = bar_pct_text(pct)
    marker = (
        "  (!)" if not expired and pct is not None and pct >= ATTENTION_PCT else ""
    )
    segs: list[tuple[str, str | None]] = [
        (f"   {label:<{label_width}} ", "dim"),
        (bar(pct), kind),
        (f" {pct_text}", kind),
    ]
    if marker:
        segs.append((marker, "crit"))
    if note:
        # Pad so notes start in the same column on every row, with or without
        # a (!) marker ahead of them.
        pad = max(2, note_column - len(marker))
        segs.append((" " * pad + note, "dim"))
    if ahead is True:
        # Amber, not dim: burning faster than the window refills is the one
        # thing on this row that predicts a future problem.
        segs.append(("  (ahead of pace)", "warn"))
    return segs


def account_header(
    slot: int | str,
    name: str,
    email: str,
    is_active: bool,
    age_note: str = "",
) -> list[tuple[str, str | None]]:
    """``1  main (jane@work.com)   ● active``, ``2  vlad (…)   · 3m old``.

    *age_note* is appended for the active slot too (2026-09-25): the active
    slot is the one whose ``⚠ relogin`` matters most, and dropping it there
    left the bars below reading as live. The caller decides what goes in it —
    the app does not pass a mere staleness age for the active slot, so a
    healthy active header is byte-for-byte what it was.
    """
    segs: list[tuple[str, str | None]] = [
        (f"{slot}  ", "dim"),
        (name, "accent" if is_active else None),
        (f" ({email})", "dim"),
    ]
    if is_active:
        segs.append(("   ● active", "accent"))
    if age_note:
        segs.append((f"   · {age_note}", "dim"))
    return segs


NOTE_KIND_COLORS: dict[str, str] = {"info": "dim", "warn": "warn", "crit": "crit"}
"""``AccountRow.attention_kind`` -> the colour kind :func:`_color` understands.

The mapping is the whole reason ``attention_kind`` exists beside
``attention_note`` (SPEC-CODEX 6): a reworded note once silently lost its
colour, so nothing here may classify on the prose. An unknown or empty kind
falls back to ``dim``, which is exactly how the pre-SPEC-CODEX-6 age note was
already drawn — so a header that carries no kind renders byte-for-byte as
before."""


def quota_header(
    label: str,
    plan: str = "",
    note: str = "",
    *,
    active: bool = False,
    note_kind: str = "",
) -> list[tuple[str, str | None]]:
    """``Codex (pro) · active   · relogin in 1d 4h`` — a read-only quota heading.

    Still deliberately unlike :func:`account_header`: no slot number, no email,
    and never the ``accent``/``● active`` treatment. A quota row is not a
    switch target (SPEC-CODEX 4/6 — ``switchable`` is False on every one of
    them), and the one visual promise this menu makes is that accent means
    "this is the account you are on". The block below it is drawn with the same
    :func:`window_line`, so the bars, the severity colours and the ``(!)``
    marker are shared, not re-implemented.

    *active* marks the login the Codex CLI is using right now (SPEC-CODEX 6,
    ``~/.codex/auth.json`` ``tokens.account_id``). It renders **dim**, not
    accent, precisely because it is a statement of fact about another process
    and not an invitation to click: four Codex rows are live at once and only
    one of them is the one Codex would spend against.

    *note* is either a staleness age or a standing sentinel that has REPLACED
    the figures (SPEC 4.3); *note_kind* colours it through
    :data:`NOTE_KIND_COLORS` and nothing else reads the wording. Defaults keep
    every existing call byte-for-byte: no marker, dim note.
    """
    segs: list[tuple[str, str | None]] = [(label, None)]
    if plan:
        segs.append((f" ({plan})", "dim"))
    if active:
        segs.append((" · active", "dim"))
    if note:
        segs.append((f"   · {note}", NOTE_KIND_COLORS.get(note_kind, "dim")))
    return segs


# --------------------------------------------------------------------------
# Design wave 2 (2026-09-25): the glance layout's one-line rows, and the
# guarded native polish. Every builder below is pure string/segment work; every
# native call is behind hasattr/respondsToSelector_ and falls back to the plain
# title the caller already set, which is what CI (no window server) exercises.
# --------------------------------------------------------------------------

ONE_LINE_BAR_WIDTH = 10
"""Bar cells on a one-line glance row: short enough that name, window, bar,
figure and reset fit one menu line; the full 18-cell bars stay one submenu
away (``All Claude bars ▸`` / ``All Codex bars ▸``)."""


def account_line(
    slot: int | str,
    name: str,
    *,
    name_width: int,
    label: str | None,
    pct: float | None,
    reset: str = "",
    tail: str = "",
    disabled: bool = False,
) -> list[tuple[str, str | None]]:
    """``5  synthetic-slot  7d    █▏░░░░░░░░  11%  ↺ Thu 21:59`` (spec §5.1).

    *label*/*pct* are the BINDING window (the caller's ``_binding_window``); a
    row with none reports ``no window reported`` dim rather than a bar at 0.
    The bar and figure carry the severity colour; a ``cswap disable``d row is
    dim throughout and never carries ``(!)`` — it is out of rotation, so its
    figure is not a wall the operator is about to hit.
    """
    if label is None:
        return [(f"{slot}  {name}  no window reported{tail}", "dim")]
    kind = "dim" if disabled else severity(pct)
    segs: list[tuple[str, str | None]] = [
        (f"{slot}  ", "dim"),
        (f"{name:<{name_width}}  ", "dim" if disabled else None),
        (f"{label:<5} ", "dim"),
        (bar(pct, ONE_LINE_BAR_WIDTH), kind),
        (f" {bar_pct_text(pct)}", kind),
    ]
    if not disabled and pct is not None and pct >= ATTENTION_PCT:
        segs.append(("  (!)", "crit"))
    if reset:
        segs.append((f"  {reset}", "dim"))
    if tail:
        segs.append((tail, "dim"))
    return segs


def quota_line(
    head: str,
    *,
    head_width: int = 0,
    active: bool = False,
    label: str | None,
    pct: float | None = None,
    reset: str = "",
    expired: bool = False,
    note: str = "",
    note_kind: str = "",
) -> list[tuple[str, str | None]]:
    """``vlad (Pro)   weekly █████████▊  97%  ↺ Wed 10:08`` (spec §5.1).

    *head* is ``alias (Plan)``. With no window (*label* ``None``) the row is its
    one note — the age of a withheld reading, or an ``info`` sentinel — drawn
    dim with no bar: a sentinel REPLACES a figure, it never sits beside one. An
    expired window is dim with no ``(!)`` (the window has ended).
    """
    segs: list[tuple[str, str | None]] = [
        (f"{head:<{head_width}}  ", "dim" if label is None else None)
    ]
    if active:
        segs.append(("· active  ", "dim"))
    if label is None:
        if note:
            segs.append((f"· {note}", NOTE_KIND_COLORS.get(note_kind, "dim")))
        return segs
    kind = "dim" if expired else severity(pct)
    segs.extend(
        [
            (f"{label} ", "dim"),
            (bar(pct, ONE_LINE_BAR_WIDTH), kind),
            (f" {bar_pct_text(pct)}", kind),
        ]
    )
    if not expired and pct is not None and pct >= ATTENTION_PCT:
        segs.append(("  (!)", "crit"))
    if reset:
        segs.append((f"  {reset}", "dim"))
    return segs


def join_title_tokens(tokens: Iterable[Sequence[tuple[str, str | None]]]) -> str:
    """The plain title a token list spells: runs concatenated, tokens joined by
    one space, empty tokens dropped. ``render_title`` is exactly this, so the
    colour pass can never change a character of the title."""
    words = ("".join(text for text, _kind in token) for token in tokens)
    return " ".join(word for word in words if word)


def title_attributed(tokens: Iterable[Sequence[tuple[str, str | None]]]) -> Any | None:
    """The status-item title as one NSAttributedString, or ``None``.

    Font: ``NSFont.menuBarFontOfSize_(0)`` on EVERY run (the system menu-bar
    font, so the advance width is the plain title's). Colour only on runs whose
    kind is not ``None``/``"ok"``: a healthy figure keeps the bar's own
    colour, which is what lets the tinted menu bar draw it correctly.
    """
    AppKit = _appkit()
    if AppKit is None:
        return None
    try:
        font = AppKit.NSFont.menuBarFontOfSize_(0.0)
        out = AppKit.NSMutableAttributedString.alloc().init()
        base: dict[Any, Any] = {}
        if font is not None:
            base[AppKit.NSFontAttributeName] = font
        first = True
        for token in tokens:
            if not "".join(text for text, _kind in token):
                continue
            if not first:
                out.appendAttributedString_(
                    AppKit.NSAttributedString.alloc().initWithString_attributes_(" ", base)
                )
            first = False
            for text, kind in token:
                if not text:
                    continue
                attrs = dict(base)
                if kind and kind != "ok":
                    col = _color(kind)
                    if col is not None:
                        attrs[AppKit.NSForegroundColorAttributeName] = col
                out.appendAttributedString_(
                    AppKit.NSAttributedString.alloc().initWithString_attributes_(ns(text), attrs)
                )
        return out
    except Exception:
        return None


def title_recolored(
    plain: Any, tokens: Iterable[Sequence[tuple[str, str | None]]]
) -> Any | None:
    """Colour the button's OWN plain title run by run, or ``None``.

    Preferred over :func:`title_attributed`: the status bar draws a plain title
    at 13 pt with its own paragraph style while ``menuBarFontOfSize_(0)`` and
    ``button.font()`` both report 14 pt, so a rebuilt string was ~8 pt wider
    and visibly larger than every other menu-bar item (measured 2026-09-25:
    fitting width 127 plain vs 135 rebuilt for the same text). Recolouring a
    mutable copy keeps font, paragraph style and width exactly; only
    ``NSForegroundColorAttributeName`` changes, on non-``ok`` runs.
    """
    AppKit = _appkit()
    if AppKit is None or plain is None:
        return None
    try:
        tokens = [list(token) for token in tokens]
        if str(plain.string()) != join_title_tokens(tokens):
            return None
        out = plain.mutableCopy()
        offset = 0  # in UTF-16 units, as NSString ranges are
        first = True
        for token in tokens:
            if not "".join(text for text, _kind in token):
                continue
            if not first:
                offset += 1  # the joining space
            first = False
            for text, kind in token:
                size = len(text.encode("utf-16-le")) // 2
                if size and kind and kind != "ok":
                    col = _color(kind)
                    if col is not None:
                        out.addAttribute_value_range_(
                            AppKit.NSForegroundColorAttributeName, col, (offset, size)
                        )
                offset += size
        return out
    except Exception:
        return None


def _native_item(item: Any) -> Any | None:
    return getattr(item, "_menuitem", None)


def _responds(obj: Any, selector: str) -> bool:
    try:
        return bool(obj.respondsToSelector_(selector))
    except Exception:
        return False


def alert_badge_text(count: int) -> str:
    """``"1 alert"`` / ``"3 alerts"`` — the words AppKit's
    ``alertsWithCount_`` draws (probed on macOS 15.8), for the plain title
    and for the text fallback where the badge API is absent."""
    return f"{count} alert{'' if count == 1 else 's'}"


def set_badge(item: Any, text: str) -> bool:
    """Put a string ``NSMenuItemBadge`` on *item* (macOS 14+). ``True`` if it took."""
    AppKit = _appkit()
    native = _native_item(item)
    if AppKit is None or native is None or not text:
        return False
    badge_cls = getattr(AppKit, "NSMenuItemBadge", None)
    if badge_cls is None or not _responds(native, "setBadge:"):
        return False
    try:
        native.setBadge_(badge_cls.alloc().initWithString_(ns(text)))
        return True
    except Exception:
        return False


def set_alert_badge(item: Any, count: int) -> bool:
    """``NSMenuItemBadge.alertsWithCount_(count)`` on *item*; nothing at 0."""
    AppKit = _appkit()
    native = _native_item(item)
    if AppKit is None or native is None or count <= 0:
        return False
    badge_cls = getattr(AppKit, "NSMenuItemBadge", None)
    factory = getattr(badge_cls, "alertsWithCount_", None) if badge_cls is not None else None
    if factory is None or not _responds(native, "setBadge:"):
        return False
    try:
        native.setBadge_(factory(int(count)))
        return True
    except Exception:
        return False


_SYMBOL_CACHE: dict[tuple[str, str], Any] = {}
"""SF Symbol images by ``(name, description)``: resolved once per process,
so a rebuild hands AppKit an existing NSImage instead of loading a symbol."""


def set_symbol(item: Any, name: str, description: str) -> bool:
    """A 16 pt SF Symbol image on *item*. ``True`` if it took."""
    AppKit = _appkit()
    native = _native_item(item)
    if AppKit is None or native is None:
        return False
    key = (name, description)
    image = _SYMBOL_CACHE.get(key)
    if image is None:
        getter = getattr(AppKit.NSImage, "imageWithSystemSymbolName_accessibilityDescription_", None)
        if getter is None:
            return False
        try:
            image = getter(name, description)
            if image is None:
                return False
            image.setSize_(AppKit.NSMakeSize(16.0, 16.0))
        except Exception:
            return False
        _SYMBOL_CACHE[key] = image
    try:
        native.setImage_(image)
        return True
    except Exception:
        return False


def set_tooltip(item: Any, text: str) -> bool:
    """``NSMenuItem.setToolTip_`` on *item*. ``True`` if it took."""
    native = _native_item(item)
    if native is None or not text or not _responds(native, "setToolTip:"):
        return False
    try:
        native.setToolTip_(ns(text))
        return True
    except Exception:
        return False


try:  # rumps is the app's own dependency; render must still import without it
    import rumps as _rumps
except Exception:  # pragma: no cover - a host without rumps never builds menus
    _rumps = None


if _rumps is not None:

    class _SectionHeader(_rumps.MenuItem):  # type: ignore[misc, name-defined]
        """A ``rumps.MenuItem`` whose NSMenuItem is a native section header.

        rumps' own ``SeparatorMenuItem`` pattern: build the ordinary item, then
        swap ``_menuitem`` for ``NSMenuItem.sectionHeaderWithTitle_`` (macOS
        14+). ``title`` still reads the native item, so ``_dedupe_titles`` and
        the menu's title keys work unchanged. Without the selector — macOS 13,
        or any exception — the item stays the greyed ``_info``-style line it
        was built as, which is the plain-text fallback.
        """

        def __init__(self, title: str) -> None:
            super().__init__(title, callback=None)
            AppKit = _appkit()
            factory = (
                getattr(AppKit.NSMenuItem, "sectionHeaderWithTitle_", None)
                if AppKit is not None
                else None
            )
            if factory is None:
                return
            try:
                native = factory(ns(title))  # ns: rumps took *title* a line above (bridge.py)
            except Exception:
                return
            if native is None:
                return
            self._menuitem = native
            try:
                self.set_callback(None)  # register the swapped item with rumps
            except Exception:
                pass


def section_header(title: str) -> Any:
    """A section header item (native on macOS 14+, a greyed line otherwise)."""
    if _rumps is None:  # pragma: no cover
        return None
    try:
        return _SectionHeader(title)
    except Exception:
        return _rumps.MenuItem(title, callback=None)
