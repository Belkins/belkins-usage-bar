"""Menu themes (design 3, 2026-09-25): three native card designs + two text layouts.

``menu_theme`` picks one of :data:`MENU_THEMES`. The three CARD themes
(:data:`THEMES`) each live in their own module - ``themes/apple.py``,
``themes/dense.py``, ``themes/cards.py`` - exposing::

    build(snapshot, now, actions) -> list[card_base.Block]

which draws the TOP of the dropdown (status, Needs attention, accounts). The
app then appends the COMMON native tail (:func:`tail_rows`), so every theme
shares Cost / Sessions / Recent switches / Auto-switch / Cost tracking /
Switch account / Switch to best now / All windows & resets / Refresh /
Settings / Quit, with the same behaviour. The two
text layouts (``glance``, ``classic``) are the app's own builders, unchanged.

Themes import app helpers LAZILY inside ``build`` (``from .. import app as A``):
``app`` imports this package, so a module-level import would be circular.
A theme never performs an action itself - it closes over :class:`ThemeActions`.
"""

from __future__ import annotations

import importlib
import re
import textwrap
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Sequence

__all__ = [
    "THEMES",
    "TEXT_LAYOUTS",
    "MENU_THEMES",
    "THEME_LABELS",
    "ThemeActions",
    "build_blocks",
    "tail_rows",
    "placeholder_blocks",
    "CapacityRow",
    "CapacityView",
    "capacity_view",
    "capacity_name",
    "capacity_stop_sheet",
    "capacity_stop_all_sheet",
    "capacity_force_stop_sheet",
    "leftover_action",
    "capacity_row_action",
    "capacity_card_heading",
    "WorktreeGroup",
    "WorktreesView",
    "worktrees_view",
    "worktree_trash_sheet",
    "worktree_trash_all_sheet",
    "worktree_put_back_sheet",
]

THEMES: tuple[str, ...] = ("belkins", "apple", "dense", "cards")
"""The native card themes, in Settings ▸ Theme order."""

TEXT_LAYOUTS: tuple[str, ...] = ("glance", "classic")
"""The pre-design-3 text layouts, rendered by app.py byte for byte."""

MENU_THEMES: tuple[str, ...] = THEMES + TEXT_LAYOUTS
"""Every valid ``menu_theme`` value, in Settings ▸ Theme order; the default is
``SETTINGS_DEFAULTS["menu_theme"]`` (belkins)."""

THEME_LABELS: dict[str, str] = {
    "belkins": "Belkins ⚡ (Companion & Party)",
    "apple": "Apple",
    "dense": "Dense",
    "cards": "Cards",
    "glance": "Glance (text)",
    "classic": "Classic (text)",
}
"""Settings ▸ Theme item titles."""


def _noop(*_args: Any, **_kwargs: Any) -> None:
    return None


def _no_login(_row: Any) -> None:
    return None


@dataclass(frozen=True)
class ThemeActions:
    """What a theme's clickable blocks may do. Every callable runs on the
    AppKit thread and only ENQUEUES work (the worker does the I/O).

    - ``switch_to(slot)``: make Claude slot *slot* the active login.
    - ``switch_best()``: let the engine pick the best target (``Switch to …``).
    - ``codex_login(row)``: start ``Log in again…`` for a Codex quota row;
      returns False (and does nothing) when the row is not a relogin row.
    - ``codex_login_for(row)``: the zero-argument action for that row, or
      ``None`` when the row is not clickable - use it as ``Block(action=…)``.
    - ``open_url(url)``: open an http(s) URL in the default browser. The
      codebase carries no "Add credits" URL today; never invent one.
    - ``refresh()``: the ``Refresh`` command.
    - ``open_activity_monitor()``: open Activity Monitor (Capacity's "who
      holds the memory" link); a no-op under ``CC_USAGE_WIDGET_NO_REVEAL``.
    - ``attention_extras``: DATA, not a callable - the non-account lines the
      glance menu's Needs attention carried (the engine verdict, the
      external-switch alert, the switch note), verbatim. A theme shows them
      in its attention section so nothing the glance menu said is lost.
    """

    switch_to: Callable[[int], Any] = _noop
    switch_best: Callable[[], Any] = _noop
    switch_codex: Callable[[str], Any] = _noop
    toggle_slot_disabled: Callable[[int], Any] = _noop
    claude_relogin: Callable[..., Any] | None = None
    codex_new_login: Callable[[], Any] = _noop
    codex_login: Callable[[Any], bool] = lambda _row: False
    codex_login_for: Callable[[Any], Callable[[], Any] | None] = _no_login
    open_url: Callable[[str], bool] = lambda _url: False
    refresh: Callable[[], Any] = _noop
    open_dashboard: Callable[[], Any] = _noop
    set_setting: Callable[[str, Any], Any] = _noop
    toggle_autoswitch: Callable[[], Any] = _noop
    set_autoswitch_threshold: Callable[[float], Any] = _noop
    set_autoswitch_strategy: Callable[[str], Any] = _noop
    open_antigravity_app: Callable[[], Any] = _noop
    refresh_antigravity: Callable[[], Any] = _noop
    open_activity_monitor: Callable[[], Any] = _noop
    capacity_stop: Callable[[Sequence[Any]], Any] = _noop
    """Ask, then stop: one or several ``capacity.Leftover`` from the snapshot that drew the
    row. The app builds the sheet from them and, on yes, sends their identities to the worker,
    which judges each again before any signal (SPEC-CAPACITY 12.4)."""
    capacity_force_stop: Callable[[Any], Any] = _noop
    """Ask, then force stop one ``capacity.Leftover`` that is still running after a Stop."""
    worktree_trash: Callable[[Sequence[Any]], Any] = _noop
    """Ask, then move: one or several ``worktrees.Worktree`` rows from the snapshot that drew
    them. The app builds the sheet from them and, on yes, sends exactly their tokens to the
    worker, which judges each folder again before it moves (SPEC-CAPACITY 14.5)."""
    worktree_put_back: Callable[[Any], Any] = _noop
    """Ask, then put back one ``worktrees.TrashedWorktree``."""
    worktree_reveal: Callable[[Any], Any] = _noop
    """Show one row's folder in Finder through the worker, by its token; asks nothing."""
    pin_session_dir: Callable[[str, int], Any] = _noop
    unpin_session_dir: Callable[[str], Any] = _noop
    export_csv: Callable[[], Any] = _noop
    update_app: Callable[[], Any] = _noop
    check_updates: Callable[[], Any] = _noop
    quit_app: Callable[[], Any] = _noop
    render_live_title: Callable[[], str] = lambda: ""
    attention_extras: tuple[str, ...] = field(default_factory=tuple)


def build_blocks(theme: str, snapshot: Any, now: float, actions: ThemeActions) -> list[Any]:
    """``themes/<theme>.py: build(snapshot, now, actions)`` as a list of Blocks.

    Raises ``ValueError`` for a name outside :data:`THEMES` (the text layouts
    are not block themes) and lets a theme's own exception propagate: the app
    catches it and falls back to the glance layout for that rebuild.
    """
    if theme not in THEMES:
        raise ValueError(f"not a card theme: {theme!r}")
    module = importlib.import_module(f"{__name__}.{theme}")
    return list(module.build(snapshot, now, actions))


_LEADING_TIME = re.compile(r"^(\d{1,2}:\d{2})\b")


