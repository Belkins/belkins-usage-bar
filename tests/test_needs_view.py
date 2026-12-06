"""What needs you, the other tools in the room, and every row reachable, as the Belkins widget
draws them (SPEC-CAPACITY 17.4, wave 5).

What these tests hold, and why each matters:

* the Overview's needs line is the model's own sentence, warning while something needs the person
  now, quiet when only blocked sessions are left, and absent when the sentence is empty: a line
  that says something needs you when nothing does teaches the person to ignore it;
* the Mac tab carries the count of what needs the person now, and nothing at zero: a ``0`` badge
  is noise, and a count drawn from anything but the answer would disagree with the line;
* an item's words land on its own session's row only, matched on pid AND process start: a pid the
  system reused must never carry another session's ask;
* the words are never cut: a word cut to ``can g…`` says nothing; one that does not fit goes to the
  tooltip and the row keeps its own state cell;
* the vendor lines are printed as given, under the helpers line;
* every session is reachable at any fleet size: drawn, or in the ``+N more`` line's native submenu,
  never both and never neither; a folded row that can be ended runs the same End with exactly
  its own line; rows that wait for the person or can be ended fold only after every quiet,
  background and working row, so a mixed fleet folds exactly as before this wave;
* every page still fits 760 pt and keeps one filled button at most.

The answer lane builds ``needs.py`` and ``vendors.py`` in its own tree: the stand-ins here carry
exactly the fields of SPEC 17.1 and 17.2 and nothing else. Fixtures are invented names (orbit-7c,
wait-07, end-12). Nothing here signals, moves or reads the live Mac: End is a recording stand-in.

Run standalone:
    CC_USAGE_WIDGET_NO_REVEAL=1 ~/.local/share/uv/tools/claude-swap/bin/python tests/test_needs_view.py
"""

from __future__ import annotations

import os
import re
import sys
import traceback
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from cc_usage_widget import themes  # noqa: E402
from cc_usage_widget.themes import belkins as B  # noqa: E402

import test_capacity_ui as base  # noqa: E402
import test_control_tab as ctab  # noqa: E402
import test_mac_widget as tm  # noqa: E402

NOW = base.NOW
TAB_PT = 760.0 - 143.0
"""The menu's 760 pt less the 143 every tab shows."""


# ---------------------------------------------------------------------------
# stand-ins with exactly the fields of SPEC-CAPACITY 17.1 and 17.2
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class NeedItem:
    kind: str
    pid: int | None
    start_us: int | None
    name: str
    place: str
    account: str
    since: float | None
    until: str
    why: str
    words: str
    tip: str


@dataclass(frozen=True)
class NeedsYou:
    built_at: float
    items: tuple[NeedItem, ...]
    count: int
    blocked: int
    sentence: str
    schema: str = "bswap.needs/1"


@dataclass(frozen=True)
class VendorLine:
    key: str
    title: str
    count: int | None
    noun: str
    footprint: int | None
    usd: float | None
    usd_note: str
    text: str
    tip: str


_NOW_KINDS = ("asking", "waiting", "open", "credits")


def _item(line: Any, kind: str, words: str, tip: str = "", since: float | None = None, **over: Any) -> NeedItem:
    return NeedItem(kind=kind, pid=line.pid, start_us=line.start_us, name=line.name, place=line.place,
                    account=line.account, since=since if since is not None else line.state_since,
                    until="23:00" if kind == "blocked" else "", why="", words=words,
                    tip=tip or f"{line.name} {kind}.", **over)


def _needs(items: tuple[NeedItem, ...], sentence: str) -> NeedsYou:
    now = sum(1 for it in items if it.kind in _NOW_KINDS)
    return NeedsYou(built_at=NOW, items=items, count=now, blocked=len(items) - now, sentence=sentence)


CODEX = VendorLine("codex", "Codex", 4, "processes", 2_300_000_000, 3.10, "",
                   "ChatGPT / Codex · 4 processes · 2.3 GB · $3.10 today",
                   "Codex's processes in its Capacity group; not a count of its sessions.")
AGY = VendorLine("antigravity", "Antigravity", 2, "conversations", None, None, "",
                 "Antigravity · 2 conversations · -",
                 "Conversations Antigravity itself counts; its memory was not read.")

