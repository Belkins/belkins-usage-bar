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
    worktree_trash_tier: Callable[[str, Sequence[Any]], Any] = _noop
    """Ask, then move one tier's group (SPEC-CAPACITY 15.2, 15.4): ``tier`` is ``safe``,
    ``yours`` or ``local`` and ``rows`` the snapshot's rows the group drew. The app keeps only
    the rows whose own tier is ``tier``, builds :func:`worktree_trash_tier_sheet` from them and,
    on yes, sends ``TrashAsk(tokens, allow=(tier,))`` with exactly their tokens. ``work`` is
    never a group: it goes one folder at a time through :attr:`worktree_trash_one`."""
    worktree_trash_one: Callable[[Any], Any] = _noop
    """Ask, then move one row of any tier, with :func:`worktree_trash_one_sheet` (which for a
    ``work`` row says what only that folder holds) and ``allow`` set to the row's own tier."""
    worktree_trash_stop: Callable[[], Any] = _noop
    """End the batch that is moving after the folder in hand. Asks nothing: it moves nothing,
    and every folder already in the Trash keeps its Put back."""
    worktree_put_back: Callable[[Any], Any] = _noop
    """Ask, then put back one ``worktrees.TrashedWorktree``."""
    worktree_reveal: Callable[[Any], Any] = _noop
    """Show one row's folder in Finder through the worker, by its token; asks nothing."""
    session_end: Callable[[Any], Any] = _noop
    """Ask, then end: one ``control.SessionLine`` of the published room whose ``can_end`` is
    true. The app builds :func:`session_end_sheet` from it and, on yes, sends its identity to
    the worker, which reads the registry and the process table again before the one SIGTERM
    (SPEC-CAPACITY 15.6)."""
    session_open_folder: Callable[[Any], Any] = _noop
    """Show one ``control.SessionLine``'s folder in Finder; asks nothing. The app sends only the
    row's identity ``(pid, start_us)``: the worker reads the folder again from the registry for
    that pid and process start, and a session that is gone or changed reveals nothing and says
    so once in the menu. The path is never drawn, logged or put in JSON (SPEC-CAPACITY 18.1)."""
    pick_worktree_root: Callable[[], Any] = _noop
    """Choose the worktree search root with the system's folder picker, stored as
    ``worktree_root`` through the settings writer; a cancelled picker changes nothing
    (SPEC-CAPACITY 18.2)."""
    app_quit: Callable[[Any], Any] = _noop
    """Ask, then quit: one ``apps.AppOffer`` of the published snapshot whose ``can_quit`` is
    true. The app builds :func:`app_quit_sheet` from it and, on yes, sends its identity
    ``(bundle_id, pid, launched_at)`` to the worker, which lists the running apps again before
    the one polite quit (SPEC-CAPACITY 16.3)."""
    app_restart: Callable[[Any], Any] = _noop
    """Ask, then restart: as :attr:`app_quit`, with :func:`app_restart_sheet`; the app is opened
    again only once it has quit."""
    pin_session_dir: Callable[[str, int], Any] = _noop
    unpin_session_dir: Callable[[str], Any] = _noop
    export_csv: Callable[[], Any] = _noop
    update_app: Callable[[], Any] = _noop
    check_updates: Callable[[], Any] = _noop
    quit_app: Callable[[], Any] = _noop
    render_live_title: Callable[[], str] = lambda: ""
    attention_extras: tuple[str, ...] = field(default_factory=tuple)
    containers_read: Callable[[], Any] = _noop
    """Ask the worker for one read of the containers inside the VM (SPEC-CAPACITY 19.3): called
    when the person opens the Memory page. The worker reads at most once a minute and never
    while memory is critical; the result arrives as ``snapshot.containers``."""
    app_open: Callable[[Any], Any] = _noop
    """Open the app of one ``apps.AppOffer`` by its bundle id (SPEC-CAPACITY 19.3: the container
    app, whose own settings hold the VM's memory limit). Asks nothing; the worker lists the
    running apps again and opens only an app the published offers name."""


def build_blocks(theme: str, snapshot: Any, now: float, actions: ThemeActions) -> list[Any]:
    """``themes/<theme>.py: build(snapshot, now, actions)`` as a list of Blocks.

    Raises ``ValueError`` for a name outside :data:`THEMES` (the text layouts
    are not block themes) and lets a theme's own exception propagate: the app
    catches it and falls back to the glance layout for that rebuild.
    """
    if theme not in THEMES:
        raise ValueError(f"not a card theme: {theme!r}")
    return list(_theme_module(theme).build(snapshot, now, actions))


def _theme_module(theme: str) -> Any:
    """``themes/<theme>.py`` for a name in :data:`THEMES` (the one import by name here)."""
    return importlib.import_module(f"{__name__}.{theme}")


def menu_opened(theme: str) -> None:
    """The menu of card theme *theme* is opening: its module's ``menu_opened()``, when it has one
    (the Belkins Memory page counts an opening, SPEC-CAPACITY 19.3). Any other name does
    nothing; a theme's own exception propagates to the app, which logs it by type."""
    if theme not in THEMES:
        return
    hook = getattr(_theme_module(theme), "menu_opened", None)
    if callable(hook):
        hook()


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


def _read_load(value: Any) -> float | None:
    """A load average the engine read, or ``None`` (``Machine.load15`` is ``None`` when unread)."""
    import math

    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) and number >= 0.0 else None


def _read_count(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def machine_cores_words(machine: Any) -> str:
    """``6 Super and 12 Performance cores`` from ``Machine.core_kinds`` (SPEC-CAPACITY 19.5 as
    joined): each kind under the Mac's OWN name, fastest first, never a word of ours for a kind.
    ``""`` when the field is empty (unread, or a Mac with one kind) or any pair is not whole: a
    half list would read as the whole processor."""
    kinds = getattr(machine, "core_kinds", None)
    if not isinstance(kinds, tuple) or not kinds:
        return ""
    parts: list[str] = []
    for pair in kinds:
        try:
            name, count = pair
        except (TypeError, ValueError):
            return ""
        name_s = " ".join(str(name or "").split()) if isinstance(name, str) else ""
        if not name_s or _read_count(count) is None:
            return ""
        parts.append(f"{count} {name_s}")
    words = parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]
    return f"{words} cores"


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
        # SPEC-CAPACITY 19.5: the 15-minute load beside the one- and five-minute loads, only when
        # it was read (``None`` otherwise: a load of 0.0 drawn for an unread figure would read
        # as an idle Mac).
        load15 = _read_load(getattr(m, "load15", None))
        cpu = (f"load {m.load1:.1f} / {m.load5:.1f} / {load15:.1f} on {cores}" if load15 is not None
               else f"load {m.load1:.1f} on {cores}")
        cpu_tip = "Load over 1, 5 and 15 minutes: how many threads wanted a core, on average." \
            if load15 is not None else ""
        # The kinds of core go in the tip, in the Mac's own names; nothing when unread.
        core_kinds = machine_cores_words(m)
        if core_kinds:
            cpu_tip = "\n".join(part for part in (cpu_tip, f"The processor has {core_kinds}.") if part)
        if m.cpu_busy_pct is not None:
            cpu = f"{m.cpu_busy_pct:.0f}% busy · {cpu}"
        swap = f"{C.fmt_size(m.swap_used)} in use"
        if m.swap_total:
            swap += f" of {C.fmt_gb(m.swap_total)}"
        # SPEC-CAPACITY 18.1: the swap growth over ten minutes and the compressor's size, in the
        # words ``bswap capacity`` prints. The engine keeps 0 for a figure it has not read (the
        # growth needs ten minutes of samples; the compressor's counters come with the host
        # read), so a zero is left out rather than drawn as a measured nothing.
        growth = int(getattr(m, "swap_growth_10min", 0) or 0)
        if growth > 0:
            swap += f" · {C.fmt_size(growth)} more in 10 min"
        occupied = int(getattr(m, "compressor_occupied", 0) or 0)
        stored = int(getattr(m, "compressor_stored", 0) or 0)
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
            *((CapacityRow("machine", "Compressor",
                           f"{C.fmt_gb(occupied)} of RAM holding {C.fmt_gb(stored)}" if stored > 0
                           else f"{C.fmt_gb(occupied)} of RAM",
                           tip="The memory compressor: how much RAM it occupies, and how much memory it "
                               "holds there in compressed form."),) if occupied > 0 else ()),
            CapacityRow(
                "machine",
                "Pressure",
                _UNREAD if pressure == "unknown" else pressure,
                tone={"warning": "warn", "critical": "crit"}.get(pressure, ""),
            ),
            CapacityRow("machine", "CPU", cpu, tip=cpu_tip),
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