def tail_rows(snapshot: Any, *, problems: Sequence[str] = ()) -> list[dict[str, Any] | None]:
    """The COMMON native tail under every card theme (design2-spec §7).

    Each row is ``{"id", "title", "detail"?, "check"?, "submenu"?, "key_eq"?, "tooltip"?}``
    and ``None`` is a separator. The app maps ``id`` to the real NSMenuItem;
    :func:`card_base.render_png` draws the same rows as plain text, so the
    rendered composite and the real menu cannot drift apart. *problems* are
    background-failure lines (``! …``) that lead the tail when present.
    """
    from .. import app as A
    from ..card_base import fit_menu_title
    from ..contracts import APP_BRAND, format_pct

    # A problem line is capped (full text in its tooltip): an uncapped one
    # widened the whole menu past the fixed-width cards (review appkit-1).
    rows: list[dict[str, Any] | None] = [
        {"id": "problem", "title": fit_menu_title(text), "tooltip": text} for text in problems
    ]
    if rows:
        rows.append(None)
    theme_name = str(snapshot.settings.get("menu_theme", "belkins") or "belkins")
    is_belkins = (
        theme_name == "belkins"
        and not bool(snapshot.settings.get("menu_layout_classic", False))
        and not bool(snapshot.settings.get("belkins_native_tail", False))
    )
    if is_belkins and not getattr(snapshot, "unmanaged_login", None):
        return [r for r in rows if r is not None]
    upd_info = getattr(snapshot, "update_info", None)
    if (
        theme_name != "belkins"
        and upd_info is not None
        and bool(getattr(upd_info, "update_available", False))
    ):
        brand = str(getattr(upd_info, "brand", "") or APP_BRAND).strip() or APP_BRAND
        latest = str(getattr(upd_info, "latest_version", "") or "").strip().lstrip("vV")
        panel_avail = bool(getattr(upd_info, "panel_update_available", False))
        is_mock = bool(getattr(upd_info, "is_mock", False))
        if (panel_avail or is_mock) and latest:
            upd_full = f"Update Ready · {brand} v{latest}"
            upd_title = f"Update · {brand} v{latest}"
        else:
            upd_full = f"Update Ready · {brand}"
            upd_title = upd_full
        rows.append(
            {
                "id": "update_ready",
                "title": fit_menu_title(upd_title),
                "detail": "Update ▸",
                "tooltip": f"{upd_full} — click to run `bswap update`",
            }
        )
        rows.append(None)
    rows.append({"id": "cost", "title": f"Cost ({A.NOTIONAL_LABEL})", "submenu": True})
    if snapshot.sessions or snapshot.fleet_notes:
        rows.append({"id": "sessions", "title": "Sessions", "submenu": True,
                     "detail": str(len(snapshot.sessions)) if snapshot.sessions else ""})
    # Capacity (SPEC-CAPACITY 4.13): present only while the worker publishes a
    # snapshot; absent data is an absent row, as for Sessions above.
    cap_view = capacity_view(getattr(snapshot, "capacity", None))
    if cap_view is not None:
        rows.append({"id": "capacity", "title": "Mac", "submenu": True,
                     "detail": cap_view.head, "tooltip": cap_view.tooltip})
    elif getattr(snapshot, "worktrees", None) is not None:
        # Worktrees (SPEC-CAPACITY 14.8) live in the same submenu; with Capacity off they keep it.
        rows.append({"id": "capacity", "title": "Mac", "submenu": True, "detail": "",
                     "tooltip": "Worktrees on this Mac"})
    if snapshot.recent_events:
        newest = A._localize_instants(str(tuple(snapshot.recent_events)[-1]))
        match = _LEADING_TIME.match(newest)
        rows.append({"id": "recent", "title": "Recent switches", "submenu": True,
                     "detail": f"last {match.group(1)}" if match else ""})
    rows.append(None)
    # The two on/off switches stay top level (SPEC 4.2) and say their state
    # in the text, not only in the checkmark: "at 85%" only while it is on.
    threshold = snapshot.autoswitch_threshold
    auto_on = bool(snapshot.autoswitch_enabled)
    rows.append({"id": "autoswitch", "title": "Auto-switch", "check": auto_on,
                 "detail": ("off" if not auto_on else
                            f"at {format_pct(threshold)}" if threshold is not None else "on")})
    cost_on = bool(snapshot.settings.get("cost_tracking_enabled", True))
    rows.append({"id": "cost_tracking", "title": "Cost tracking", "check": cost_on,
                 "detail": "on" if cost_on else "off"})
    rows.append({"id": "switch", "title": "Switch account", "submenu": True})
    # A signed-in login no slot holds pauses auto-switch and is parked by any
    # switch; one click puts it in the pool (`cswap add`) while it is live.
    unmanaged = getattr(snapshot, "unmanaged_login", None)
    if unmanaged:
        # Verb first: a long login is cut at its tail, never "…to the p…".
        text = f"Add to pool: {unmanaged}"
        rows.append({"id": "add_login", "title": fit_menu_title(text), "tooltip": text})
    # The engine's one-click pick (claude-swap strategy=best), not a theme's
    # own "Switch to <X>" ranking; dim when there is nowhere to go.
    rows.append({"id": "best", "title": "Switch to best now"})
    rows.append({"id": "all", "title": "All windows & resets", "submenu": True})
    rows.append(None)
    rows.append({"id": "refresh", "title": "Refresh", "key_eq": "⌘R"})
    rows.append({"id": "settings", "title": "Settings", "submenu": True})
    rows.append({"id": "quit", "title": "Quit", "key_eq": "⌘Q"})
    return rows


def placeholder_blocks(label: str, snapshot: Any, now: float, actions: ThemeActions) -> list[Any]:
    """A minimal, honest header for a theme whose module is still a stub.

    One line per vendor (the active account and its binding figure - withheld
    when the account is noted, ``Nm old`` when stale) and one line counting
    what needs attention, with the verbatim notes in its tooltip. Everything
    else stays reachable through the common tail (``All windows & resets``).
    """
    from .. import app as A
    from ..card_base import LEAD, RIGHT, Block
    from ..contracts import format_pct

    models = tuple(snapshot.autoswitch_models or ())
    blocks: list[Any] = []

    def line(left: str, right: str, right_role: str = "secondary") -> Callable[..., None]:
        def paint(pen: Any, w: float, h: float) -> None:
            rw = pen.text(right, RIGHT, 16, 11, "regular", right_role, mono=True, right=True) if right else 0.0
            pen.text(left, LEAD, 16, 13, "semibold", "label", maxw=RIGHT - LEAD - rw - 8)
        return paint

    if snapshot.accounts:
        active = snapshot.active
        if active is None:
            left, right, ax = "Claude", "no active account", "Claude: no active account"
        else:
            name = A._display_name(active)
            note = snapshot.account_notes.get(active.slot)
            if note:
                right = "figures withheld"
            else:
                binding = A._binding_window(active, models)
                right = f"{binding[0]} {format_pct(binding[1])}" if binding else "no live window"
                if active.usage_is_stale:
                    right += f" · {A._age_label(active.usage_age_seconds)} old"
            left, ax = f"Claude · {name}", f"Active Claude account {name}: {right}"
        blocks.append(Block(24, line(left, right), ax=ax, tooltip=ax, key="claude-head"))
    live = [r for r in A._visible_quota_rows_of(snapshot) if r.vendor != A.VENDOR_CLAUDE and r.slot < 0]
    if live:
        row = next((r for r in live if r.is_active), None)
        if row is None:
            left, right = "Codex", "active login not identified"
        else:
            window = A._plan_window(row)
            if A._quota_alarm(row):
                right = row.attention_note
            elif window is None:
                right = A._quota_note(row)[0] or "no reading yet"
            else:
                right = f"{window[0]} " + ("—" if window[2] or window[1] is None else format_pct(window[1]))
                if row.usage_is_stale:
                    right += f" · {A._age_label(row.usage_age_seconds)} old"
            left = f"Codex · {A._quota_alias(row)}"
        blocks.append(Block(24, line(left, right), ax=f"{left}: {right}", tooltip=f"{left}: {right}",
                            key="codex-head"))
    notes = [snapshot.account_notes[slot] for slot in sorted(snapshot.account_notes)]
    notes += [row.attention_note for kind, row in A.needs_attention_rows(snapshot) if kind == "codex"]
    notes += list(actions.attention_extras)
    if notes:
        count = f"{len(notes)} need{'s' if len(notes) == 1 else ''} attention"
        blocks.append(Block(22, line(count, "", "warn"), ax=count, tooltip="\n".join(notes),
                            key="attention"))
    if not blocks:
        blocks.append(Block(24, line(label, ""), ax=label, key="empty"))
    return blocks


# ---------------------------------------------------------------------------
# Capacity (SPEC-CAPACITY phase 0): one text model, drawn by every layout
# ---------------------------------------------------------------------------

CAPACITY_SESSIONS_SHOWN = 5
"""Sessions listed by name before the rest fold into one ``N more`` row."""