def _plus(snap: Any, needs: Any = None, vendors: tuple[Any, ...] = ()) -> Any:
    """*snap* (a UiSnapshot, which has both fields) carrying ``needs`` and ``vendors``."""
    return replace(snap, needs=needs, vendors=vendors)


# ---------------------------------------------------------------------------
# fleets
# ---------------------------------------------------------------------------

ASKS = ctab._line(301, "orbit-7c", "idle", mb=900, usd=2.0, since=NOW - 300)
WAITS = ctab._line(302, "docs-review", "waiting", mb=474, usd=4.2, since=NOW - 1000)
OPEN = ctab._line(303, "vega-ui", "limit", mb=610, usd=1.0, since=NOW - 4000, slot=3)
CREDITS = ctab._line(304, "kite-cli", "credits", mb=520, usd=0.4, since=NOW - 2000)
BLOCKED = ctab._line(305, "atlas-db", "limit", mb=300, usd=0.1, since=NOW - 9000)
BUSY = ctab._line(306, "nova-api", "working", mb=1200, usd=7.0)
FLEET = (ASKS, WAITS, OPEN, CREDITS, BLOCKED, BUSY)

EVERY_KIND = (_item(ASKS, "asking", "asks", "orbit-7c asks which account to use."),
              _item(WAITS, "waiting", "16m", "docs-review has waited 16 minutes for you."),
              _item(OPEN, "open", "can go on", "vega-ui stopped at a limit; its account has room again."),
              _item(CREDITS, "credits", "no credits", "kite-cli is out of credits."),
              _item(BLOCKED, "blocked", "till 23:00", "atlas-db waits for its account until 23:00."))
EVERY_SENTENCE = "4 need you: 1 asks for an account, 1 waiting, 1 can continue, 1 out of credits · 1 blocked until 23:00"
ONLY_BLOCKED_SENTENCE = "Nothing needs you now · 1 blocked until 23:00"


def _snap(sessions: tuple[Any, ...] = FLEET, needs: Any = None, vendors: tuple[Any, ...] = (), cap: Any = None,
          start: Any = ctab.YES) -> Any:
    cap = cap if cap is not None else ctab._calm(leftovers=(ctab.PROVEN,))
    return _plus(tm._ui(cap, ctab._room(sessions, start)), needs, vendors)


def _every() -> Any:
    return _snap(needs=_needs(EVERY_KIND, EVERY_SENTENCE), vendors=(CODEX, AGY))


def _only_blocked() -> Any:
    return _snap(needs=_needs((EVERY_KIND[-1],), ONLY_BLOCKED_SENTENCE))


def _none() -> Any:
    return _snap(needs=_needs((), ""))


def _ninety(extra: tuple[Any, ...] = ()) -> tuple[Any, NeedsYou]:
    """60 sessions waiting for the person (one each minute apart) and 30 that can be ended, plus
    *extra*; every waiting one has an item whose words are its wait."""
    waits = tuple(ctab._line(1000 + i, f"wait-{i:02d}", "waiting", mb=200 + i, usd=0.5, since=NOW - 60 * (i + 1))
                  for i in range(60))
    ends = tuple(ctab._line(1100 + i, f"end-{i:02d}", "idle", mb=300 + 5 * i, usd=0.2, since=NOW - 3 * 3600,
                            can_end=True) for i in range(30))
    needs = _needs(tuple(_item(ln, "waiting", f"{i + 1}m") for i, ln in enumerate(waits)),
                   "60 need you: 60 waiting")
    return waits + ends + extra, needs


class _Ends:
    def __init__(self) -> None:
        self.lines: list[Any] = []

    def actions(self) -> Any:
        return themes.ThemeActions(session_end=lambda line: self.lines.append(line))


def _session_index(block: Any) -> int | None:
    m = re.fullmatch(r"belkins-mac-session-(\d+)", block.key or "")
    return int(m.group(1)) if m else None


def _drawn_rows(mac: list[Any], room: Any) -> list[Any]:
    return [room.sessions[i] for i in (_session_index(b) for b in mac) if i is not None]


def _more(mac: list[Any]) -> Any | None:
    hits = [b for b in mac if b.key == "belkins-mac-sessions-more"]
    return hits[0] if hits else None


def _tab_bar(snap: Any) -> list[dict[str, Any]]:
    with base._belkins_sandbox():
        blocks = B.build(snap, NOW, themes.ThemeActions())
        bar = [b for b in blocks if b.key == "belkins-tab-bar"]
        assert len(bar) == 1
        return base._paint(bar)