def session_end_sheet(line: Any, *, at: float | None = None) -> tuple[str, str, str]:
    """``(title, body, button)`` in front of ending one idle session (SPEC-CAPACITY 15.6):
    the title names the session; the body says how long it has been idle, how much memory it
    holds, that its conversation is saved and that ``claude --resume`` in its folder continues
    it. Built from the row alone (no path, no id, nothing read on the AppKit thread); the words
    are :func:`session_end.sheet`'s, which the CLI prints too. *at* is the room's
    ``built_at``; without it the idle time is left out rather than guessed."""
    from .. import control, session_end

    # The name through the one reader (SPEC-CAPACITY 19.6): a line made elsewhere may carry a
    # name that is a path, which the sheet would print twice.
    name = control.safe_name(getattr(line, "name", ""), str(getattr(line, "place", "") or ""))
    if name != getattr(line, "name", None):
        try:
            line = replace(line, name=name)
        except TypeError:  # not a dataclass: a stand-in with the same fields
            line = _Named(line, name)
    return session_end.sheet(line, at=at)


class _Named:
    """*inner* with ``name`` replaced, for a row that is not a dataclass."""

    def __init__(self, inner: Any, name: str) -> None:
        self._inner, self.name = inner, name

    def __getattr__(self, attr: str) -> Any:
        return getattr(self._inner, attr)


def app_quit_sheet(offer: Any) -> tuple[str, str, str]:
    """``(title, body, button)`` in front of quitting one app (SPEC-CAPACITY 16.3): its name,
    its memory, what stops with it (its windows; for Antigravity its agents; for the container
    VM its containers), and that it may ask to save. Built from the offer alone; the words are
    :func:`apps.sheet`'s, which ``bswap apps quit`` prints too."""
    from .. import apps

    return apps.sheet(offer, "quit")


def app_restart_sheet(offer: Any) -> tuple[str, str, str]:
    """As :func:`app_quit_sheet`, and that the app is opened again once it has quit, while
    whether it reopens its windows is its own setting: the sheet never promises it."""
    from .. import apps

    return apps.sheet(offer, "restart")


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
    "live_session": "made in a live session",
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


def _wt_costs(n: int) -> str:
    """The two costs of SPEC-CAPACITY 14.5, in plain words: true of every move, whatever the tier."""
    return ("Two costs. " + ("Its branch stays" if n == 1 else "Each branch stays")
            + " reserved (it cannot be checked out in another folder) until git's record of the folder is "
              "pruned. Put back works only while this panel keeps running and nothing prunes that record.")


def _wt_says(n: int) -> str:
    """That nothing is deleted, and the two costs of SPEC-CAPACITY 14.5, in plain words."""
    one = n == 1
    return (("Nothing is deleted: the folder goes to the Trash as it is, its branch is not touched, and git's "
             "record of the folder is left alone." if one else
             "Nothing is deleted: each folder goes to the Trash as it is, no branch is touched, and git's "
             "record of each folder is left alone.")
            + "\n\n" + _wt_costs(n))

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
# The widget's view models (SPEC-CAPACITY 15.8, wave 3): worktree groups by tier, the memory
# bar's parts, the holders, the savers that have an action, and the start-another answer.
# Pure like the views above: built from the snapshot alone, so the overview and every page
# count the same rows and draw the same figures.
# ---------------------------------------------------------------------------

WT_TIER_ORDER: tuple[str, ...] = ("safe", "yours", "local", "work", "")
"""The groups in the order a page lists them; ``""`` is the rows that stay."""

WT_TIER_TITLES: dict[str, str] = {
    "safe": "Can go",
    "yours": "Made by you or Codex",
    "local": "Hold local files",
    "work": "Hold work",
    "": "Stay",
}

WT_TIER_LINES: dict[str, str] = {
    "safe": "Made by Claude Code, clean, on a branch; only caches and build output inside",
    "yours": "Clean and on a branch; made by hand or by Codex, not by Claude Code",
    "local": "Clean and on a branch, but with ignored files that are not caches",
    "work": "Uncommitted changes, or commits on no branch; one folder at a time",
}
"""The one plain line under each group's title. ``Stay`` says why in words, counted
(:func:`_wt_stay_line`)."""

_WT_STAY_WORDS: tuple[tuple[str, str], ...] = (
    ("in_use", "in use"),
    ("locked", "locked"),
    ("leased", "kept by the app"),
    ("recent", "changed in the last two hours"),
    ("gone", "folder gone"),
    ("unknown", "not read"),
)


def wt_tier(row: Any) -> str:
    """The row's group: one of :data:`WT_TIER_ORDER`. A tier the engine adds later is a row the
    widget offers no action for, so it stays (``""``)."""
    tier = str(getattr(row, "tier", "") or "")
    return tier if tier in WT_TIER_ORDER else ""


def wt_size_of(rows: Sequence[Any]) -> tuple[int | None, bool]:
    """``(bytes, floor)`` for *rows* together: the sum of the sizes that were read and whether
    that sum is a floor (a row unsized or partial, SPEC-CAPACITY 15.5). ``None`` when no row
    was sized: never a zero that was not measured."""
    known = [int(s) for s in (getattr(r, "size_min", None) for r in rows) if s is not None]
    if not known:
        return None, True
    floor = len(known) < len(rows) or any(bool(getattr(r, "size_partial", False)) for r in rows)
    return sum(known), floor