CAPACITY_APPS_SHOWN = 3
"""Other heavy apps listed (the three largest)."""

CAPACITY_BUSY_SHOWN = 5
"""Busiest processes in the detail submenu."""

CAPACITY_NAME_CHARS = 28
"""A name longer than this is cut with an ellipsis before it reaches a row.

Every native row also goes through ``fit_menu_title``; cutting the NAME first
keeps the figure after it visible, where a tail cut of the whole row would
drop the size, which is the one thing the row is for."""

CAPACITY_REASON_CHARS = 48
"""Where the state's sentence wraps in a card. At a card's note size about
54 characters of ordinary prose fit its 336 pt of text width; 48 leaves room
for wide glyphs. Two lines carry every sentence the engine writes (the longest
is 96 characters); a longer one ends its second line with an ellipsis and stays
whole in the header's tooltip."""

CAPACITY_GROUP_TITLES: dict[str, str] = {
    "machine": "Machine",
    "sessions": "Sessions by footprint",
    "tools": "AI tools by footprint",
    "apps": "Other heavy apps",
    "runaways": "Runaways",
    "leftovers": "Leftovers",
    "busy": "Busiest processes",
}
"""Heading per row group. ``head``, ``self``, ``reason`` and ``note`` rows carry none."""

CAPACITY_SECTION_GROUPS: tuple[str, ...] = (
    "machine",
    "sessions",
    "tools",
    "apps",
    "runaways",
    "leftovers",
    "self",
    "note",
)
"""The groups a layout's Mac section draws, in this order (SPEC 3.1). The
``busy`` group lives in the common tail's ``Mac ▸`` submenu only."""

_RULE_WORDS: dict[str, str] = {
    "fast": "grew fast",
    "stuck": "stuck at full CPU",
    "slow": "slow leak",
}

CAPACITY_CARD_ALARMS = 2
"""Alarm rows (runaways, leftovers that ask for attention, the panel over its cap, together) a
card layout's Mac block draws at most; the heading counts the rest (``+1 more``) and the tail's
``Mac ▸`` lists them all."""

CAPACITY_CARD_ROWS = 3
"""Lines under a card block's header and its one alarm heading: the state's sentence, the
alarms and the notes together. Measured on 4 Dec 2026 with two leftovers and a runaway: three
lines keep the block at 115, 122 and 120 pt in Apple, Dense and Cards, inside its 130 pt;
a fourth line took them to 135, 144 and 139 (Dense draws a heading 28 pt and a row 22 pt
tall, so a second heading would cost as much again). So two alarm rows take the sentence down
to one line, and a note takes an alarm row's place before it takes the sentence's last line.
Two notes or more still outgrow the bound: a reading that is stale or partial is never cut."""

_UNREAD = "not read"
"""What a figure the pass could not read says (the honesty rule: never a zero)."""


@dataclass(frozen=True)
class CapacityRow:
    """One line of the Mac section: ``left`` names, ``right`` gives the figure.

    ``tone`` is ``""`` (neutral) or a severity bucket (``ok`` / ``warn`` /
    ``crit``): a layout maps it to its own TEXT role (``warn_text``,
    ``crit_text``), never to a bar fill. ``tip`` is the row's tooltip.
    """

    group: str
    left: str
    right: str = ""
    tone: str = ""
    tip: str = ""
    note: str = ""
    """A second, quieter line under the row: a leftover's evidence phrase (SPEC-CAPACITY 12.2),
    shown where a person decides whether to stop it, not only in a tooltip."""
    leftover: Any = None
    """The ``capacity.Leftover`` a ``leftovers`` row was drawn from: what a click on the row
    builds its sheet from (:func:`leftover_action` says which action, if any)."""


@dataclass(frozen=True)
class CapacityView:
    """What every layout draws for one :class:`~cc_usage_widget.capacity.CapacitySnapshot`.

    Built once per rebuild from the snapshot alone (pure, no I/O, no syscall:
    it runs on the AppKit thread), so the seven layouts cannot disagree on a
    figure, a word or a rounding. A process appears only as the label and the
    name the engine already put in the snapshot; nothing here reads a process.
    """

    ok: bool
    headline: str
    """``+4 · calm · 18.3 GB already in swap``; ``Mac readings unavailable`` when the pass failed."""
    severity: str
    """``ok`` / ``warn`` / ``crit`` from the snapshot's state; ``""`` when the pass failed."""
    detail: str
    """The short form for a tail row or a strip pill: ``+4 · calm``."""
    tooltip: str
    rows: tuple[CapacityRow, ...]
    holders: tuple[tuple[str, int], ...] = ()
    """Every session, tool and other app as ``(name, footprint)``, largest first."""
    card: tuple[CapacityRow, ...] = ()
    """What a card layout draws, empty on a calm Mac (:meth:`card_rows`)."""
    tone: str = ""
    """``severity``, raised to ``warn`` while an alarm stands on a Mac whose state is calm: a
    process growing by gigabytes must not sit under a green dot. What a header's dot and
    text take; ``severity`` stays the state's own."""
    alert_word: str = ""
    """``runaway`` or ``over cap`` while such an alarm stands, else empty: a strip's pill
    says it in place of ``calm``."""
    alert_line: str = ""
    """The alarm in a few words (``node vitest · grew fast``), for a strip's one line."""
    head: str = ""
    """What a card's header and the tail row show: the figure and ONE word. The word is the
    state's, or the alarm's while the state itself is calm (``+4 · runaway``), so the word
    never contradicts the tone it is drawn in. ``no reading`` when the pass failed."""
    card_heading: str = ""
    """The one heading over a card block's alarm rows: ``Runaways``, ``Left behind`` or
    ``Runaways and leftovers``. One heading, not one per kind: two would cost a row of height
    the block does not have (:data:`CAPACITY_CARD_ALARMS`)."""
    card_more: int = 0
    """How many alarms the card block did not draw; the heading says ``+N more``."""
    leftover_pill: str = ""
    """What the Belkins strip's pill says while a leftover is the strip's alarm: ``Stop``,
    ``Stop 3``, ``stopping…`` or ``Force stop``; empty when no leftover is the alarm."""
    leftover_targets: tuple[Any, ...] = ()
    """The leftovers the pill acts on: the top one, or every proven one for ``Stop N``. Empty
    while the top one is stopping: the pill then offers nothing."""
    leftover_force: bool = False
    """The pill's action is Force stop (the top leftover is still running after a Stop)."""

    def group(self, name: str) -> tuple[CapacityRow, ...]:
        return tuple(row for row in self.rows if row.group == name)

    def section_rows(self) -> tuple[CapacityRow, ...]:
        """The rows a Mac section draws, grouped in :data:`CAPACITY_SECTION_GROUPS` order."""
        return tuple(row for name in CAPACITY_SECTION_GROUPS for row in self.group(name))

    def card_rows(self) -> tuple[CapacityRow, ...]:
        """The Mac block of a card layout (Apple, Dense, Cards): EMPTY on a calm Mac.

        A card layout shows the Mac in its tail: one row, ``Mac  +4 · calm ▸``, whose
        submenu is the whole list. Only when something needs a person (a state other than
        calm, a runaway, the panel over its own cap, a failed or stale reading) does the
        layout also draw a block: the state's sentence and the alarms, nothing else.

        The reason is height. With their nine tail rows the Apple and Cards menus measure 843
        and 865 pt on the rich test fixture before any Mac block, and a 14-inch screen leaves
        a menu about 940 pt. The first build listed everything (about 500 pt on a working
        Mac) and even a seven-row summary (215 pt) ran the menu off the screen, where macOS
        turns it into a scrolling list."""
        return self.card


def _cap_name(value: Any) -> str:
    """One line, at most :data:`CAPACITY_NAME_CHARS` characters."""
    text = " ".join(str(value or "").split()) or "?"
    if len(text) > CAPACITY_NAME_CHARS:
        text = text[: CAPACITY_NAME_CHARS - 1].rstrip() + "…"
    return text


capacity_name = _cap_name
"""The same, for the app's own log lines about a row it drew."""