# ---------------------------------------------------------------------------
# 1. the Overview's line and the tab's count
# ---------------------------------------------------------------------------


def test_the_needs_line_is_the_models_sentence_in_its_tone_and_opens_sessions() -> None:
    """While something needs the person now the line warns; with only blocked sessions it is
    quiet; it opens Sessions and keeps the menu open. Its words are the answer's, byte for byte."""
    overview = tm._page(_every(), "overview")
    line = tm._key(overview, "mac-needs")
    drawn = [d for d in tm._drawn([line]) if d["text"] != ""]
    assert [d["text"] for d in drawn] == [EVERY_SENTENCE] or " ".join(d["text"] for d in drawn) == EVERY_SENTENCE, drawn
    assert {d["role"] for d in drawn} == {"warn_text"}, drawn
    assert EVERY_SENTENCE in line.tooltip and line.keep_open is True
    try:
        line.action()
        assert B.get_mac_page() == "sessions"
    finally:
        B.set_mac_page("overview")
    quiet = tm._key(tm._page(_only_blocked(), "overview"), "mac-needs")
    assert {d["role"] for d in tm._drawn([quiet])} == {"belkins_cmm_sub"}, tm._drawn([quiet])
    assert " ".join(tm._texts([quiet])) == ONLY_BLOCKED_SENTENCE
    # Under the answer card: the line sits between it and Memory you can get back.
    keys = [b.key for b in overview]
    assert keys.index("mac-answer-foot") < keys.index("mac-needs") < keys.index("mac-gain-head"), keys


def test_no_line_when_the_sentence_is_empty_or_there_is_no_answer() -> None:
    """An empty sentence, a sentence of spaces, and a build with no answer at all draw nothing:
    no empty card, no ``0 need you``."""
    for snap in (_none(), _snap(needs=_needs((), "   ")), _snap(needs=None),
                 tm._ui(ctab._calm(leftovers=(ctab.PROVEN,)), ctab._room(FLEET))):
        keys = [b.key for b in tm._page(snap, "overview")]
        assert "mac-needs" not in keys and "mac-needs-foot" not in keys, keys


def test_the_mac_tab_carries_the_count_now_and_nothing_at_zero() -> None:
    """The count is ``needs.count`` (blocked ones are not in it), in the warning colour, after a
    whole ``Mac`` label and inside the Mac tab's span (214 to 276 pt); none at zero, none without
    an answer, ``99+`` past 99 rather than a cut number."""
    def counts(snap: Any) -> list[dict[str, Any]]:
        return [d for d in _tab_bar(snap) if d["role"] == "warn_text"]

    four = counts(_every())
    assert [d["text"] for d in four] == ["4"], four
    assert 214.0 < four[0]["x0"] and four[0]["x1"] <= 276.0 - 3.0, four
    assert "Mac" in [d["text"] for d in _tab_bar(_every())]
    assert counts(_only_blocked()) == [], counts(_only_blocked())
    assert counts(_none()) == [] and counts(_snap(needs=None)) == []
    many = counts(_snap(needs=replace(_needs(EVERY_KIND, EVERY_SENTENCE), count=120)))
    assert [d["text"] for d in many] == ["99+"] and many[0]["x1"] <= 276.0 - 3.0, many
    for bad in (-2, None, "3", True):
        assert counts(_snap(needs=replace(_needs(EVERY_KIND, EVERY_SENTENCE), count=bad))) == [], bad


# ---------------------------------------------------------------------------
# 2. the Sessions page: words on their own row, vendors under the helpers
# ---------------------------------------------------------------------------