def wt_size_text(size: int | None, floor: bool) -> str:
    """``at least 6.4 GB`` or ``size not read``. Always a floor (SPEC 14.7): a size is the private
    size of the files only that folder holds, so even a complete walk says "at least"; *floor* is
    kept for callers that still pass it."""
    from .. import capacity as C

    if size is None:
        return "size not read"
    return "at least " + C.fmt_size(size)


def _wt_largest_first(rows: Sequence[Any]) -> tuple[Any, ...]:
    """Largest first; an unsized row last (it is not known to be large); ties by name."""
    return tuple(sorted(rows, key=lambda r: (getattr(r, "size_min", None) is None,
                                             -int(getattr(r, "size_min", 0) or 0),
                                             str(getattr(r, "repo", "")), str(getattr(r, "name", "")))))


def _wt_stay_line(rows: Sequence[Any]) -> str:
    """``18 folder gone, 11 changed in the last two hours, 4 for other reasons``."""
    counts: dict[str, int] = {}
    other = 0
    words = dict(_WT_STAY_WORDS)
    for row in rows:
        word = words.get(str(getattr(row, "state", "")))
        if word is None:
            other += 1
        else:
            counts[word] = counts.get(word, 0) + 1
    parts = [f"{n} {w}" for w, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]
    if other:
        parts.append(f"{other} for other reasons")
    return ", ".join(parts)


@dataclass(frozen=True)
class WorktreeTier:
    """One group of the Worktrees page: its rows (the snapshot's own objects, largest first),
    their summed size and whether that is a floor, and the plain line under its title."""

    tier: str
    title: str
    line: str
    rows: tuple[Any, ...]
    size: int | None
    floor: bool

    @property
    def count(self) -> int:
        return len(self.rows)

    @property
    def size_text(self) -> str:
        return wt_size_text(self.size, self.floor)

    @property
    def page(self) -> str:
        """The widget page that opens this group: ``wt:safe`` ... ``wt:stay``."""
        return "wt:" + (self.tier or "stay")


def worktree_tiers(snap: Any) -> tuple[WorktreeTier, ...] | None:
    """The groups of SPEC-CAPACITY 15.2 for *snap*, present only with rows, in
    :data:`WT_TIER_ORDER`; ``None`` without a snapshot or when its read failed (nothing is
    counted then, never a zero)."""
    if snap is None or not bool(getattr(snap, "ok", False)):
        return None
    by_tier: dict[str, list[Any]] = {}
    for row in tuple(getattr(snap, "items", ()) or ()):
        by_tier.setdefault(wt_tier(row), []).append(row)
    out: list[WorktreeTier] = []
    for tier in WT_TIER_ORDER:
        rows = by_tier.get(tier)
        if not rows:
            continue
        size, floor = wt_size_of(rows)
        line = WT_TIER_LINES.get(tier) or _wt_stay_line(rows)
        out.append(WorktreeTier(tier, WT_TIER_TITLES[tier], line, _wt_largest_first(rows), size, floor))
    return tuple(out)


def worktree_tier(snap: Any, tier: str) -> WorktreeTier | None:
    """One group of :func:`worktree_tiers`, or ``None`` when it has no row."""
    return next((g for g in worktree_tiers(snap) or () if g.tier == tier), None)


def wt_total_line(snap: Any) -> str:
    """``281 worktrees · at least 112.1 GB``: the count and the sum of every sized row. No
    headline adds groups together; ``Worktrees not read`` when nothing was counted."""
    if snap is None or not bool(getattr(snap, "ok", False)):
        return "Worktrees not read"
    items = tuple(getattr(snap, "items", ()) or ())
    n = len(items)
    head = f"{n} worktree{'' if n == 1 else 's'}" + (" so far" if bool(getattr(snap, "partial", False)) else "")
    size, floor = wt_size_of(items)
    return head if size is None else f"{head} · {wt_size_text(size, floor)}"


WT_WHY_SHOWN = 2
"""Reasons the one ``Nothing can go`` line names before ``and N more`` (SPEC-CAPACITY 18.2): the
line is one line on the overview's disk card; the tooltip lists every reason."""


def _wt_why_words(code: str) -> str:
    """A reason code of the engine in the words the worktree rows already use, the shortest
    first so the line stays one line: the quiet line's words (:data:`_WT_REST`, ``in use``,
    ``recent``), else the title of what could be lost (:data:`_WT_LOST`, ``changes``), else the
    reasons a folder is kept (:data:`_WT_WHY_KEPT`), else the code itself with its underscores as
    spaces (a code added later is still told, never dropped)."""
    rest = dict(_WT_REST)
    if code in rest:
        return rest[code]
    lost = {key: title.lower() for key, title, _what in _WT_LOST}
    if code in lost:
        return lost[code]
    if code in _WT_WHY_KEPT:
        return _WT_WHY_KEPT[code]
    return " ".join(code.replace("_", " ").split()) or "not judged yet"


def wt_why_counts(snap: Any) -> tuple[tuple[str, int], ...]:
    """``WorktreeSnapshot.counts_why`` (SPEC-CAPACITY 18.2) as ``(words, count)`` pairs, the
    commonest first as the engine gave them; pairs that do not parse, or count nothing, are
    left out. Empty when the snapshot has no such field (an engine before wave 6)."""
    out: list[tuple[str, int]] = []
    for pair in tuple(getattr(snap, "counts_why", ()) or ()):
        try:
            code, n = str(pair[0] or ""), int(pair[1])
        except (TypeError, ValueError, IndexError):
            continue
        if n > 0:
            out.append((_wt_why_words(code), n))
    return tuple(out)


def wt_why_none_line(snap: Any) -> tuple[str, str]:
    """``(line, tooltip)`` for the overview's disk card when no folder may go (SPEC-CAPACITY 18.2):
    ``Nothing can go: changes (12), in use (3) and 4 more``, the commonest
    reason first, at most :data:`WT_WHY_SHOWN` reasons and then the folders of the rest. The
    tooltip names every reason with its count. ``("", "")`` when the engine gave no counts: the
    card keeps its own words then, never a reason made up here. While the read is partial the
    line says ``Nothing can go so far:``: a folder not judged yet may still prove safe, and the
    counts leave such folders out, so only a complete read may say nothing can go."""
    pairs = wt_why_counts(snap)
    if not pairs:
        return "", ""
    shown = ", ".join(f"{words} ({n})" for words, n in pairs[:WT_WHY_SHOWN])
    rest = sum(n for _w, n in pairs[WT_WHY_SHOWN:])
    head = "Nothing can go so far" if bool(getattr(snap, "partial", False)) else "Nothing can go"
    line = f"{head}: {shown}" + (f" and {rest} more" if rest else "")
    tip = "Why each folder stays, as the last read judged it:\n" + "\n".join(f"{words}: {n}" for words, n in pairs)
    return line, tip