def _plural(count: int, word: str) -> str:
    """``1 core`` / ``8 cores``; ``1 process`` / ``3 processes``."""
    if count == 1:
        return f"{count} {word}"
    return f"{count} {word}{'es' if word.endswith(('s', 'x', 'ch', 'sh')) else 's'}"


def capacity_view(cap: Any) -> CapacityView | None:
    """The Mac section's text for *cap*, or ``None`` when there is no snapshot.

    ``None`` in, ``None`` out: Capacity off (or not yet sampled) draws no
    section anywhere. A failed pass (``ok=False``) yields its notes and no
    figure at all: no headroom, no zero, no state word that would read as
    "calm" (SPEC 3.3).
    """
    if cap is None:
        return None
    from .. import capacity as C

    if not bool(getattr(cap, "ok", False)):
        notes = tuple(" ".join(str(n).split()) for n in (getattr(cap, "notes", ()) or ()) if str(n).strip())
        if not notes:
            notes = ("the reading failed and gave no reason",)
        return CapacityView(
            ok=False,
            headline="Mac readings unavailable",
            severity="",
            detail="no reading",
            tooltip="Mac readings unavailable\n" + "\n".join(notes),
            rows=tuple(CapacityRow("note", note) for note in notes),
            card=tuple(CapacityRow("note", note) for note in notes),
            head="no reading",
        )

    severity = str(cap.severity)
    token = C.headroom_token(cap)
    word = C.STATE_WORDS.get(cap.state, str(cap.state))
    reason = " ".join(str(cap.reason or "").split())
    headline = " · ".join(part for part in (token, word, reason) if part)
    detail = " · ".join(part for part in (token, word) if part)
    tip = [headline]
    if cap.state == C.STATE_CRITICAL:
        tip.append("Memory pressure is critical: no headroom figure means anything until it eases.")
    others = [C.STATE_WORDS.get(s, str(s)) for s in tuple(cap.states or ())[1:]]
    if others:
        tip.append("Also: " + ", ".join(others) + ".")

    rows: list[CapacityRow] = []
    m = cap.machine
    if m is None:
        rows.append(CapacityRow("note", "machine figures were not read"))
    else:
        cores = _plural(int(m.ncpu), "core")
        cpu = f"load {m.load1:.1f} on {cores}"
        if m.cpu_busy_pct is not None:
            cpu = f"{m.cpu_busy_pct:.0f}% busy · {cpu}"
        swap = f"{C.fmt_size(m.swap_used)} in use"
        if m.swap_total:
            swap += f" of {C.fmt_gb(m.swap_total)}"
        pressure = str(m.pressure or "unknown")
        thermal = str(m.thermal or "unknown")
        rows += [
            CapacityRow(
                "machine",
                "Memory",
                f"{m.wanted / C.GIB:.1f} of {C.fmt_gb(m.ram_total)} wanted" if m.ram_total else _UNREAD,
                tip="Footprints of your processes added up (what they have claimed), against the RAM fitted.",
            ),
            CapacityRow("machine", "Swap", swap),
            CapacityRow(
                "machine",
                "Pressure",
                _UNREAD if pressure == "unknown" else pressure,
                tone={"warning": "warn", "critical": "crit"}.get(pressure, ""),
            ),
            CapacityRow("machine", "CPU", cpu),
            CapacityRow(
                "machine",
                "Heat",
                _UNREAD if thermal == "unknown" else thermal,
                tone=C.heat_tone(thermal),
            ),
            CapacityRow(
                "machine",
                "Disk",
                f"{C.fmt_gb(m.disk_free)} free of {C.fmt_gb(m.disk_total)}" if m.disk_total else _UNREAD,
            ),
        ]

    sessions = sorted(tuple(cap.sessions or ()), key=lambda s: -int(s.footprint))
    for load in sessions[:CAPACITY_SESSIONS_SHOWN]:
        name = _cap_name(load.name)
        status = str(load.status or "") or ("headless" if load.headless else "")
        size = C.fmt_size(load.footprint)
        kids = ", ".join(f"{_cap_name(k.label)} {C.fmt_size(k.footprint)}" for k in tuple(load.children or ()))
        tip_line = f"{name}: {size} over {_plural(int(load.procs), 'process')}, CPU {load.cpu_pct:.0f}%"
        rows.append(
            CapacityRow(
                "sessions",
                name,
                f"{status} · {size}" if status else size,
                tip=tip_line + (f"\nLargest children: {kids}" if kids else ""),
            )
        )
    if len(sessions) > CAPACITY_SESSIONS_SHOWN:
        rest = sessions[CAPACITY_SESSIONS_SHOWN:]
        rows.append(CapacityRow("sessions", f"{len(rest)} more", C.fmt_size(sum(int(s.footprint) for s in rest))))
    if not sessions:
        rows.append(CapacityRow("sessions", "none running"))

    for group in sorted(tuple(cap.tools or ()), key=lambda g: -int(g.footprint)):
        rows.append(_group_row("tools", group, C))
    for group in sorted(tuple(cap.other_apps or ()), key=lambda g: -int(g.footprint))[:CAPACITY_APPS_SHOWN]:
        rows.append(_group_row("apps", group, C))

    for run in tuple(cap.runaways or ()):
        rule = _RULE_WORDS.get(str(run.rule), str(run.rule))
        owner = _cap_name(run.owner or "detached")
        label = _cap_name(run.label)
        tip_line = f"{label} ({owner}): {rule}, {C.fmt_size(run.footprint)}"
        if run.growth_mb_min:
            tip_line += f", +{run.growth_mb_min:.0f} MB/min"
        rows.append(CapacityRow("runaways", label, f"{owner} · {rule}", tone="warn", tip=tip_line))

    leftovers = tuple(getattr(cap, "leftovers", ()) or ())
    for left in leftovers:  # in the order given: the engine sorts (leftover_sort_key)
        rows.append(_leftover_row(left, C))

    own = int(cap.self_footprint or 0)
    over = bool(cap.self_over_cap)
    rows.append(
        CapacityRow(
            "self",
            "This panel",
            (C.fmt_size(own) if own > 0 else _UNREAD) + (" · over its cap" if over else ""),
            tone="warn" if over else "",
        )
    )

    for proc in tuple(cap.top_cpu or ())[:CAPACITY_BUSY_SHOWN]:
        owner = _cap_name(proc.owner) if proc.owner else "no session"
        rows.append(CapacityRow("busy", _cap_name(proc.label), f"{proc.cpu_pct:.0f}% CPU · {owner}"))

    for note in tuple(cap.notes or ()):
        text = " ".join(str(note).split())
        if text:
            rows.append(CapacityRow("note", text))
    if bool(getattr(cap, "stale", False)):
        rows.append(CapacityRow("note", "these figures are from an earlier pass"))

    holders = [(_cap_name(s.name), int(s.footprint)) for s in sessions]
    holders += [(_cap_name(g.label), int(g.footprint)) for g in tuple(cap.tools or ())]
    holders += [(_cap_name(g.label), int(g.footprint)) for g in tuple(cap.other_apps or ())]
    holders.sort(key=lambda pair: -pair[1])

    # A card layout's block (CapacityView.card_rows): only what needs a person, else nothing.
    # A leftover that asks for attention is an alarm; a listed one is not (SPEC-CAPACITY 12.2).
    # A runaway that is itself one of the attention leftovers is drawn once, as the leftover:
    # that row is the one that can stop it.
    attention = [left for left in leftovers if str(left.klass) in C.LEFTOVER_ATTENTION]
    attention_ids = {(int(left.pid), int(left.start_us)) for left in attention}
    runaways = tuple(cap.runaways or ())
    own_runaways = [run for run in runaways if (int(run.pid), int(run.start_us)) not in attention_ids]
    alarm_rows = [row for row, run in zip([r for r in rows if r.group == "runaways"], runaways)
                  if (int(run.pid), int(run.start_us)) not in attention_ids]
    alarm_rows += [row for row in rows if row.group == "leftovers" and row.leftover in attention]
    if over:
        alarm_rows += [row for row in rows if row.group == "self"]
    notes_rows = [row for row in rows if row.group == "note"]
    # The body under the header holds CAPACITY_CARD_ROWS lines: the notes whole (a stale or
    # partial reading is never hidden), then up to two alarms (at least one), then the sentence.
    room = max(1, min(CAPACITY_CARD_ALARMS, CAPACITY_CARD_ROWS - 1 - len(notes_rows)))
    shown = [_card_leftover_row(row, C) if row.leftover is not None else row for row in alarm_rows[:room]]
    card: list[CapacityRow] = []
    if severity != "ok" or shown or notes_rows:
        lines = _wrap_reason(reason)
        if len(lines) > 1 and len(lines) + len(shown) + len(notes_rows) > CAPACITY_CARD_ROWS:
            # No room for the second line; the header's tooltip has the sentence whole.
            lines = [lines[0][: CAPACITY_REASON_CHARS - 1].rstrip(" .,;") + "…"]
        card = [CapacityRow("reason", line) for line in lines] + shown + notes_rows
    kinds = {row.group for row in shown if row.group in ("runaways", "leftovers")}
    card_heading = (
        "Runaways and leftovers" if len(kinds) == 2 else "Left behind" if kinds == {"leftovers"} else "Runaways"
    )

    # The one alarm a strip or a header names. Its order, highest first: a failed reading (no
    # view at all, above); the critical state (the pill keeps the state's word, and nothing is
    # offered to stop while the Mac is in trouble the panel cannot pin on one process); a
    # runaway that is not itself a leftover (it is growing now, and stopping is not offered
    # for it); a leftover that asks for attention (its pill is the action); the panel over its
    # own cap. A soft state (few left, swapping, heat, cpu) does not outrank a leftover: a
    # leftover is often what the room went to, and the state's word stays in the tone and the
    # header. A listed leftover raises nothing.
    alert_word = alert_line = ""
    pill = ""
    targets: tuple[Any, ...] = ()
    force = False
    if own_runaways:
        first = own_runaways[0]
        alert_word = "runaway"
        alert_line = f"{_cap_name(first.label)} · {_RULE_WORDS.get(str(first.rule), str(first.rule))}"
        if len(runaways) > 1:
            alert_line += f" · +{len(runaways) - 1} more"
    elif attention:
        top = attention[0]
        alert_word = C.LEFTOVER_WORDS.get(str(top.klass), str(top.klass))
        alert_line = f"{_cap_name(top.label)} · {alert_word}"
        if len(attention) > 1:
            alert_line += f" · +{len(attention) - 1} more"
        if cap.state != C.STATE_CRITICAL:
            pill, targets, force = _leftover_pill(top, attention, C)
    elif over:
        alert_word, alert_line = "over cap", "this panel is over its memory cap"
    return CapacityView(
        ok=True,
        headline=headline,
        severity=severity,
        detail=detail,
        tooltip="\n".join(tip),
        rows=tuple(rows),
        holders=tuple(holders),
        card=tuple(card),
        tone="warn" if severity == "ok" and alert_word else severity,
        alert_word=alert_word,
        alert_line=alert_line,
        head=" · ".join(part for part in (token, alert_word if severity == "ok" and alert_word else word) if part),
        card_heading=card_heading,
        card_more=len(alarm_rows) - len(shown),
        leftover_pill=pill,
        leftover_targets=targets,
        leftover_force=force,
    )