def test_an_items_words_land_on_its_own_row_only() -> None:
    """Each row draws its own item's words in its right cell, in its kind's colour, and its tip
    leads the tooltip. A second item with the same pid but another process start (a reused pid)
    is drawn on no row."""
    reused = replace(_item(BUSY, "waiting", "9m", "zq-reused tip"), start_us=BUSY.start_us + 7)
    snap = _snap(needs=_needs(EVERY_KIND + (reused,), EVERY_SENTENCE))
    mac = tm._page(snap, "sessions")
    room = snap.control
    roles = {"asks": "warn_text", "16m": "warn_text", "can go on": "good_text", "no credits": "crit_text",
             "till 23:00": "crit_text"}
    for block in mac:
        i = _session_index(block)
        if i is None:
            continue
        line = room.sessions[i]
        drawn = tm._drawn([block])
        mine = [it for it in EVERY_KIND if it.pid == line.pid]
        if mine:
            right = [d for d in drawn if d["x1"] >= B.X1 - 0.5]
            assert [d["text"] for d in right] == [mine[0].words], (line.name, drawn)
            assert right[0]["role"] == roles[mine[0].words], right
            assert block.tooltip.startswith(mine[0].tip), block.tooltip
        else:
            assert not any(d["text"] in roles for d in drawn), (line.name, drawn)
        assert "zq-reused" not in block.tooltip and "9m" not in [d["text"] for d in drawn], line.name
    # An idle session that asks for an account is drawn among the ones waiting for the person.
    keys = [b.key for b in mac]
    asks_i = room.sessions.index(ASKS)
    assert keys.index("mac-ses-group-wait") < keys.index(f"belkins-mac-session-{asks_i}"), keys
    assert "mac-ses-group-quiet" not in keys, keys


def test_words_that_do_not_fit_54pt_are_never_cut() -> None:
    """The model makes the words to fit 54 pt at the caption size. Ones that do not are not cut:
    the row keeps its own state cell and the words lead its tooltip."""
    assert B._need_words_fit("no credits") and B._need_words_fit("asks") and B._need_words_fit("can go on")
    assert not B._need_words_fit("asks which account to use") and not B._need_words_fit("")
    long = _item(WAITS, "waiting", "waiting for you for a while")
    mac = tm._page(_snap(needs=_needs((long,), "1 need you: 1 waiting")), "sessions")
    row = next(b for b in mac if _session_index(b) == FLEET.index(WAITS))
    drawn = tm._drawn([row])
    assert not any("…" in d["text"] for d in drawn), drawn
    assert long.words not in [d["text"] for d in drawn] and "15m+" in [d["text"] for d in drawn], drawn
    assert row.tooltip.startswith(long.words), row.tooltip


def test_the_vendor_lines_are_drawn_under_the_helpers_line_as_given() -> None:
    mac = tm._page(_every(), "sessions")
    keys = [b.key for b in mac]
    v0, v1 = tm._key(mac, "belkins-mac-vendor-0"), tm._key(mac, "belkins-mac-vendor-1")
    assert keys.index("belkins-mac-helpers") < keys.index(v0.key) < keys.index(v1.key), keys
    assert " ".join(tm._texts([v0])) == CODEX.text and v0.tooltip == CODEX.tip
    assert " ".join(tm._texts([v1])) == AGY.text and v1.tooltip == AGY.tip
    assert not [k for k in (b.key or "" for b in tm._page(_none(), "sessions")) if k.startswith("belkins-mac-vendor")]
    blank = _snap(needs=None, vendors=(replace(CODEX, text="  "),))
    assert not [k for k in (b.key or "" for b in tm._page(blank, "sessions")) if k.startswith("belkins-mac-vendor")]