def wt_aside_line(snap: Any) -> str:
    """``Moved aside earlier: 3 folders, 1.2 GB`` from ``WorktreeSnapshot.aside`` (SPEC-CAPACITY
    18.2): the ``.ccd-trash`` folders an earlier tool left beside the repositories. Never a name
    of theirs; ``at least`` while the walk was partial; ``size not read`` without a figure. Empty
    when there is no aside (none found, or the read did not get there)."""
    aside = getattr(snap, "aside", None) if snap is not None else None
    if aside is None:
        return ""
    try:
        count = int(getattr(aside, "count", 0) or 0)
    except (TypeError, ValueError):
        return ""
    if count <= 0:
        return ""
    from .. import capacity as C

    size = getattr(aside, "size_min", None)
    if size is None:
        size_s = "size not read"
    else:
        size_s = ("at least " if bool(getattr(aside, "partial", False)) else "") + C.fmt_size(int(size))
    return f"Moved aside earlier: {count} folder{'' if count == 1 else 's'}, {size_s}"


def _last_part(value: Any, limit: int = 32) -> str:
    """The last path part of *value*, one line, at most *limit* characters: a name the engine
    gives is a name, and anything shaped like a path is cut to its last part before drawing."""
    text = " ".join(str(value or "").split()).rstrip("/")
    text = text.rsplit("/", 1)[-1]
    return text[:limit]


def wt_keeps(row: Any) -> str:
    """What a ``local`` or ``work`` folder keeps, for its row: ``keeps .env, media and 2 more``
    (from ``local_names`` and ``local_count``), or a ``work`` row's evidence in its first clause
    (``3 uncommitted or untracked files``). Empty for the other groups."""
    tier = wt_tier(row)
    if tier == "local":
        names = [n for n in (_last_part(x) for x in tuple(getattr(row, "local_names", ()) or ())) if n][:3]
        count = int(getattr(row, "local_count", 0) or 0)
        if not names:
            return "keeps ignored files that are not caches"
        more = count - len(names)
        return "keeps " + ", ".join(names) + (f" and {more} more" if more > 0 else "")
    if tier == "work":
        evidence = " ".join(str(getattr(row, "evidence", "") or "").split())
        return evidence.split(":")[0].split(";")[0].split(" (")[0].strip() or "holds work"
    return ""


SYSTEM_PROCESS_NAMES: dict[str, str] = {
    "fseventsd": "macOS file events service",
    "WindowServer": "macOS window server",
    "kernel_task": "macOS kernel",
}


def system_process_name(name: Any) -> str:
    """``macOS file events service (system)``; any other process ``<name> (system)``. A system
    process carries no action anywhere in the widget: the panel cannot end it."""
    raw = _last_part(name, 40) or "process"
    return f"{SYSTEM_PROCESS_NAMES.get(raw, raw)} (system)"


@dataclass(frozen=True)
class MemoryParts:
    """The memory bar's parts, each measured or ``None`` (drawn as a dash, never a zero).

    ``sessions`` is the Claude Code sessions' footprints, ``other_apps`` the other apps' and AI
    tools', ``rest`` what the other processes claimed (``claimed`` less those two, drawn
    "Everything else"), ``free`` what macOS calls available; ``ram`` the RAM fitted."""

    sessions: int | None = None
    other_apps: int | None = None
    rest: int | None = None
    free: int | None = None
    ram: int | None = None
    claimed: int | None = None
    swap: int | None = None
    wall: float | None = None

    @property
    def over(self) -> int | None:
        """How much more is claimed than the RAM holds, or ``None`` (not over, or not read)."""
        if self.claimed is None or self.ram is None or self.claimed <= self.ram:
            return None
        return self.claimed - self.ram


MEMORY_KEY: tuple[tuple[str, str], ...] = (
    ("sessions", "Sessions"),
    ("other_apps", "Other apps"),
    ("rest", "Everything else"),
    ("free", "Free"),
)
"""The bar's parts in drawing order with their key's words."""


def memory_parts(cap: Any) -> MemoryParts:
    """:class:`MemoryParts` for a Capacity reading; every part ``None`` without a current one."""
    from .. import capacity as C

    if cap is None or not bool(getattr(cap, "ok", False)) or getattr(cap, "machine", None) is None:
        return MemoryParts()
    m = cap.machine
    loads = tuple(getattr(cap, "sessions", ()) or ())
    sessions = sum(int(s.footprint) for s in loads)  # the reading lists every session: none is a measured 0
    groups = [g for g in tuple(getattr(cap, "other_apps", ()) or ()) + tuple(getattr(cap, "tools", ()) or ())
              if str(getattr(g, "kind", "")) != C.KIND_RESIDENT]
    other = sum(int(g.footprint) for g in groups)
    claimed = int(m.wanted) if m.wanted is not None and m.ram_total else None
    rest = None
    if claimed is not None:
        left = claimed - sessions - other
        rest = left if left >= 0 else None
    return MemoryParts(
        sessions=sessions,
        other_apps=other,
        rest=rest,
        free=int(m.available) if m.available is not None else None,
        ram=int(m.ram_total) if m.ram_total else None,
        claimed=claimed,
        swap=int(m.swap_used) if m.swap_used is not None else None,
        wall=C.wall_share(m),
    )


@dataclass(frozen=True)
class MemoryHolder:
    """One row of ``Holding most``: an app (quitting it frees about that much) or a system
    process (no action)."""

    title: str
    bytes: int
    system: bool
    tip: str
    key: str = ""
    """The Capacity group's key (``app:Dia``, ``chatgpt_codex``, ``container_vm``): the one an app
    offer carries (SPEC-CAPACITY 16.3). Empty for a system process, which no offer ever matches."""


def memory_holders(cap: Any, limit: int = 4) -> tuple[MemoryHolder, ...]:
    """Other apps and AI tools, and system processes of 1 GB or more, the largest first."""
    from .. import capacity as C

    if cap is None or not bool(getattr(cap, "ok", False)):
        return ()
    out: list[MemoryHolder] = []
    for g in tuple(getattr(cap, "other_apps", ()) or ()) + tuple(getattr(cap, "tools", ()) or ()):
        if str(getattr(g, "kind", "")) == C.KIND_RESIDENT or not int(getattr(g, "footprint", 0) or 0):
            continue
        name = _cap_name(g.label)
        size = int(g.footprint)
        out.append(MemoryHolder(name, size, False,
                                f"{name}: {C.fmt_size(size)}. Quit it to free this: about {C.fmt_size(size)}.",
                                str(getattr(g, "key", "") or "")))
    for row in tuple(getattr(cap, "system_big", ()) or ()):
        size = int(getattr(row, "footprint", 0) or 0)
        if size <= 0:
            continue
        name = system_process_name(getattr(row, "name", ""))
        out.append(MemoryHolder(name, size, True,
                                f"{name}: {C.fmt_size(size)}. Part of macOS: the panel offers no action for it."))
    out.sort(key=lambda h: (-h.bytes, h.title))
    return tuple(out[:limit])


# ---- Quit and Restart on the Memory page (SPEC-CAPACITY 16.3, Drawn) ----------------------------
#
# The offers come from the snapshot (``UiSnapshot.apps``, the apps engine's ``AppOffer`` rows) and
# are read with ``getattr`` and a default, so a build without them draws the page of wave 3. A
# holder row is matched to an offer by the Capacity group's key only: a title can repeat or be
# cut, and a pill sent to the wrong app would quit something the person did not choose.