def leftover_action(left: Any) -> str:
    """What a click on a leftover's row does: ``stop``, ``force`` (it is still running after a
    Stop) or ``""`` (a Stop was sent less than five seconds ago: nothing to click)."""
    from .. import capacity as C

    state = str(getattr(left, "stop_state", "") or "")
    if state == C.STOP_STATE_STOPPING:
        return ""
    if state == C.STOP_STATE_STILL_RUNNING:
        return "force"
    return "stop"


def capacity_row_action(row: Any, actions: Any) -> Callable[[], Any] | None:
    """The click of a ``leftovers`` row in any layout: ask and stop, ask and force stop, or
    nothing while a Stop is under way. Every other row is not clickable."""
    left = getattr(row, "leftover", None)
    if left is None:
        return None
    act = leftover_action(left)
    if act == "stop":
        return lambda: actions.capacity_stop((left,))
    if act == "force":
        return lambda: actions.capacity_force_stop(left)
    return None


def _card_leftover_row(row: "CapacityRow", C: Any) -> "CapacityRow":
    """A leftover's row as a card block draws it: the size and what a click on it does.

    A card row is one line with no button on it. ``left behind · 3.2 GB`` under a heading that
    already says "Left behind" read as a fact, and nothing showed that the row can be pressed.
    So the right-hand text ends in the action (``3.2 GB · Stop``, ``still running · Force
    stop``), and the tooltip says that the person is asked first. A row with a Stop under way
    keeps ``stopping…`` and offers nothing."""
    left = row.leftover
    act = leftover_action(left)
    if act == "stop":
        right, hint = f"{C.fmt_size(int(left.footprint or 0))} · Stop", "Click to stop it: you are asked first."
    elif act == "force":
        right, hint = "still running · Force stop", "Click to force stop it: you are asked first."
    else:
        return row
    return replace(row, right=right, tip=f"{row.tip}\n{hint}" if row.tip else hint)


def capacity_card_heading(view: Any) -> tuple[str, str]:
    """The card block's one heading over its alarm rows, and its right-hand ``+N more``."""
    return view.card_heading, (f"+{view.card_more} more" if view.card_more else "")


def _leftover_pill(top: Any, attention: Sequence[Any], C: Any) -> tuple[str, tuple[Any, ...], bool]:
    """The strip's pill for the top attention leftover: its text, what it acts on, and whether
    that is a force stop. ``Stop N`` when the top one is proven and several proven ones wait
    for a Stop: then the action is stop all of those (SPEC-CAPACITY 12.5)."""
    action = leftover_action(top)
    if not action:
        return "stopping…", (), False
    if action == "force":
        return "Force stop", (top,), True
    if str(top.klass) == C.LEFTOVER_PROVEN:
        proven = tuple(left for left in attention if str(left.klass) == C.LEFTOVER_PROVEN
                       and leftover_action(left) == "stop")
        if len(proven) > 1:
            return f"Stop {len(proven)}", proven, False
    return "Stop", (top,), False


def _procs(left: Any) -> str:
    """``1 process`` / ``3 processes``."""
    return _plural(max(1, int(getattr(left, "procs", 1) or 1)), "process")


def _leftover_row(left: Any, C: Any) -> CapacityRow:
    """One leftover: its label, its class word and its tree's size, the evidence as the quiet
    second line. Nothing about it but the label and the evidence the engine wrote (trap 2.9)."""
    label = _cap_name(left.label)
    word = C.LEFTOVER_WORDS.get(str(left.klass), str(left.klass))
    size = C.fmt_size(int(left.footprint or 0))
    evidence = " ".join(str(left.evidence or "").split())
    state = str(left.stop_state or "")
    if state == C.STOP_STATE_STOPPING:
        right = "stopping…"
    elif state == C.STOP_STATE_STILL_RUNNING:
        right = f"still running · {size}"
    elif evidence.startswith(word):
        right = size  # a listed one's evidence already begins "detached": the word is said once
    else:
        right = f"{word} · {size}"
    tip = f"{label}: {word}, {size} over {_procs(left)}"
    if evidence:
        tip += f"\n{evidence}"
    tone = "warn" if str(left.klass) in C.LEFTOVER_ATTENTION else ""
    return CapacityRow("leftovers", label, right, tone=tone, tip=tip, note=evidence, leftover=left)


# ---------------------------------------------------------------------------
# The sheets in front of a Stop (SPEC-CAPACITY 12.5): (title, message, ok label)
# ---------------------------------------------------------------------------

CAPACITY_SHEET_NAME_CHARS = 60
"""A label longer than this is cut in a sheet: one line, with room for the size beside it."""

_STOP_SAYS = ("Stop asks it to quit and forces nothing: a process that ignores it keeps running, "
              "and its row then offers Force stop.")
_FORCE_SAYS = ("Force stop ends it and its children at once. Unsaved work in them is lost.")


def _sheet_name(value: Any) -> str:
    text = " ".join(str(value or "").split()) or "a process"
    if len(text) > CAPACITY_SHEET_NAME_CHARS:
        text = text[: CAPACITY_SHEET_NAME_CHARS - 1].rstrip() + "…"
    return text