def test_the_real_models_answer_and_vendor_lines_are_drawn_as_they_were_made() -> None:
    """The stand-ins above carry the fields SPEC 17.1 and 17.2 name; the widget reads the real
    classes by those names, with a quiet default for a missing one. So a field renamed in
    :class:`needs.NeedsYou`, :class:`needs.NeedItem` or :class:`vendors.VendorLine` would leave
    every stand-in test green and draw nothing. Here the answer is :func:`needs.build`'s over a
    real room (the fixtures of ``test_needs``) and the lines are :func:`vendors.build`'s (those of
    ``test_vendors``): the Overview draws the sentence, each item's words sit on its own session's
    row with its tip leading the tooltip, and each vendor line is drawn word for word."""
    import test_needs as tn
    import test_vendors as tv
    from cc_usage_widget import control as control_mod, needs, vendors

    rows = (
        tn._row(140, status="waiting", since=tn.NOW - 1000, name="orbit-7c"),
        tn._row(141, status="waiting", awaiting_account_choice=True, name="docs-review"),
        tn._row(142, hit_rate_limit=True, slot=1, limit_since=tn.NOW - 200, name="vega-ui"),
        tn._row(143, latched_credits=True, limit_since=tn.NOW - 300, name="kite-cli"),
        tn._row(144, hit_rate_limit=True, slot=2, limit_since=tn.NOW - 100, name="atlas-db"),
        tn._row(145, status="busy", name="nova-api"),
    )
    room = tn._room(rows)
    answer = needs.build(room, rows, tn.ACCOUNTS, now=tn.NOW)
    assert type(answer) is needs.NeedsYou and all(type(it) is needs.NeedItem for it in answer.items)
    assert [it.kind for it in answer.items] == ["asking", "waiting", "open", "credits", "blocked"], answer.items
    lines = vendors.build(tv._cap(tv.CODEX, tv.AGY), tv._snap(cost=tv._cost(3.10), antigravity=tv._agy(2)), now=tn.NOW)
    assert [type(v) for v in lines] == [vendors.VendorLine] * 2, lines
    assert isinstance(room, control_mod.ControlRoom) and len(room.sessions) == len(rows), room.sessions
    snap = _plus(tm._ui(ctab._calm(leftovers=(ctab.PROVEN,)), room), answer, lines)

    def page(name: str) -> list[Any]:
        with base._belkins_sandbox():
            return ctab._mac(B.build(snap, tn.NOW, themes.ThemeActions()), name)

    line = tm._key(page("overview"), "mac-needs")
    assert " ".join(tm._texts([line])) == answer.sentence and answer.sentence in line.tooltip, tm._texts([line])
    mac = page("sessions")
    by_pid = {it.pid: it for it in answer.items}
    placed = set()
    for block in mac:
        i = _session_index(block)
        if i is None:
            continue
        ln = room.sessions[i]
        item = by_pid.get(ln.pid)
        right = [d["text"] for d in tm._drawn([block]) if d["x1"] >= B.X1 - 0.5]
        if item is None:
            assert not any(it.words in right for it in answer.items), (ln.name, right)
            continue
        assert right == [item.words], (ln.name, item.words, right)
        assert block.tooltip.startswith(item.tip), (block.tooltip, item.tip)
        placed.add(ln.pid)
    assert placed == set(by_pid), (sorted(placed), sorted(by_pid))
    for n, made in enumerate(lines):
        drawn = tm._key(mac, f"belkins-mac-vendor-{n}")
        assert " ".join(tm._texts([drawn])) == made.text and drawn.tooltip == made.tip, (tm._texts([drawn]), made)


def test_a_session_that_asks_for_an_account_draws_its_words_and_no_end_button() -> None:
    """A session asking which account to use waits for the person, even when its status word
    is ``idle`` with a stamp over 900 s old. The real room does not offer it End, so its row
    draws the answer's ``account?`` and no End pill, and clicking the row ends nothing. The
    same idle row without the question (the control) carries the End pill."""
    import test_needs as tn
    from types import SimpleNamespace

    from cc_usage_widget import control as control_mod, needs
    from cc_usage_widget.capacity import SessionLoad

    rows = (tn._row(146, status="idle", since=tn.NOW - 1200, awaiting_account_choice=True, name="orbit-7c"),
            tn._row(147, status="idle", since=tn.NOW - 1200, name="lumen"))
    loads = tuple(SessionLoad(pid=r.pid, start_us=int(r.proc_start * 1_000_000), name=r.name, footprint=600 * 1024**2)
                  for r in rows)
    reading = SimpleNamespace(ok=True, stale=False, sampled_at=tn.NOW, sessions=loads)
    room = control_mod.ControlRoom(built_at=tn.NOW, sessions=control_mod.join_sessions(
        rows, reading, None, account_of=lambda _s: "", now=tn.NOW))
    assert [(ln.can_end, ln.end_note) for ln in room.sessions] == [(False, "asks for an account"), (True, "")]
    answer = needs.build(room, rows, tn.ACCOUNTS, now=tn.NOW)
    assert [(it.kind, it.words) for it in answer.items] == [("asking", "account?")], answer.items
    ends = _Ends()
    snap = _plus(tm._ui(ctab._calm(leftovers=(ctab.PROVEN,)), room), answer, ())
    with base._belkins_sandbox():
        mac = ctab._mac(B.build(snap, tn.NOW, ends.actions()), "sessions")
    drawn = {room.sessions[i].pid: block for block in mac if (i := _session_index(block)) is not None}
    asking, idle = drawn[146], drawn[147]
    asking_texts = [d["text"] for d in tm._drawn([asking])]
    assert "account?" in asking_texts and not any("End" in t for t in asking_texts), asking_texts
    assert "End button" not in (asking.ax or "") and "Not offered to end: asks for an account" in asking.tooltip
    if asking.action is not None:
        asking.action()
    assert ends.lines == [], "a click on the asking row ends nothing"
    assert any("End" in d["text"] for d in tm._drawn([idle])), "control: the idle row without the question is offered"