APP_QUIT_LABEL = "Quit…"
APP_RESTART_LABEL = "Restart…"
APP_TREND_WINDOW_MIN = 360.0
"""The history line's window: six hours at one point a minute (16.3)."""
APP_TREND_GAP_S = 90.0
"""Two timed points further apart than this are not joined: a minute the panel did not read is
a gap in the line, never a slope it guessed. One a minute is 60 s apart; one minute missed is
120 s, so the bound sits between them."""
_NOTE_CHARS = 160


def app_offer_for(holder: MemoryHolder, apps: Any) -> Any | None:
    """The offer whose key is *holder*'s, or ``None``: always ``None`` for a system process and
    for a row with no key, whatever the offers say."""
    if holder.system or not holder.key:
        return None
    for offer in tuple(apps or ()):
        if str(getattr(offer, "key", "") or "") == holder.key:
            return offer
    return None


def holder_quit_reach(holder: MemoryHolder, offer: Any | None) -> int | None:
    """The bytes a quit of *holder*'s app reaches when that is less than the row's figure, else
    ``None``. A row is a whole Capacity group (the container VM's holds every runtime's VM), but
    a quit reaches only what its offer measured (``AppOffer.footprint``), the figure its sheet
    shows: a promise beside the row names that, never the group's (SPEC-CAPACITY 17.7)."""
    if holder.system or offer is None:
        return None
    reach = getattr(offer, "footprint", None)
    if isinstance(reach, bool) or not isinstance(reach, int) or reach <= 0 or reach >= holder.bytes:
        return None
    return int(reach)


def holder_quit_words(holder: MemoryHolder, offer: Any | None) -> str:
    """``Quit frees about 4.6 GB of it`` where a quit reaches less than the row's figure, else
    ``""``: the one spelling the row's tooltip and its accessibility words use."""
    from .. import capacity as C

    reach = holder_quit_reach(holder, offer)
    return "" if reach is None else f"Quit frees about {C.fmt_size(reach)} of it"


def holder_tip(holder: MemoryHolder, offer: Any | None) -> str:
    """*holder*'s tooltip sentence: its own, or, where a quit reaches less than its figure, the
    figure and what the quit frees (:func:`holder_quit_words`), never a promise of the whole."""
    from .. import capacity as C

    words = holder_quit_words(holder, offer)
    return f"{holder.title}: {C.fmt_size(holder.bytes)}. {words}." if words else holder.tip


def holder_app_pills(holder: MemoryHolder, offer: Any | None) -> tuple[str, ...]:
    """The pills a holder row draws, left to right: ``Quit…`` where the offer allows a quit and
    ``Restart…`` where it allows a restart; none for a system process or a row with no offer."""
    if holder.system or offer is None:
        return ()
    out: list[str] = []
    if bool(getattr(offer, "can_quit", False)):
        out.append(APP_QUIT_LABEL)
    if bool(getattr(offer, "can_restart", False)):
        out.append(APP_RESTART_LABEL)
    return tuple(out)


def holder_app_note(holder: MemoryHolder, offer: Any | None) -> str:
    """The tooltip line that says why a move is not offered, in the offer's own words
    (``offer.note``); empty when everything is offered or there is no offer at all."""
    if holder.system or offer is None:
        return ""
    pills = holder_app_pills(holder, offer)
    if len(pills) == 2:
        return ""
    note = " ".join(str(getattr(offer, "note", "") or "").split())
    if len(note) > _NOTE_CHARS:
        note = note[: _NOTE_CHARS - 1].rstrip() + "…"
    why = note or "not read"
    if not pills:
        return f"Quit and Restart not offered: {why}"
    return f"{'Restart' if pills == (APP_QUIT_LABEL,) else 'Quit'} not offered: {why}"


def holder_app_reason(holder: MemoryHolder, offer: Any | None) -> str:
    """The few words drawn where the buttons would be, for an app with an offer and neither
    button (:func:`apps.short_note`); empty otherwise. The tooltip keeps the whole note."""
    if holder.system or offer is None or holder_app_pills(holder, offer):
        return ""
    from ..apps import short_note

    return short_note(str(getattr(offer, "note", "") or ""))


@dataclass(frozen=True)
class AppTrend:
    """An offered app's memory over the last six hours, from measured points only.

    ``segments`` are runs of points joined by a line, each ``(minutes before the newest point,
    bytes)``, oldest first; a minute that was not read splits a run. ``points`` counts them all."""

    segments: tuple[tuple[tuple[float, int], ...], ...]
    points: int
    span_min: float
    low: int
    high: int
    last: int