def _sheet_what(left: Any, C: Any) -> str:
    """``node vitest: 1.2 GB over 3 processes, left behind.``"""
    word = C.LEFTOVER_WORDS.get(str(left.klass), str(left.klass))
    size = C.fmt_size(int(left.footprint or 0))
    return f"{_sheet_name(left.label)}: {size} over {_procs(left)}, {word}."


def _sheet_why(left: Any, C: Any) -> str:
    """Why the panel lists it, claiming no more than it knows. A proven or a likely leftover
    has a reason nobody is waiting (its session ended, its folder is gone). A big or a merely
    listed one has none: it runs detached, and that is all the panel can say. A sheet that
    called "origin unknown" a reason nobody is waiting would be presenting what it does not
    know as evidence for stopping something."""
    evidence = " ".join(str(left.evidence or "").split())
    if str(left.klass) in (C.LEFTOVER_PROVEN, C.LEFTOVER_LIKELY):
        return f"Why nobody seems to be waiting for it: {evidence}." if evidence else (
            "The panel could not say why nobody is waiting for it.")
    known = f" ({evidence})" if evidence else ""
    return f"It runs with no parent and no terminal{known}. The panel cannot tell whether anything still needs it."


def capacity_stop_sheet(left: Any) -> tuple[str, str, str]:
    """The sheet in front of Stop for one leftover: what it is, why the panel thinks nobody is
    waiting for it, what the button does. Built from the Leftover alone (label, size, process
    count, class, evidence): no argv, no path, nothing read on the AppKit thread."""
    from .. import capacity as C

    title = f"Stop {_sheet_name(left.label)}?"
    message = "\n\n".join((_sheet_what(left, C), _sheet_why(left, C), _STOP_SAYS))
    return title, message, "Stop"


def capacity_stop_all_sheet(lefts: Sequence[Any]) -> tuple[str, str, str]:
    """One sheet for "Stop all": every label with its footprint and its evidence, the total,
    and what the button does (SPEC-CAPACITY 4.10)."""
    from .. import capacity as C

    lefts = tuple(lefts)
    total = sum(int(left.footprint or 0) for left in lefts)
    count = len(lefts)
    lines = [f"• {_sheet_name(left.label)}: {C.fmt_size(int(left.footprint or 0))}, "
             f"{_procs(left)}; "
             + (" ".join(str(left.evidence or "").split()) or "no evidence given")
             for left in lefts]
    what = f"{_plural(count, 'leftover')}, {C.fmt_size(total)} together:"
    says = ("Stop asks each to quit and forces nothing: one that ignores it keeps running, "
            "and its row then offers Force stop.")
    return (f"Stop {_plural(count, 'leftover')}?", "\n".join([what] + lines) + "\n\n" + says,
            f"Stop {count}")


def capacity_force_stop_sheet(left: Any) -> tuple[str, str, str]:
    """The sheet in front of Force stop: the same facts, and that unsaved work is lost."""
    from .. import capacity as C

    title = f"Force stop {_sheet_name(left.label)}?"
    still = "It is still running after a Stop."
    message = "\n\n".join((_sheet_what(left, C) + " " + still, _sheet_why(left, C), _FORCE_SAYS))
    return title, message, "Force stop"


def _wrap_reason(reason: str) -> list[str]:
    """The state's sentence on at most two lines of :data:`CAPACITY_REASON_CHARS`."""
    lines = textwrap.wrap(reason, CAPACITY_REASON_CHARS, break_long_words=True)
    if len(lines) > 2:
        lines = [lines[0], lines[1][: CAPACITY_REASON_CHARS - 1].rstrip() + "…"]
    return lines


def _group_row(group: str, tool: Any, C: Any) -> CapacityRow:
    label = _cap_name(tool.label)
    size = C.fmt_size(tool.footprint)
    tip = f"{label}: {size} over {_plural(int(tool.procs), 'process')}"
    top = getattr(tool, "top", None)
    if top is not None:
        tip += f"\nLargest: {_cap_name(top.label)} {C.fmt_size(top.footprint)}"
    return CapacityRow(group, label, size, tip=tip)


def capacity_holders_line(view: CapacityView, count: int = 2) -> str:
    """``orbit-7c 2.1 GB · Browser 3.4 GB``: the *count* largest holders."""
    from .. import capacity as C

    return " · ".join(f"{name} {C.fmt_size(size)}" for name, size in view.holders[:count])


# ---------------------------------------------------------------------------
# Worktrees (SPEC-CAPACITY 14): one text model, drawn by the Mac tab and the native menus
# ---------------------------------------------------------------------------

WORKTREES_OFFERED_SHOWN = 6
"""Rows of ``Can go`` drawn one by one in a card; the rest fold into one line that the
button above them still covers (it names every offered row, drawn or not)."""

WORKTREES_TRASHED_SHOWN = 4
"""Rows of ``In the Trash`` drawn one by one in a card; the rest fold into one line. The
native menu lists every one with its own Put back."""

WORKTREES_NAME_CHARS = 40
"""``repo · name`` longer than this is cut with an ellipsis before it reaches a native row or
a sheet: one line, with room for the figure after it."""

_WT_LOST: tuple[tuple[str, str, str], ...] = (
    ("only_here", "Only here", "commits on no branch: only this folder holds them"),
    ("changes", "Changes", "uncommitted or untracked files"),
    ("unmerged", "Unmerged", "commits not in main (as of the last fetch)"),
)
"""What could be lost, in the order the view leads with it (SPEC-CAPACITY 14.8): the
group's key (a state of 14.3), its title, and what its rows hold."""

_WT_REST: tuple[tuple[str, str], ...] = (
    ("in_use", "in use"),
    ("leased", "kept by the app"),
    ("locked", "locked"),
    ("recent", "recent"),
    ("merged", "merged, kept"),
    ("gone", "folder gone"),
    ("unknown", "could not be read"),
    ("not_read", "not read yet"),
)
"""The quiet line's parts, in this order. ``not_read`` is the ``unknown`` state whose evidence
is the engine's "not read yet" (a read still under way), told apart from a read that failed."""

_WT_WHY_KEPT: dict[str, str] = {
    "maker": "not made by Claude Code",
    "not_judged": "not checked yet",
    "ignored_files": "ignored files that are not caches",
    "recent": "changed in the last 2 hours",
    "status_unreadable": "not read in full",
    "nested": "something nested inside",
    "in_use": "a process works inside",
    "other_volume": "on another disk",
    "panel_blind": "process folders not readable",
    "locked": "locked",
    "leased": "kept by the app",
    "changes": "changes inside",
    "not_merged": "commits not in main",
    "gone": "folder gone",
    "changed": "git lists it elsewhere",
    "not_a_worktree": "not a worktree the panel can vouch for",
    "": "not judged yet",
}
"""Why a merged worktree is kept, in a few words: the commonest of these rides on the quiet
line (``19 merged, kept (mostly: not made by Claude Code)``)."""

_WT_QUALIFIES_ONE = ("clean, merged into the default branch as last fetched, made by Claude Code, "
                     "unchanged for two hours, and only caches among its ignored files")


def _wt_says(n: int) -> str:
    """That nothing is deleted, and the two costs of SPEC-CAPACITY 14.5, in plain words."""
    one = n == 1
    return (("Nothing is deleted: the folder goes to the Trash as it is, its branch is not touched, and git's "
             "record of the folder is left alone." if one else
             "Nothing is deleted: each folder goes to the Trash as it is, no branch is touched, and git's "
             "record of each folder is left alone.")
            + "\n\nTwo costs. " + ("Its branch stays" if one else "Each branch stays")
            + " reserved (it cannot be checked out in another folder) until git's record of the folder is "
              "pruned. Put back works only while this panel keeps running and nothing prunes that record.")

_WT_SIZE_TAIL = "released when you empty the Trash, possibly less"