# ---------------------------------------------------------------------------
# 3. every row reachable
# ---------------------------------------------------------------------------


def test_ninety_sessions_fit_and_each_is_drawn_or_in_the_submenu_exactly_once() -> None:
    """60 waiting and 30 that can be ended: the page fits 760 pt with every row 24 pt; every
    session is drawn or listed in the ``+N more`` submenu, none in both, none in neither; the
    submenu lists each with its name and its words."""
    sessions, needs = _ninety()
    snap = _snap(sessions, needs=needs)
    mac = tm._page(snap, "sessions")
    assert sum(b.height for b in mac) <= TAB_PT, sum(b.height for b in mac)
    assert all(b.height == 24.0 for b in mac if _session_index(b) is not None)
    drawn = {ln.name for ln in _drawn_rows(mac, snap.control)}
    # End rows fold before waiting ones: on a fleet this big every row still drawn waits for the
    # person, and all 30 End rows are in the submenu with their End.
    assert drawn and all(ln.state == "waiting" for ln in _drawn_rows(mac, snap.control)), sorted(drawn)[:5]
    more = _more(mac)
    assert more is not None and more.keep_open is True
    assert sum(1 for row in more.submenu_rows if str(row[1]).endswith("End…")) == 30, len(more.submenu_rows)
    listed = [row[0] for row in more.submenu_rows]
    assert len(listed) == len(set(listed)), "a session listed twice"
    assert not drawn & set(listed), sorted(drawn & set(listed))[:5]
    assert drawn | set(listed) == {ln.name for ln in sessions}
    assert tm._texts([more])[0].startswith(f"+{len(listed)} more"), tm._texts([more])
    words = {it.name: it.words for it in needs.items}
    for name, right, _tip, _act in more.submenu_rows:
        if name in words:
            assert right == words[name], (name, right)


def test_a_folded_rows_end_sends_exactly_that_rows_line() -> None:
    """Each folded row that can be ended runs End with its own line (the app asks first); a row
    that cannot be ended has no action in the submenu."""
    sessions, needs = _ninety()
    rec = _Ends()
    snap = _snap(sessions, needs=needs)
    more = _more(tm._page(snap, "sessions", rec.actions()))
    by_name = {ln.name: ln for ln in sessions}
    ended = 0
    for name, right, tip, act in more.submenu_rows:
        line = by_name[name]
        if line.can_end:
            assert callable(act) and right.endswith("End…") and "you are asked first" in tip, (name, right)
            act()
            assert rec.lines[-1] is line, (name, rec.lines[-1].name)
            ended += 1
        else:
            assert act is None, name
    assert ended == sum(1 for row in more.submenu_rows if by_name[row[0]].can_end) and ended > 0


def test_no_session_id_or_canary_reaches_a_submenu_entry() -> None:
    """The submenu carries a row's name as drawn, its words and its tooltip: a session id planted
    in every folded row reaches none of the three, nor the more line's own tooltip."""
    sessions, needs = _ninety()
    sessions = tuple(replace(ln, session_id=f"zq-sessionid-{i}") for i, ln in enumerate(sessions))
    mac = tm._page(_snap(sessions, needs=needs), "sessions")
    more = _more(mac)
    seen = [more.tooltip or "", more.ax or ""] + [str(x) for row in more.submenu_rows for x in row[:3]]
    seen += [b.tooltip or "" for b in mac] + [b.ax or "" for b in mac]
    assert more.submenu_rows and not [s for s in seen if "zq-sessionid" in s or "/work/" in s]