def _trend_value(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value != value or value < 0 or value == float("inf"):
        return None  # NaN, a negative count or infinity is not a reading
    return int(value)


def app_trend(offer: Any | None) -> AppTrend | None:
    """The six-hour line of *offer*'s ``history``, or ``None`` when fewer than two points were
    measured: one point is not a line, and nothing is ever filled in.

    ``history`` is read in either shape the engine may keep, oldest first: bare byte counts, one
    a minute (``None`` for a minute not read), or ``(epoch seconds, bytes)`` pairs. A point that
    is not a number of bytes is dropped, never read as zero."""
    if offer is None:
        return None
    raw = tuple(getattr(offer, "history", ()) or ())
    timed: list[tuple[float, int | None]] = []
    stamped = any(isinstance(p, (tuple, list)) for p in raw)
    for i, p in enumerate(raw):
        if stamped:
            if not isinstance(p, (tuple, list)) or len(p) != 2:
                continue
            t = p[0]
            if isinstance(t, bool) or not isinstance(t, (int, float)) or t != t:
                continue
            timed.append((float(t), _trend_value(p[1])))
        else:
            timed.append((float(i) * 60.0, _trend_value(p)))
    if stamped:
        timed.sort(key=lambda tv: tv[0])
    known = [(t, v) for t, v in timed if v is not None]
    if not known:
        return None
    newest = known[-1][0]
    segments: list[list[tuple[float, int]]] = []
    cur: list[tuple[float, int]] = []
    prev_t: float | None = None
    for t, v in timed:
        age = (newest - t) / 60.0
        if v is None or age > APP_TREND_WINDOW_MIN or age < 0:
            continue  # a minute not read leaves its neighbours more than the gap apart: split below
        if cur and prev_t is not None and t - prev_t > APP_TREND_GAP_S:
            segments.append(cur)
            cur = []
        cur.append((age, v))
        prev_t = t
    if cur:
        segments.append(cur)
    values = [v for seg in segments for _, v in seg]
    if len(values) < 2:
        return None
    return AppTrend(
        segments=tuple(tuple(seg) for seg in segments),
        points=len(values),
        span_min=segments[0][0][0],
        low=min(values),
        high=max(values),
        last=segments[-1][-1][1],
    )


def trend_span_words(minutes: float) -> str:
    """``6 h``, ``2 h 10 min``, ``40 min``: how far back the measured points go."""
    total = int(round(minutes))
    if total < 60:
        return f"{max(1, total)} min"
    h, m = divmod(total, 60)
    return f"{h} h" if not m else f"{h} h {m} min"


def app_trend_tip(title: str, trend: AppTrend) -> str:
    from .. import capacity as C

    return (f"{title} over the last {trend_span_words(trend.span_min)} ({trend.points} points, one a minute): "
            f"low {C.fmt_size(trend.low)}, high {C.fmt_size(trend.high)}, latest {C.fmt_size(trend.last)}.")


SAVER_ACTIONS: tuple[str, ...] = ("sessions", "stop_all")
"""The savers the widget lists under ``Ways to free memory here``: the ones it can act on."""


def mac_savers(room: Any) -> tuple[Any, ...]:
    """The room's savers that have an action, in the room's order (largest first). The
    overview's figures and the Memory page's list are both this tuple, so they agree."""
    return tuple(s for s in tuple(getattr(room, "savers", ()) or ()) if str(getattr(s, "action", "")) in SAVER_ACTIONS)


START_REASON_WORDS: dict[str, str] = {
    "memory_critical": "memory is critical",
    "quota_full": "every account is at its limit",
    "swapping": "the Mac is swapping",
    "memory_wall": "compressed memory is at the limit",
    "no_headroom": "no free memory for one more",
    "wall_near": "compressed memory is near the limit",
    "pressure_warning": "memory pressure is high",
    "few_left": "only a little memory is left",
    "heat": "the Mac is running hot",
    "cpu": "the processor is saturated",
    "quota_switch": "an account switch is due",
    "quota_unknown": "accounts not read",
    "machine_unknown": "memory not read",
    "machine_stale": "the reading is old",
    "capacity_off": "Mac readings are off",
}
"""``room.start.reasons`` one to one in plain words (the wall's two take the share when read)."""


@dataclass(frozen=True)
class MacAnswer:
    """The answer card: a figure (``+5``, ``No``, a dash), the verdict words, at most two
    reasons, the tone of all three, and the one line every page repeats."""

    figure: str
    words: str
    reasons: tuple[str, ...]
    tone: str
    line: str
    tip: str


UNKNOWN_MARK = "-"
"""What a figure that was not read draws in the answer and the key."""


def mac_answer(room: Any, cap: Any = None) -> MacAnswer:
    """The answer to "can I start another agent", from the control room's ``start`` alone."""
    from .. import capacity as C
    from .. import control as CTL

    if room is None:
        line = "Start another: not known, sessions could not be read"
        return MacAnswer(UNKNOWN_MARK, "Not read yet", ("sessions could not be read",), "", line, line)
    start = room.start
    share = C.wall_share(getattr(cap, "machine", None)) if cap is not None else None
    reasons: list[str] = []
    for code in tuple(start.reasons or ()):
        word = START_REASON_WORDS.get(str(code))
        if not word:
            continue
        if code in ("memory_wall", "wall_near") and share is not None:
            word = f"compressed memory is at {C.wall_pct(share)}% of what macOS allows"
        reasons.append(word)
    machine = str(start.machine or "")
    verdict = str(start.verdict or "unknown")
    number = start.number
    if verdict == "no":
        figure, words = "No", ("Full" if machine == "no" else "Not now")
    elif machine == "unknown" or (verdict == "unknown" and number is None):
        figure, words = UNKNOWN_MARK, "Not read yet"
    elif machine == "tight" or verdict == "tight":
        figure = f"+{number}" if number is not None else UNKNOWN_MARK
        words = f"Tight, room for {number}" if number is not None else "Tight"
    else:
        figure = f"+{number}" if number is not None else "Yes"
        words = f"Room for {number} more" if number is not None else "Room for more"
    tone = CTL.sentence_tone(start) or ("good" if verdict == "yes" else "")
    sentence = " ".join(str(start.sentence or "").split()) or "Start another: not known"
    # The compact line: the verdict in a word or two and the first reason, short enough for one
    # line on every page; the model's whole sentence is its tooltip.
    head = {"No": "no", UNKNOWN_MARK: "not known"}.get(figure, words[:1].lower() + words[1:])
    line = "Start another: " + head + (f", {reasons[0]}" if reasons else "")
    return MacAnswer(figure, words, tuple(reasons[:2]), tone, line, sentence)


def mac_ends(room: Any) -> tuple[Any, ...]:
    """The sessions the widget offers to end: exactly the rows whose ``can_end`` holds."""
    return tuple(ln for ln in tuple(getattr(room, "sessions", ()) or ()) if bool(getattr(ln, "can_end", False)))


# ---------------------------------------------------------------------------
# What needs you, and the other tools in the room (SPEC-CAPACITY 17.1, 17.2, 17.4)
# ---------------------------------------------------------------------------
#
# The words are the model's: ``needs.build`` and ``vendors.build`` make every sentence, word and
# tip once, and a surface prints them as given. These readers only find them on a snapshot that
# may predate them (``getattr`` with a default), match an item to its row, and say what a missing
# or unreadable figure is: nothing drawn, never a zero that was not counted.

def mac_needs(snapshot: Any) -> Any | None:
    """The snapshot's needs-you answer (``UiSnapshot.needs``), or ``None`` when this build of the
    app publishes none yet."""
    return getattr(snapshot, "needs", None)


def needs_sentence(needs: Any) -> str:
    """The answer's own sentence, ``""`` when there is no answer or no item."""
    return " ".join(str(getattr(needs, "sentence", "") or "").split()) if needs is not None else ""


def needs_count(needs: Any) -> int:
    """How many items need the person now (``needs.count``: the blocked ones are not in it); 0
    when there is no answer or the count is not a whole number, so nothing is drawn for it."""
    raw = getattr(needs, "count", 0) if needs is not None else 0
    if isinstance(raw, bool) or not isinstance(raw, int):
        return 0
    return max(0, raw)


def need_items_by_row(needs: Any) -> dict[tuple[int, int], Any]:
    """Each item keyed by its session's ``(pid, start_us)``: a row matches only on both, so a
    reused pid never carries another session's words. An item whose pid or start was not read
    matches no row. When two items name one session the first (the model's order) is kept."""
    out: dict[tuple[int, int], Any] = {}
    for item in tuple(getattr(needs, "items", ()) or ()) if needs is not None else ():
        pid, start = getattr(item, "pid", None), getattr(item, "start_us", None)
        if isinstance(pid, bool) or isinstance(start, bool) or not isinstance(pid, int) or not isinstance(start, int):
            continue
        out.setdefault((pid, start), item)
    return out


def mac_vendors(snapshot: Any) -> tuple[Any, ...]:
    """The vendor lines (``UiSnapshot.vendors``) that have words to draw, in the model's order."""
    return tuple(v for v in tuple(getattr(snapshot, "vendors", ()) or ()) if str(getattr(v, "text", "") or "").strip())


# ---- Wave 7 on the Mac tab (SPEC-CAPACITY 19.7) ---------------------------------------------------
#
# Every object here comes from another module (``mcp``, ``tuning``, ``containers``,
# ``codex_sessions``) and is read with ``getattr`` and a default, so a build without it draws the
# page of wave 6. The words are the model's own, printed as given: these functions pick and clean
# whitespace, they never compose a sentence about a server, a habit or a session.


def _one_line(value: Any) -> str:
    return " ".join(str(value or "").split())


def _names_figure(item: Any) -> tuple[str, str] | None:
    """``(names, figure)`` of a row the engine split (SPEC-CAPACITY 19.1, 19.4 as joined): a too
    narrow submenu cuts the names and keeps the figure. An item with no split gives its whole
    ``text`` as names; ``None`` when it has no words at all."""
    names, figure = _one_line(getattr(item, "names", "")), _one_line(getattr(item, "figure", ""))
    if names:
        return names, figure
    text_s = _one_line(getattr(item, "text", ""))
    return (text_s, "") if text_s else None


def vendor_session_rows(vendor: Any) -> tuple[tuple[str, str, str], ...]:
    """A vendor line's proven sessions (``VendorLine.rows``, SPEC-CAPACITY 19.4) as ``(names,
    figure, tip)`` in the model's order, each with words; ``()`` for a line with none, which then
    draws exactly as it did before the field existed (no submenu, no chevron)."""
    out: list[tuple[str, str, str]] = []
    for row in tuple(getattr(vendor, "rows", ()) or ()):
        pair = _names_figure(row)
        if pair is not None:
            out.append((pair[0], pair[1], str(getattr(row, "tip", "") or "")))
    return tuple(out)


def mcp_line(snapshot: Any) -> tuple[str, tuple[tuple[str, str, str], ...]]:
    """The Memory page's MCP line (SPEC-CAPACITY 19.1): ``McpCost.sentence`` and each kind's
    ``(names, figure, tip)``. ``("", ())`` when there is no cost or its sentence is empty: no
    server runs, and a line saying so would be a figure nobody needs."""
    cost = getattr(snapshot, "mcp", None)
    sentence = _one_line(getattr(cost, "sentence", "")) if cost is not None else ""
    if not sentence:
        return "", ()
    kinds = []
    for kind in tuple(getattr(cost, "kinds", ()) or ()):
        pair = _names_figure(kind)
        if pair is not None:
            kinds.append((pair[0], pair[1], str(getattr(kind, "tip", "") or "")))
    return sentence, tuple(kinds)


def mcp_idle_words(snapshot: Any) -> str:
    """``7 of the 10 sessions that run them called none since yesterday.`` from
    ``McpCost.idle_sessions``, for the MCP line's tooltip; ``""`` when that count is unknown
    (``None``): an unknown count is never a "called none". The calls are today's and yesterday's
    (``AttributionStore.mcp_calls_recent``, Y8 of the wave 7 fix round), so the words say since
    yesterday: five minutes past midnight a session that worked all evening is not idle."""
    cost = getattr(snapshot, "mcp", None)
    idle = _read_count(getattr(cost, "idle_sessions", None)) if cost is not None else None
    sessions = _read_count(getattr(cost, "sessions", None)) if cost is not None else None
    if idle is None or not sessions or idle > sessions:
        return ""
    return f"{idle} of the {sessions} sessions that run them called none since yesterday."


def tuning_lines(snapshot: Any) -> tuple[tuple[str, str], ...]:
    """The tuning findings (``TuningReport.findings``, SPEC-CAPACITY 19.2) as ``(text, tip)``, in
    the report's order: a finding is ``(key, text, tip)``. A finding with no words, or not of
    that shape, is skipped rather than guessed at; ``()`` when the report has none."""
    report = getattr(snapshot, "tuning", None)
    out: list[tuple[str, str]] = []
    for finding in tuple(getattr(report, "findings", ()) or ()) if report is not None else ():
        try:
            _key, text_s, tip = finding
        except (TypeError, ValueError):
            continue
        text_s = _one_line(text_s)
        if text_s:
            out.append((text_s, str(tip or "")))
    return tuple(out)


CONTAINERS_UNREAD = "Containers not read yet"
CONTAINERS_FAILED = "Containers could not be listed"
CONTAINERS_NONE = "No container is running"
CONTAINERS_UNREAD_TIP = ("They are read when this page opens, at most once a minute, and never while memory is "
                         "critical. The list fills in here when the read ends.")


def _size_or_unknown(value: Any) -> str:
    from .. import capacity as C

    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return "unknown"
    return C.fmt_size(value)


def container_lines(read: Any) -> tuple[tuple[str, str, str], ...]:
    """The container row's submenu lines (SPEC-CAPACITY 19.3) as ``(left, right, tip)``: each
    container's own name with its memory and limit, then the read's advice as a line; when the
    read failed, one line that says the containers could not be listed, its note in the tip.
    A name is printed as the tool printed it (whitespace folded), never joined to anything; a
    size that was not read is ``unknown``, never zero. A read ends with ``read HH:MM`` from its
    own ``read_at``, so a list kept from an earlier opening never reads as now."""
    if read is None:
        return ((CONTAINERS_UNREAD, "", CONTAINERS_UNREAD_TIP),)
    stamp = _container_read_stamp(read)
    if not bool(getattr(read, "ok", False)):
        note = _one_line(getattr(read, "note", ""))
        return ((CONTAINERS_FAILED, "", note or CONTAINERS_FAILED),) + stamp
    out: list[tuple[str, str, str]] = []
    for row in tuple(getattr(read, "rows", ()) or ()):
        try:
            name, used, limit = row
        except (TypeError, ValueError):
            continue
        name_s = _one_line(name)
        if not name_s:
            continue
        used_s, limit_s = _size_or_unknown(used), _size_or_unknown(limit)
        out.append((name_s, f"{used_s} · limit {limit_s}", f"{name_s}: {used_s} in use, limit {limit_s}"))
    if not out:
        out.append((CONTAINERS_NONE, "", ""))
    advice = _one_line(getattr(read, "advice", ""))
    if advice:
        # A submenu title is cut at its width (about 60 characters, ``app.WORKTREE_ROW_TITLE_W``):
        # the sentence goes on as many lines as it needs, each with the whole sentence as its tip.
        import textwrap

        out += [(part, "", advice) for part in textwrap.wrap(advice, CONTAINER_ADVICE_CHARS)]
    return tuple(out) + stamp


def _container_read_stamp(read: Any) -> tuple[tuple[str, str, str], ...]:
    """``(("read 14:02", "", tip),)`` from the read's own ``read_at`` (:func:`wt_clock`), or ``()``
    when it carries no usable time: a time not read is not drawn."""
    import math

    at = getattr(read, "read_at", None)
    if isinstance(at, bool) or not isinstance(at, (int, float)) or not math.isfinite(at) or at <= 0:
        return ()
    clock = wt_clock(float(at))
    if clock == "unknown":
        return ()
    return ((f"read {clock}", "", f"The containers were read at {clock}. They are read again when this page "
                                  "opens, at most once a minute."),)


CONTAINER_ADVICE_CHARS = 56
"""The longest line of the advice in the container row's submenu: a 400 pt submenu title holds
about 61 characters of the 14 pt menu font (measured on 5 December 2026: 54 characters of the
advice were 347 pt), so a line of 56 is never cut."""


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


WORKTREE_GROUP_TIERS = ("safe", "yours", "local")
"""The tiers that move as a group, after one sheet (SPEC-CAPACITY 15.2). ``work`` is not one:
a folder that holds work goes one at a time, after a sheet about that folder."""

WORKTREE_LOCAL_NAMES_SHOWN = 3
"""A local folder's sheet names at most this many of its ignored files (SPEC-CAPACITY 15.2)."""


def _wt_sized(rows: Sequence[Any]) -> int | None:
    """The sum of the sizes that were read, or ``None`` when none was: a lower bound stays a
    lower bound when a part is missing, and an unread figure is never a zero."""
    known = [int(s) for s in (getattr(r, "size_min", None) for r in rows) if s is not None]
    return sum(known) if known else None


def _wt_clean_line(rows: Sequence[Any], *, caches: bool) -> str:
    """``They are clean and on a branch, so git keeps every commit. What goes is the folders: at
    least X, mostly caches and build output.`` (widget-words, the safe sheet). *caches* False
    for a local folder, whose ignored files are not all caches: there the words would be false."""
    from .. import capacity as C

    one = len(rows) == 1
    head = ("It is clean and on a branch, so git keeps every commit. What goes is the folder"
            if one else "They are clean and on a branch, so git keeps every commit. What goes is the folders")
    size = _wt_sized(rows)
    tail = ", mostly caches and build output" if caches else ""
    if size is None:
        return f"{head}{tail}; {'its' if one else 'their'} size is not read yet."
    return f"{head}: at least {C.fmt_size(size)}{tail}."


def _wt_checked_line(n: int) -> str:
    return ("The folder is checked again before it moves; if it changed, it is kept." if n == 1 else
            "Each folder is checked again before it moves; one that changed is kept.")


def _wt_local_line(n: int) -> str:
    return ("It holds ignored files that are not caches (for example .env or screenshots). Those files exist "
            "only in this folder and go to the Trash with it." if n == 1 else
            "Each holds ignored files that are not caches (for example .env or screenshots). Those files exist "
            "only in these folders and go to the Trash with them.")


def worktree_trash_tier_sheet(tier: str, rows: Sequence[Any]) -> tuple[str, str, str]:
    """The sheet in front of moving one tier's group (``safe``, ``yours`` or ``local``),
    word for word from the widget's words: how many, that they are clean and on a branch so git
    keeps every commit, what goes and its size (a lower bound), that each folder is checked
    again, and the two costs. ``yours`` first says who made them; ``local`` says their ignored
    files are not caches and go with them. Built from the rows alone (their count, sizes and,
    for one row, its repository's and folder's names): no path, no branch name, and no ignored
    file's name, which only a single folder's sheet may show. Raises ``ValueError`` for any
    other tier: ``work`` is never moved as a group."""
    if tier not in WORKTREE_GROUP_TIERS:
        raise ValueError(f"not a group tier: {tier!r}")
    rows = tuple(rows)
    n = len(rows)
    if not n:
        raise ValueError("no rows")
    paras: list[str] = []
    if tier == "yours":
        paras.append("This one was made by hand or by Codex, not by Claude Code." if n == 1 else
                     f"These {n} were made by hand or by Codex, not by Claude Code.")
    elif tier == "local":
        paras.append(_wt_local_line(n))
    paras += [_wt_clean_line(rows, caches=tier != "local"), _wt_checked_line(n), _wt_costs(n)]
    if n == 1:
        return f"Move {wt_name(rows[0])} to the Trash?", "\n\n".join(paras), "Move to Trash"
    return f"Move {n} worktrees to the Trash?", "\n\n".join(paras), f"Move {n} to Trash"


def _wt_holds_work(row: Any) -> str:
    """What only a ``work`` folder holds: ``It holds 3 uncommitted or untracked files.``, ``It
    holds 2 commits on no branch.`` or both. A count that was not read is not given."""
    parts: list[str] = []
    changes = getattr(row, "changes", None)
    if isinstance(changes, int) and not isinstance(changes, bool) and changes > 0:
        parts.append(f"It holds {changes} uncommitted or untracked {'file' if changes == 1 else 'files'}.")
    if getattr(row, "on_branch", None) is False:
        ahead = getattr(row, "ahead", None)
        if isinstance(ahead, int) and not isinstance(ahead, bool) and ahead > 0:
            parts.append(f"It holds {ahead} {'commit' if ahead == 1 else 'commits'} on no branch.")
        else:
            parts.append("It holds commits on no branch.")
    return " ".join(parts) or "It holds work that exists only in this folder."


def _wt_local_names(row: Any) -> str:
    """``.env, shots and 2 more``: at most three of a local folder's ignored files by their last
    path part (the engine gives no more), then how many others. ``""`` when none was given."""
    names: list[str] = []
    for raw in tuple(getattr(row, "local_names", ()) or ())[:WORKTREE_LOCAL_NAMES_SHOWN]:
        name = " ".join(str(raw).split())
        if name and "/" not in name and name not in names:
            names.append(name[:32])
    if not names:
        return ""
    count = getattr(row, "local_count", 0)
    more = max(0, int(count) - len(names)) if isinstance(count, int) and not isinstance(count, bool) else 0
    if more:
        return f"{', '.join(names)} and {more} more"
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def worktree_trash_one_sheet(row: Any) -> tuple[str, str, str]:
    """The sheet in front of moving one folder of any tier, from the row alone.

    ``work``: which folder, what only it holds (uncommitted or untracked files, commits on no
    branch), that those exist only there and go to the Trash with it, that whether its commits
    are on a branch could not be read when that is so, and the two costs.
    ``local``: names at most three of its ignored files that are not caches, then the group's
    sheet for one folder. ``safe`` and ``yours``: the group's sheet for one folder. Raises
    ``ValueError`` for a row that is in no tier (kept): nothing offers to move it."""
    tier = str(getattr(row, "tier", "") or "")
    title = f"Move {wt_name(row)} to the Trash?"
    if tier == "work":
        paras = [_wt_holds_work(row),
                 "They exist only in this folder and go to the Trash with it. Put back restores them until the "
                 "Trash is emptied."]
        if getattr(row, "on_branch", True) is None:
            # A dirty folder is ``work`` before this is read (SPEC 15.2 line c): not read is not "none".
            paras.append("Whether its commits are on a branch could not be read: it may also hold commits only "
                         "this folder keeps.")
        paras.append(_wt_costs(1))
        return title, "\n\n".join(paras), "Move to Trash"
    if tier == "local":
        names = _wt_local_names(row)
        first = (f"It holds ignored files that are not caches: {names}. Those files exist only in this folder "
                 "and go to the Trash with it." if names else _wt_local_line(1))
        paras = [first, _wt_clean_line((row,), caches=False), _wt_checked_line(1), _wt_costs(1)]
        return title, "\n\n".join(paras), "Move to Trash"
    if tier in WORKTREE_GROUP_TIERS:
        return worktree_trash_tier_sheet(tier, (row,))
    raise ValueError(f"not a movable tier: {tier!r}")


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