@dataclass(frozen=True)
class WorktreeGroup:
    """One line of the Worktrees view: a group of rows with one count.

    ``rows`` are the snapshot's own :class:`~cc_usage_widget.worktrees.Worktree` objects: a click
    on a row there reveals its folder through the worker, by its token."""

    key: str
    title: str
    count: int
    what: str
    """What its rows hold, in words (a tooltip and a native row's tooltip)."""
    oldest: str
    """``oldest 12 d``, ``oldest seen 3 h`` (some ages unread) or ``age not read``."""
    rows: tuple[Any, ...]
    tone: str = ""
    """``warn`` for what could be lost, ``""`` for the quiet line."""

    @property
    def line(self) -> str:
        """``Only here 3 · oldest 12 d``: the one line a native menu draws."""
        return f"{self.title} {self.count} · {self.oldest}"


@dataclass(frozen=True)
class WorktreesView:
    """What every layout draws for one :class:`~cc_usage_widget.worktrees.WorktreeSnapshot`.

    Built from the snapshot alone (pure: it runs on the AppKit thread and reads no file, no
    process and no clock), so the Mac tab and the native menus cannot word a group, a count or
    a size differently. It leads with what could be lost and not with what could be freed: on
    this Mac 220 worktrees held work and none could go (red team K4). A row is its repository's
    folder name, its own folder name and its evidence phrase: no path, no branch name."""

    ok: bool
    count: int | None
    """Worktrees listed, or ``None`` when nothing was read (never a zero that was not counted)."""
    header: str
    """``281 worktrees in 23 of 85 repositories · read 14:02``; the failure in words when not ok."""
    scope: str
    """Which repositories were counted (SPEC-CAPACITY 14.2): a repository no source leads to is
    not in the count, and the view says so instead of calling the count complete."""
    partial: bool
    notes: tuple[str, ...]
    lost: tuple[WorktreeGroup, ...]
    """``only_here``, ``changes``, ``unmerged``, each present only with rows, in that order."""
    lost_none: str
    """Said when no group above has a row: ``nothing found that could be lost`` (complete read)
    or ``nothing found so far that could be lost`` (partial)."""
    offered: tuple[Any, ...]
    """The rows that may go to the Trash, in the snapshot's order."""
    offered_title: str
    size_line: str
    """``at least 1.2 GB in these folders, released when you empty the Trash, possibly less``."""
    trashed: tuple[Any, ...]
    trashed_title: str
    rest: WorktreeGroup | None
    """Everything else on one quiet line (in use, locked, recent, merged but kept with the
    commonest reason, folder gone, could not be read)."""
    tooltip: str
    offered_none: str = ""
    """Said when a complete read lists worktrees and offers none: a person who came for a
    "move to the Trash" button is told why there is none. Empty while the read is partial
    (the header says ``so far``), when nothing is listed, and when something is offered."""

    @property
    def button(self) -> str:
        """The one button for every offered row: ``Move to Trash`` or ``Move 3 to Trash``."""
        n = len(self.offered)
        return "" if not n else ("Move to Trash" if n == 1 else f"Move {n} to Trash")


def wt_name(row: Any, limit: int = WORKTREES_NAME_CHARS) -> str:
    """``orbit · agent-3f2c``: the repository's folder name and the worktree's own, one line,
    at most *limit* characters. The two names are all the engine publishes (no path)."""
    repo = " ".join(str(getattr(row, "repo", "") or "").split()) or "?"
    name = " ".join(str(getattr(row, "name", "") or "").split()) or "?"
    text = f"{repo} · {name}"
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text


def wt_age(seconds: float | None) -> str:
    """``40 min``, ``5 h``, ``12 d``; ``not read`` for an age the engine could not tell."""
    if seconds is None:
        return "not read"
    s = max(0, int(seconds))
    if s < 3600:
        return f"{max(1, s // 60)} min"
    if s < 2 * 86400:
        return f"{s // 3600} h"
    return f"{s // 86400} d"


def wt_size(row: Any) -> str:
    """One offered row's lower bound: ``at least 120 MB``, ``at least 120 MB (partial)`` while
    the walk is under way, ``size not read`` when no figure exists (never a zero)."""
    from .. import capacity as C

    size = getattr(row, "size_min", None)
    if size is None:
        return "size not read"
    return f"at least {C.fmt_size(int(size))}" + (" (partial)" if getattr(row, "size_partial", False) else "")


WT_NONE_CAN_GO = ("None can go to the Trash now. That takes a clean, merged folder made by Claude Code, "
                  "untouched for two hours, with only caches among its ignored files.")
"""The short form of SPEC-CAPACITY 14.4's rules, for a complete read that offers nothing."""


def wt_size_line(rows: Sequence[Any]) -> str:
    """The words of SPEC-CAPACITY 14.7 for *rows* together. The figure is the sum of the sizes
    that were read: a lower bound stays a lower bound when a part is missing, and the line says
    ``(partial)`` then. No figure read at all says so: never a zero, never "frees"."""
    from .. import capacity as C

    sizes = [getattr(r, "size_min", None) for r in rows]
    known = [int(s) for s in sizes if s is not None]
    if not known:
        return "size not read yet"
    partial = len(known) < len(sizes) or any(getattr(r, "size_partial", False) for r in rows)
    where = "this folder" if len(rows) == 1 else "these folders"
    return f"at least {C.fmt_size(sum(known))}{' (partial)' if partial else ''} in {where}, {_WT_SIZE_TAIL}"


def wt_clock(epoch: float) -> str:
    """``14:02`` in local time, from the snapshot's own stamp (no clock is read here)."""
    import time as _time

    try:
        return _time.strftime("%H:%M", _time.localtime(float(epoch)))
    except (OverflowError, OSError, ValueError):
        return "unknown"


def _wt_group(key: str, title: str, what: str, rows: Sequence[Any], tone: str) -> WorktreeGroup:
    ages = [getattr(r, "age_seconds", None) for r in rows]
    known = [float(a) for a in ages if a is not None]
    if not known:
        oldest = "age not read"
    elif len(known) < len(ages):
        oldest = f"oldest seen {wt_age(max(known))}"
    else:
        oldest = f"oldest {wt_age(max(known))}"
    # The oldest first: it is the one most likely forgotten. An unread age goes last.
    ordered = sorted(rows, key=lambda r: (getattr(r, "age_seconds", None) is None,
                                          -float(getattr(r, "age_seconds", 0.0) or 0.0),
                                          str(getattr(r, "repo", "")), str(getattr(r, "name", ""))))
    return WorktreeGroup(key, title, len(rows), what, oldest, tuple(ordered), tone)


def _wt_rest_key(row: Any) -> str:
    from .. import worktrees as WT

    state = str(getattr(row, "state", ""))
    if state == "unknown" and str(getattr(row, "evidence", "")) == WT.EVIDENCE_NOT_READ:
        return "not_read"
    return state


def _wt_why_kept(row: Any) -> str:
    """The code behind a merged row that is not offered. A row of another maker was never
    judged (the engine judges Claude Code's only), so its reason is the maker rule."""
    refusal = str(getattr(row, "refusal", "") or "")
    if not refusal and str(getattr(row, "maker", "")) != "claude_code":
        return "maker"
    # A Claude Code row with no code has no verdict yet (the read ran out of time): say so,
    # never an empty reason.
    return refusal or "not_judged"