def test_waiting_and_end_rows_fold_only_after_every_other_row() -> None:
    """With quiet, background and working rows in the fleet as well, none of those is still drawn
    while a row that waits for the person or can be ended is folded; and a mixed fleet that fits
    by folding those alone draws every waiting and End row, as before this wave."""
    extra = tuple(ctab._line(1200 + i, f"busy-{i}", ("working", "background", "idle", "shell")[i % 4], mb=100 + i,
                             usd=0.1, since=NOW - 400) for i in range(8))
    sessions, needs = _ninety(extra)
    snap = _snap(sessions, needs=needs)
    mac = tm._page(snap, "sessions")
    drawn = {id(ln) for ln in _drawn_rows(mac, snap.control)}
    room = snap.control
    heavy_folded = [ln for ln in room.sessions if id(ln) not in drawn and (ln.can_end or ln.state == "waiting")]
    light_drawn = [ln.name for ln in room.sessions if id(ln) in drawn and not (ln.can_end or ln.state == "waiting")]
    assert heavy_folded and not light_drawn, light_drawn
    # A mixed fleet that fits by folding the quiet rows: every waiting and End row stays drawn.
    mixed = tm._ends(3) + (WAITS, CREDITS) + tuple(
        ctab._line(1300 + i, f"calm-{i:02d}", ("idle", "shell", "background", "working")[i % 4], mb=150 + i, usd=0.1,
                   since=NOW - 400) for i in range(20))
    snap2 = _snap(mixed, needs=_needs((_item(WAITS, "waiting", "16m"),), "1 need you: 1 waiting"))
    mac2 = tm._page(snap2, "sessions")
    drawn2 = {ln.name for ln in _drawn_rows(mac2, snap2.control)}
    assert _more(mac2) is not None, "the fixture should need a fold"
    for ln in mixed:
        if ln.can_end or ln in (WAITS, CREDITS):
            assert ln.name in drawn2, (ln.name, sorted(drawn2))


def test_waiting_rows_fold_blocked_first_then_the_shortest_wait() -> None:
    """Past the quiet rows, the rows that can be ended fold first, the smallest first (each keeps
    its End in the submenu); then the waiting ones: blocked first (nothing can be done for them
    yet), an ask last, within a kind the shortest wait first. The longest waits stay drawn."""
    w_old = ctab._line(1, "w-old", "waiting", mb=10, since=NOW - 900)
    w_new = ctab._line(2, "w-new", "waiting", mb=10, since=NOW - 60)
    blk = ctab._line(3, "blk", "limit", mb=10, since=NOW - 50)
    ask = ctab._line(4, "ask", "idle", mb=10, since=NOW - 30)
    e_big = ctab._line(5, "e-big", "idle", mb=900, since=NOW - 9000, can_end=True)
    e_small = ctab._line(6, "e-small", "idle", mb=100, since=NOW - 9000, can_end=True)
    lines = (w_old, w_new, blk, ask, e_big, e_small)
    items = {id(w_old): _item(w_old, "waiting", "15m"), id(w_new): _item(w_new, "waiting", "1m"),
             id(blk): _item(blk, "blocked", "till 23:00"), id(ask): _item(ask, "asking", "asks")}
    steps = list(B._ses_folds_more(lines, frozenset(), items))
    order = [next(ln.name for ln in lines if id(ln) in (b - a)) for a, b in zip([frozenset()] + steps, steps)]
    assert order == ["e-small", "e-big", "blk", "w-new", "w-old", "ask"], order


# ---------------------------------------------------------------------------
# 4. the budget and the one filled button
# ---------------------------------------------------------------------------


def _states() -> dict[str, Any]:
    out = {f"{k}+every": _plus(v, _needs(EVERY_KIND, EVERY_SENTENCE), (CODEX, AGY)) for k, v in tm._states().items()}
    sessions, needs = _ninety()
    out["ninety"] = _snap(sessions, needs=needs, vendors=(CODEX, AGY))
    out["ninety-pressure"] = _snap(sessions, needs=needs, vendors=(CODEX, AGY),
                                   cap=replace(base._critical(), leftovers=ctab.SIX_PROVEN + ctab.THREE_LISTED),
                                   start=replace(ctab.NO_CRIT, machine="no", quota="yes"))
    out["only-blocked"] = _only_blocked()
    return out


def test_every_page_fits_760pt_with_the_needs_line_and_one_filled_button_at_most() -> None:
    """Every state of the wave-3 tests with a needs answer of every kind and both vendor lines,
    and the 90-row fleet calm and under pressure: every page sums to at most 617 pt, no key twice,
    at most one filled button, and the needs line is never what folds."""
    for name, snap in _states().items():
        for page in B.MAC_PAGES:
            mac = tm._page(snap, page)
            height = sum(b.height for b in mac)
            assert mac and height <= TAB_PT, (name, page, height)
            keys = [b.key for b in mac]
            assert len(keys) == len(set(keys)), (name, page)
            filled = [d["text"] for d in tm._drawn(mac) if d["role"] == "mac_on_aqua"]
            assert len(filled) <= 1, (name, page, filled)
            # The one filled button is the safe group's move, never a needs or a sessions line.
            assert all(re.fullmatch(r"Move \d+ to the Trash…", t) for t in filled), (name, page, filled)
            assert not filled or page in ("overview", "worktrees", "wt:safe"), (name, page, filled)
            if page == "overview" and snap.needs is not None and snap.needs.sentence:
                assert "mac-needs" in keys, (name, keys)


def test_the_overview_still_folds_in_the_decisions_order_with_the_line() -> None:
    """With the needs line drawn the overview folds as before: the key's second column first,
    then the second idle row, then the disk card; the line itself stays in every fold."""
    snap = _plus(tm._ui(ctab._calm(leftovers=(ctab.PROVEN,)), ctab._room((tm.WAITS,) + tm._ends(2))),
                 _needs((_item(tm.WAITS, "waiting", "16m"),), "1 need you: 1 waiting"))
    full = sum(b.height for b in tm._page(snap, "overview"))
    saved = B.MAC_TAB_PT
    try:
        seen = []
        # Measured: the key's fold gives 20 pt, the idle row's 8; then one point less than the
        # page with the disk card folded leaves only the holder line to fold.
        for budget in (full, full - 1.0, full - 21.0, full - 29.0, None, 0.0):
            B.MAC_TAB_PT = (sum(b.height for b in mac) - 1.0) if budget is None else budget
            mac = tm._page(snap, "overview")
            keys = [b.key for b in mac]
            seen.append((len(tm._texts([tm._key(mac, "mac-key")])), "mac-gain-idle-1" in keys, "mac-disk-move" in keys,
                         "mac-gain-holder" in keys, "mac-needs" in keys))
        # The holder's words are not lost when its line folds: they move into the gain's tooltip.
        assert "Holding most: " in tm._key(mac, "mac-gain").tooltip, tm._key(mac, "mac-gain").tooltip
    finally:
        B.MAC_TAB_PT = saved
    assert seen == [(8, True, True, True, True), (4, True, True, True, True), (4, False, True, True, True),
                    (4, False, False, True, True), (4, False, False, False, True), (4, False, False, False, True)], seen


def _tests() -> list[tuple[str, Any]]:
    items = [(name, obj) for name, obj in globals().items() if name.startswith("test_") and callable(obj)]
    return sorted(items, key=lambda pair: pair[1].__code__.co_firstlineno)


def test_every_word_the_model_can_make_fits_the_cell() -> None:
    """The model makes an item's words to fit the 54 pt cell, and a word that does not fit is
    not drawn there at all (it moves to the tooltip): so a word the model makes too wide would
    silently lose its row's signal. 'can resume' measured 58.3 pt at the join and did exactly
    that. Every plain word, every duration step and a clock at its widest are measured here."""
    from cc_usage_widget import control, needs

    made = set(needs.WORDS.values())
    made |= {control.duration_bucket(s) for s in (10, 400, 1000, 2000, 3 * 3600, 47 * 3600, 9 * 86400)}
    made |= {needs._words("blocked", None, clock, at=0.0) for clock in ("23:00", "00:00", "9:05")}
    made |= {needs._words("waiting", 0.0, "", at=float(s)) for s in (10, 400, 1000, 2000, 86400)}
    assert "till 23:00" in made and "15m+" in made and "can go on" in made, sorted(made)
    wide = sorted(w for w in made if not B._need_words_fit(w))
    assert not wide, wide


def _uncollected_tests(collected: list[tuple[str, Any]]) -> list[str]:
    source = Path(__file__).read_text(encoding="utf-8")
    declared = re.findall(r"^def (test_\w+)\(", source, flags=re.M)
    found = {name for name, _ in collected}
    return [name for name in declared if name not in found]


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
        B.set_mac_page("overview")
    total = len(tests)
    print(f"\n{total - len(failures)} passed, {len(failures)} failed, out of {total}")
    if failures:
        print("failed: " + ", ".join(failures))
    orphans = _uncollected_tests(tests)
    if orphans:
        print(f"ERROR: {len(orphans)} test(s) are defined in this file but were never collected: "
              + ", ".join(orphans))
    return 1 if (failures or orphans) else 0


if __name__ == "__main__":
    raise SystemExit(main())