def worktrees_view(snap: Any) -> WorktreesView | None:
    """The Worktrees text for *snap* (a ``worktrees.WorktreeSnapshot``), or ``None`` without one.

    ``None`` in, ``None`` out: no snapshot draws no bar, no submenu, nothing. A failed or not yet
    made read says so in words and counts nothing. An empty list says that none was found, in
    how many repositories."""
    if snap is None:
        return None
    from .. import worktrees as WT

    notes = tuple(" ".join(str(n).split()) for n in (getattr(snap, "notes", ()) or ()) if str(n).strip())
    sources = tuple(str(s) for s in (getattr(snap, "sources", ()) or ()) if str(s).strip())
    source_words = {"sessions": "sessions", "processes": "running processes", "codex": "Codex's folder",
                    "root": "the worktree root", "app": "the app's list"}
    if sources:
        listed = [source_words.get(s, s) for s in sources]
        joined = listed[0] if len(listed) == 1 else ", ".join(listed[:-1]) + " and " + listed[-1]
        scope = f"Only repositories reached from {joined} are counted."
    else:
        scope = "No source was read, so no repository is counted."
    if not bool(getattr(snap, "ok", False)):
        why = notes[0] if notes else "the read failed and gave no reason"
        header = f"Worktrees not read: {why}"
        return WorktreesView(
            ok=False, count=None, header=header, scope=scope, partial=bool(getattr(snap, "partial", False)),
            notes=notes[1:], lost=(), lost_none="", offered=(), offered_title="", size_line="", trashed=(),
            trashed_title="", rest=None, tooltip="\n".join((header, *notes[1:], scope)),
        )

    items = tuple(getattr(snap, "items", ()) or ())
    trashed = tuple(getattr(snap, "trashed", ()) or ())
    partial = bool(getattr(snap, "partial", False))
    repos = int(getattr(snap, "repos", 0) or 0)
    count = len(items)
    noun = "worktree" if count == 1 else "worktrees"
    rnoun = "repository" if repos == 1 else "repositories"
    read = f"read {wt_clock(getattr(snap, 'read_at', 0.0))}"
    if count:
        # "in 23 of 85 repositories": most repositories a source leads to hold no worktree.
        header = f"{count} {noun}{' so far' if partial else ''} in {WT.repos_phrase(snap)} · {read}"
    else:
        header = (f"None found so far in {repos} {rnoun} · {read}" if partial
                  else f"No worktree found in {repos} {rnoun} · {read}")

    by_state: dict[str, list[Any]] = {}
    for row in items:
        if bool(getattr(row, "offered", False)):
            continue
        by_state.setdefault(_wt_rest_key(row), []).append(row)
    lost = tuple(_wt_group(key, title, what, by_state[key], "warn")
                 for key, title, what in _WT_LOST if by_state.get(key))
    lost_none = "" if lost else ("nothing found so far that could be lost" if partial
                                 else "nothing found that could be lost")

    offered = tuple(row for row in items if bool(getattr(row, "offered", False)))
    offered_title = f"Can go to the Trash · {len(offered)}" if offered else ""
    size_line = wt_size_line(offered) if offered else ""

    parts: list[str] = []
    rest_rows: list[Any] = []
    lost_keys = {key for key, _t, _w in _WT_LOST}
    for key, word in _WT_REST:
        rows = by_state.get(key) or []
        if not rows:
            continue
        rest_rows += rows
        part = f"{len(rows)} {word}"
        if key == "merged":
            reasons: dict[str, int] = {}
            for row in rows:
                code = _wt_why_kept(row)
                reasons[code] = reasons.get(code, 0) + 1
            top = max(sorted(reasons), key=lambda c: reasons[c])
            part += f" (mostly: {_WT_WHY_KEPT.get(top, top)})" if len(reasons) > 1 else \
                f" ({_WT_WHY_KEPT.get(top, top)})"
        parts.append(part)
    # A state the engine adds later is never dropped silently: it is counted under its own name.
    for key in sorted(by_state):
        if key not in lost_keys and key not in {k for k, _w in _WT_REST}:
            rest_rows += by_state[key]
            parts.append(f"{len(by_state[key])} {key}")
    rest = None
    if parts:
        rest = WorktreeGroup("rest", "Also", len(rest_rows), "Also: " + " · ".join(parts), "",
                             tuple(rest_rows), "")

    offered_none = "" if (offered or partial or not count) else WT_NONE_CAN_GO

    trashed_title = f"In the Trash, can be put back · {len(trashed)}" if trashed else ""
    tip = [header, scope, *notes]
    tip += [f"{g.title}: {g.count}, {g.what}, {g.oldest}" for g in lost]
    if offered:
        tip.append(f"{offered_title}: {size_line}")
    if offered_none:
        tip.append(offered_none)
    if trashed:
        tip.append(trashed_title)
    if rest is not None:
        tip.append(rest.what)
    return WorktreesView(
        ok=True, count=count, header=header, scope=scope, partial=partial, notes=notes, lost=lost,
        lost_none=lost_none, offered=offered, offered_title=offered_title, size_line=size_line,
        trashed=trashed, trashed_title=trashed_title, rest=rest, tooltip="\n".join(tip),
        offered_none=offered_none,
    )


def wt_row_line(row: Any) -> str:
    """One row whole: ``orbit · agent-3f2c · 5 commits not in main · 46 d`` (a tooltip)."""
    evidence = " ".join(str(getattr(row, "evidence", "") or "").split()) or "no evidence given"
    age = getattr(row, "age_seconds", None)
    return f"{wt_name(row)} · {evidence}" + (f" · {wt_age(age)}" if age is not None else "")


def wt_row_parts(row: Any) -> tuple[str, str]:
    """One row of a group's submenu as ``(names, figure)``: ``orbit · agent-3f2c`` and
    ``5 commits not in main · 46 d``. A native title holds about 270 pt, so the evidence keeps
    its first clause (``2 commits on no branch``) and the names are what is cut first; the
    whole line is the row's tooltip."""
    evidence = " ".join(str(getattr(row, "evidence", "") or "").split()) or "no evidence given"
    evidence = evidence.split(":")[0].split(";")[0].split(" (")[0].strip()
    age = getattr(row, "age_seconds", None)
    return wt_name(row), evidence + (f" · {wt_age(age)}" if age is not None else "")


def wt_can_reveal(row: Any) -> bool:
    """A row whose folder can be shown in Finder: listed by the engine and not gone."""
    return str(getattr(row, "token", "")).startswith("wt:") and str(getattr(row, "state", "")) != "gone"


# ---------------------------------------------------------------------------
# The sheets in front of a move (SPEC-CAPACITY 14.5): (title, message, ok label)
# ---------------------------------------------------------------------------


def worktree_trash_sheet(row: Any) -> tuple[str, str, str]:
    """The sheet in front of moving one worktree to the Trash: which one, why it qualifies, its
    size in the words of 14.7, that nothing is deleted, and the two costs. Built from the row
    alone (its repository's name, its folder's name, its size): no path, no branch name."""
    title = f"Move {wt_name(row)} to the Trash?"
    what = (f"The worktree folder {_sheet_name(getattr(row, 'name', ''))} of the repository "
            f"{_sheet_name(getattr(row, 'repo', ''))}.")
    why = f"It qualifies because it is {_WT_QUALIFIES_ONE}."
    size = wt_size_line((row,))
    size = (size[0].upper() + size[1:] + ".") if size else ""
    return title, "\n\n".join(p for p in (what, why, size, _wt_says(1)) if p), "Move to Trash"


def worktree_trash_all_sheet(rows: Sequence[Any]) -> tuple[str, str, str]:
    """One sheet for the button over every offered row: how many, in how many repositories,
    each repository and folder by name with its size, why they qualify, that nothing is deleted
    and the two costs."""
    rows = tuple(rows)
    n = len(rows)
    repos = sorted({str(getattr(r, "repo", "")) for r in rows})
    rnoun = "repository" if len(repos) == 1 else "repositories"
    lines = [f"• {wt_name(r, 2 * WORKTREES_NAME_CHARS)}: {wt_size(r)}" for r in rows]
    what = f"{_plural(n, 'worktree folder')} in {len(repos)} {rnoun}:"
    why = (f"They qualify because each is {_WT_QUALIFIES_ONE}." if n > 1
           else f"It qualifies because it is {_WT_QUALIFIES_ONE}.")
    size = wt_size_line(rows)
    size = size[0].upper() + size[1:] + "."
    message = "\n".join([what] + lines) + "\n\n" + "\n\n".join((why, size, _wt_says(n)))
    return f"Move {_plural(n, 'worktree')} to the Trash?", message, f"Move {n} to Trash"


def worktree_put_back_sheet(item: Any) -> tuple[str, str, str]:
    """The sheet in front of Put back: which folder, where it goes, and what is checked first."""
    title = f"Put back {wt_name(item)}?"
    moved = getattr(item, "moved_at", None)
    when = f" It went to the Trash at {wt_clock(moved)}." if moved else ""
    message = (f"{wt_name(item, 2 * WORKTREES_NAME_CHARS)} goes back from the Trash to its old place.{when}\n\n"
               "First the panel checks that the Trash still holds it, that git still lists it and that its "
               "old place is free; if any of these fails, nothing moves. Put back, it works as a worktree "
               "again at once.")
    return title, message, "Put back"
