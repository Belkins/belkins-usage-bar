"""The Mac tab as a widget (SPEC-CAPACITY 15.8, wave 3).

What these tests hold, and why each matters:

* exactly one filled accent button on a screen, and only for the safe group: two loud buttons
  make the risky one look as safe as the other;
* the moves of ``Made by you or Codex`` and ``Hold local files`` live only inside their own
  page, quiet, with the effect in the label; ``Hold work`` moves one folder at a time: a person
  must look at what goes before a group that can hold their files is offered;
* a count on the overview equals the page it opens: a "3 can go" that a page calls 4 makes
  every figure on the panel doubtful;
* End only where ``can_end`` holds, each End asking first with exactly that line;
* a system process carries no action anywhere: the panel cannot end it and must not look as if;
* no path, branch name, command line or queue message reaches a drawn string, a tooltip or a
  submenu row (canaries planted in every field that could carry one);
* a figure that was not read is drawn as a dash or "unknown", never as zero;
* every page fits the 760 pt menu in every state, by folding in the decision's order and never
  by shrinking a row; a page click keeps the menu open and lands on its page.

Fixtures are literals with invented names (orbit-7c, pat-notes). Nothing here signals, moves or
reads the live Mac: every action is a recording stand-in.

Run standalone:
    CC_USAGE_WIDGET_NO_REVEAL=1 ~/.local/share/uv/tools/claude-swap/bin/python tests/test_mac_widget.py
"""

from __future__ import annotations

import os
import re
import sys
import traceback
from dataclasses import fields, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from cc_usage_widget import capacity  # noqa: E402
from cc_usage_widget import themes  # noqa: E402
from cc_usage_widget.capacity import SystemProc  # noqa: E402
from cc_usage_widget.control import StartAnother  # noqa: E402
from cc_usage_widget.heavy_queue import QueueLane, QueueState  # noqa: E402
from cc_usage_widget.themes import belkins as B  # noqa: E402
from cc_usage_widget.worktrees import TrashedWorktree  # noqa: E402

import test_capacity_ui as base  # noqa: E402
import test_control_tab as ctab  # noqa: E402
import test_worktrees_tab as wtab  # noqa: E402

MIB = 1024**2
GIB = 1024**3
NOW = base.NOW
TAB_PT = 760.0 - 143.0
"""The menu's 760 pt less what every tab shows (the full hero 68, the tab bar 35, the dock 40)."""

# ---------------------------------------------------------------------------
# fixtures
# ---------------------------------------------------------------------------

SAFE = tuple(wtab._wt(10 + i, "merged", wtab.MERGED, tier="safe", repo="orbit-7c", name=f"agent-s{i}",
                      size_min=(300 - 100 * i) * MIB) for i in range(3))
YOURS = tuple(wtab._wt(20 + i, "merged", wtab.MERGED, tier="yours", maker="codex", repo="vega-ui",
                       name=f"codex-y{i}", size_min=(70 - 10 * i) * MIB) for i in range(2))
LOCAL = (
    wtab._wt(30, "merged", wtab.MERGED, tier="local", repo="pat-notes", name="keep-a", size_min=50 * MIB,
             local_names=(".env", "media", "shots"), local_count=5),
    wtab._wt(31, "merged", wtab.MERGED, tier="local", repo="pat-notes", name="keep-b", local_names=(".env",),
             local_count=1),
)
WORK = tuple(wtab._wt(40 + i, "changes", "3 uncommitted or untracked files: notes", tier="work", repo="atlas-db",
                      name=f"work-{i}", size_min=(20 + i) * MIB) for i in range(2))
STAY = (wtab._wt(50, "gone", "git still lists it; the folder is gone"),
        wtab._wt(51, "in_use", "a session works here", size_min=5 * MIB))
ALL = SAFE + YOURS + LOCAL + WORK + STAY
W11 = wtab._snap_wt(*ALL)

_IDLE_SINCE = NOW - 3 * 3600


def _ends(n: int, start: int = 800) -> tuple[Any, ...]:
    return tuple(ctab._line(start + i, f"idle-end-{i}", "idle", mb=400 - 10 * i, usd=1.0, since=_IDLE_SINCE,
                            can_end=True) for i in range(n))


BUSY = ctab._line(830, "orbit-7c", "working", mb=1430, usd=11.8, end_note="working")
WAITS = ctab._line(831, "docs-review", "waiting", mb=474, usd=4.2, since=NOW - 1000, end_note="waiting for you")
QUIET_SESSIONS = (WAITS, BUSY) + _ends(2)


def _ui(cap: Any, room: Any, wt: Any = W11, **settings: Any) -> Any:
    return wtab._with(ctab._snap(cap, room, **settings), wt)


def _quiet() -> Any:
    return _ui(ctab._calm(leftovers=(ctab.PROVEN,)), ctab._room(QUIET_SESSIONS))


def _pressure() -> Any:
    crit = replace(base._critical(), leftovers=(ctab.PROVEN,),
                   system_big=(SystemProc("fseventsd", 23 * GIB, 0),))
    return _ui(crit, ctab._room(QUIET_SESSIONS, replace(ctab.NO_CRIT, machine="no", quota="yes")))


def _sixteen() -> Any:
    lines = _ends(3) + tuple(ctab._line(900 + i, f"busy-{i:02d}", ("working", "background", "shell", "idle")[i % 4],
                                        mb=600 - 20 * i, usd=2.0, since=NOW - 400) for i in range(13))
    return _ui(ctab._calm(leftovers=(ctab.PROVEN,)), ctab._room(lines))


def _nine() -> Any:
    return _ui(ctab._calm(leftovers=ctab.SIX_PROVEN + ctab.THREE_LISTED), ctab._room(QUIET_SESSIONS))


def _wt_plus(wt: Any, **extra: Any) -> Any:
    """*wt* with the batch fields the worker publishes (``moving_tier``, ``last_batch``,
    ``last_batch_tier``, SPEC 15.4); a field the dataclass lacks goes on a namespace."""
    have = {f.name for f in fields(wt)}
    if set(extra) <= have:
        return replace(wt, **extra)
    return SimpleNamespace(**{f.name: getattr(wt, f.name) for f in fields(wt)}, **extra)


def _moving(tier: str | None = None) -> Any:
    wt = replace(W11, moving=(1, 3))
    return _ui(ctab._calm(), ctab._room(QUIET_SESSIONS), wt if tier is None else _wt_plus(wt, moving_tier=tier))


def _nothing() -> Any:
    return _ui(None, None, wtab._snap_wt(ok=False, notes=("not searched yet",)))


def _states() -> dict[str, Any]:
    return {"quiet": _quiet(), "pressure": _pressure(), "sixteen": _sixteen(), "nine": _nine(),
            "moving": _moving(), "moving-local": _moving("local"), "moving-work": _moving("work"),
            "nothing": _nothing()}


class _Rec:
    def __init__(self) -> None:
        self.ends: list[int] = []
        self.stops: list[tuple[Any, ...]] = []
        self.tiers: list[tuple[str, tuple[str, ...]]] = []
        self.ones: list[str] = []
        self.halts = 0
        self.reveals: list[str] = []
        self.settings: list[tuple[str, Any]] = []
        self.opened = 0

    def actions(self) -> Any:
        base_acts = themes.ThemeActions(
            session_end=lambda line: self.ends.append(line.pid),
            capacity_stop=lambda lefts: self.stops.append(tuple(lefts)),
            worktree_reveal=lambda row: self.reveals.append(row.token),
            set_setting=lambda k, v: self.settings.append((k, v)),
            open_activity_monitor=self._open,
        )
        return wtab._plus(
            base_acts,
            worktree_trash_tier=lambda tier, rows: self.tiers.append((tier, tuple(r.token for r in rows))),
            worktree_trash_one=lambda row: self.ones.append(row.token),
            worktree_trash_stop=self._halt,
        )

    def _open(self) -> None:
        self.opened += 1

    def _halt(self) -> None:
        self.halts += 1


def _page(snap: Any, page: str, actions: Any = None) -> list[Any]:
    with base._belkins_sandbox():
        blocks = B.build(snap, NOW, actions or themes.ThemeActions())
        return ctab._mac(blocks, page)


def _key(blocks: list[Any], key: str) -> Any:
    hits = [b for b in blocks if b.key == key or b.key.split("@")[0] == key]  # page heads: mac-back@<page>
    assert len(hits) == 1, (key, [b.key for b in blocks])
    return hits[0]


def _texts(blocks: list[Any]) -> list[str]:
    return [d["text"] for d in base._paint(blocks)]


def _drawn(blocks: list[Any]) -> list[dict[str, Any]]:
    return base._paint(blocks)


# ---------------------------------------------------------------------------
# 1. buttons: one filled, risky moves quiet and in their own page
# ---------------------------------------------------------------------------


def test_one_filled_button_per_screen_and_only_for_the_safe_group() -> None:
    """Every page of every state: at most one text drawn on the accent fill, and that one is the
    safe group's move. The calm overview, the Worktrees page and Can go each carry it; the pages
    of the other groups never do."""
    for name, snap in _states().items():
        for page in B.MAC_PAGES:
            filled = [d["text"] for d in _drawn(_page(snap, page)) if d["role"] == "mac_on_aqua"]
            assert len(filled) <= 1, (name, page, filled)
            if filled:
                assert filled == ["Move 3 to the Trash…"] and page in ("overview", "worktrees", "wt:safe"), \
                    (name, page, filled)
    quiet = _quiet()
    for page in ("overview", "worktrees", "wt:safe"):
        assert [d["text"] for d in _drawn(_page(quiet, page)) if d["role"] == "mac_on_aqua"] == \
            ["Move 3 to the Trash…"], page
    # While memory is the problem the disk card folds to one line: no loud disk button.
    assert not [d for d in _drawn(_page(_pressure(), "overview")) if d["role"] == "mac_on_aqua"]


def test_risky_moves_live_only_inside_their_own_page_and_are_quiet() -> None:
    """``Move 2 made by you or Codex…`` and ``Move 2 with their local files…`` appear only on
    their own page, outlined (accent text, no fill), and hand the action exactly that group's
    rows; Hold work has no group button, only a ``Move…`` per row for one folder."""
    risky = re.compile(r"made by you or Codex…|with their local files…|^Move…$")
    snap = _quiet()
    for page in ("overview", "worktrees", "sessions", "memory", "wt:safe", "wt:stay"):
        hits = [t for t in _texts(_page(snap, page)) if risky.search(t)]
        assert not hits, (page, hits)
    rec = _Rec()
    for page, tier, label, rows in (("wt:yours", "yours", "Move 2 made by you or Codex…", YOURS),
                                    ("wt:local", "local", "Move 2 with their local files…", LOCAL)):
        mac = _page(snap, page, rec.actions())
        button = _key(mac, f"mac-group-move-{tier}")
        roles = {d["role"] for d in _drawn([button]) if d["text"] == label}
        assert roles == {"belkins_cmm_aqua"}, (page, roles)
        acting = [b for b in mac if b.action is not None]
        assert acting[-1] is button, (page, [b.key for b in acting])
        button.action()
        assert rec.tiers[-1] == (tier, tuple(r.token for r in rows)), rec.tiers
    work = _page(snap, "wt:work", rec.actions())
    assert not any((b.key or "").startswith("mac-group-move") for b in work)
    rows = [b for b in work if re.fullmatch(r"mac-group-row-\d+", b.key or "")]
    assert len(rows) == 2 and all("Move…" in _texts([b]) for b in rows)
    rows[0].on_click_x(B.X1 - 8.0)
    assert rec.ones == [WORK[1].token] and len(rec.tiers) == 2, (rec.ones, rec.tiers)


def test_the_safe_button_sends_exactly_the_rows_of_the_snapshot_that_drew_it() -> None:
    rec = _Rec()
    _key(_page(_quiet(), "overview", rec.actions()), "mac-disk-move").action()
    _key(_page(_quiet(), "worktrees", rec.actions()), "mac-wt-move-safe").action()
    want = ("safe", tuple(r.token for r in SAFE))
    assert rec.tiers == [want, want], rec.tiers


# ---------------------------------------------------------------------------
# 2. counts that agree
# ---------------------------------------------------------------------------


def test_counts_on_the_overview_equal_the_pages() -> None:
    """The overview's 3 can go, 4 more after a look, 11 worktrees, 4 sessions and 2 idle
    sessions are what the pages it opens list."""
    snap = _quiet()
    overview = _page(snap, "overview")
    assert "in 3 worktrees" in _texts([_key(overview, "mac-disk-figure")])
    assert "Move 3 to the Trash…" in _texts([_key(overview, "mac-disk-move")])
    more = _texts([_key(overview, "mac-disk-more")])[0]
    assert more.startswith("4 more after a look"), more
    assert _texts([_key(overview, "mac-pages")]) == ["Sessions 4", "Worktrees 11", "Memory"]
    gain = " ".join(_texts([_key(overview, "mac-gain")]))
    assert "from 2 idle sessions and 1 left behind" in gain, gain
    groups = _page(snap, "worktrees")
    counts = {k: _texts([_key(groups, f"mac-wt-group-wt:{k}")])[1] for k in ("safe", "yours", "local", "work", "stay")}
    assert counts == {"safe": "3", "yours": "2", "local": "2", "work": "2", "stay": "2"}, counts
    assert int(counts["yours"]) + int(counts["local"]) == 4
    assert _texts([_key(_page(snap, "wt:safe"), "mac-group-sum")])[0] == "3"
    sessions = _texts(_page(snap, "sessions"))
    assert "Idle 15 min or more, can be ended · 2" in sessions, sessions
    ways = [t for t in _texts(_page(snap, "memory")) if t.endswith(("idle sessions", "left behind"))]
    assert ways == ["2 idle sessions", "1 process left behind"], ways


# ---------------------------------------------------------------------------
# 3. End, Stop and the system processes
# ---------------------------------------------------------------------------


def test_end_is_offered_only_where_can_end_and_asks_with_that_line() -> None:
    rec = _Rec()
    snap = _quiet()
    mac = _page(snap, "sessions", rec.actions())
    room = snap.control
    for block in [b for b in mac if re.fullmatch(r"belkins-mac-session-\d+", b.key or "")]:
        line = room.sessions[int(block.key.rsplit("-", 1)[1])]
        has_end = "End…" in _texts([block])
        assert has_end == line.can_end, (line.name, has_end)
        if line.can_end:
            before = list(rec.ends)
            block.on_click_x(B.X0 + 30.0)
            assert rec.ends == before, "a click beside End ended something"
            block.on_click_x(B.X1 - 10.0)
            assert rec.ends[-1] == line.pid and block.keep_open is False
        else:
            # The row is the parent of a native submenu (SPEC-CAPACITY 18.5): its own click is a
            # no-op that keeps the menu open, it has no pill, and nothing in its submenu ends it.
            assert block.action in (None, B._noop) and block.on_click_x is None, line.name
            assert block.action is None or block.keep_open is True, line.name
            entries = tuple(getattr(block, "submenu_rows", None) or ())
            assert "End…" not in [e[0] for e in entries], (line.name, entries)
            before = list(rec.ends)
            if block.action is not None:
                block.action()
            for e in entries:
                if e[3] is not None:
                    e[3]()
            assert rec.ends == before, (line.name, "a row that may not be ended ended something")
            assert f"Not offered to end: {line.end_note}" in block.tooltip, block.tooltip
    assert rec.ends == [800, 801], rec.ends
    idle = [b for b in _page(snap, "overview") if (b.key or "").startswith("mac-gain-idle-")]
    assert [t for b in idle for t in _texts([b]) if t.startswith("idle-end")] == ["idle-end-0", "idle-end-1"]


def test_a_system_process_never_carries_an_action() -> None:
    """``Holding most`` names a system process in plain words, with no button and no click; an
    app's row says quitting it frees the memory (a fact) and offers no click either."""
    cap = replace(ctab._calm(), system_big=(SystemProc("fseventsd", 23 * GIB, 0), SystemProc("WindowServer", 2 * GIB, 0),
                                           SystemProc("kernel_task", 3 * GIB, 0), SystemProc("mds_stores", GIB + 1, 0)))
    mac = _page(_ui(cap, ctab._room(QUIET_SESSIONS)), "memory")
    rows = [b for b in mac if (b.key or "").startswith("mac-mem-holder-")]
    titles = [_texts([b])[1] for b in rows]
    for want in ("macOS file events service (system)", "macOS kernel (system)", "macOS window server (system)"):
        assert want in titles, titles
    for block in rows:
        assert block.action is None and block.on_click_x is None, block.key
        if "(system)" in _texts([block])[1]:
            assert "no action" in block.tooltip and len(_texts([block])) == 2, (_texts([block]), block.tooltip)
    assert themes.system_process_name("mds_stores") == "mds_stores (system)"
    holder = _key(_page(_ui(cap, ctab._room(QUIET_SESSIONS)), "overview"), "mac-gain-holder")
    assert holder.action is None and holder.on_click_x is None


# ---------------------------------------------------------------------------
# 4. privacy and honesty
# ---------------------------------------------------------------------------

_CANARIES = ("zqtokcanary", "zq-makercanary", "zq-refcanary", "zq-pathcanary", "zq-queuecanary", "zq-syspath",
             "zq-sessionid", "zq-branchcanary")


def _surfaces(blocks: list[Any]) -> list[str]:
    out = _texts(blocks)
    for b in blocks:
        out += [b.tooltip or "", b.ax or ""]
        for row in getattr(b, "submenu_rows", None) or ():
            out += [str(x) for x in row[:3]]
    return out


def test_no_path_branch_or_command_line_reaches_any_drawn_string_or_tooltip() -> None:
    """Canaries in every field that could carry a path, a branch, a command line or a queue's
    own words: a token, a maker, a refusal, an ignored file's full path, a system process's path,
    the queue's unavailable reason, a session id. None reaches a drawn string, a tooltip, an
    accessibility label or a native submenu row; the file's own name does."""
    rows = (replace(SAFE[0], token="wt:/Users/zqtokcanary/x", maker="zq-makercanary", refusal="zq-refcanary"),
            replace(LOCAL[0], local_names=("/home/zq-pathcanary/.env", "zq-branchcanary/media")),
            *SAFE[1:], *YOURS, LOCAL[1], *WORK, *STAY)
    rows += tuple(wtab._wt(600 + i, "merged", wtab.MERGED, tier="safe", size_min=MIB, maker="zq-makercanary")
                  for i in range(20))
    cap = replace(ctab._calm(leftovers=(ctab.PROVEN,)),
                  system_big=(SystemProc("/zq-syspath/sbin/zqd", 5 * GIB, 0),))
    lines = (replace(QUIET_SESSIONS[0], session_id="zq-sessionid"),) + QUIET_SESSIONS[1:]
    # The queue's unavailable reason rides in the very snapshot whose pages are scanned, so the
    # drawn Memory row, its tooltip and its accessibility label are all checked against it.
    queue = QueueState(installed=True, off=False, unavailable="/Users/zq-queuecanary/state.json")
    snap = replace(_ui(cap, ctab._room(lines), wtab._snap_wt(*rows)), queue=queue)
    seen: list[str] = []
    for page in B.MAC_PAGES:
        seen += _surfaces(_page(snap, page))
    leaks = [(c, s) for s in seen for c in _CANARIES if c in s]
    assert not leaks, leaks[:5]
    assert any("keeps .env, media" in s for s in seen), "the file's own name should be drawn"
    assert any("zqd (system)" in s for s in seen), "the process's own name should be drawn"
    assert "Heavy checks: not read" in seen, "the queue row was not drawn from the scanned snapshot"
    assert themes.wt_keeps(rows[1]) == "keeps .env, media and 3 more"


def test_a_figure_that_was_not_read_is_never_drawn_as_zero() -> None:
    """Nothing read: the answer is a dash, every memory part says unknown, no count or size
    reads 0; an unsized worktree says so, and its group's sum says at least."""
    zero = re.compile(r"(^|\s)0(\.0)? ?(B|MB|GB|KB)\b|(^|\s)0 (worktree|session|folder|idle)|Sessions 0|Worktrees 0")
    snap = _nothing()
    for page in B.MAC_PAGES:
        drawn = _texts(_page(snap, page))
        assert not [t for t in drawn if zero.search(t)], (page, drawn)
    overview = _page(snap, "overview")
    assert _texts([_key(overview, "mac-answer")])[:2] == ["-", "Not read yet"]
    assert _texts([_key(overview, "mac-key")]).count("unknown") == 4
    assert themes.wt_size_of((LOCAL[1],)) == (None, True)
    assert themes.worktree_tier(W11, "local").size_text == "at least 50 MB"
    assert "size not read" in _texts(_page(_quiet(), "wt:local"))
    assert themes.memory_parts(None) == themes.MemoryParts()
    no_machine = replace(ctab._calm(), machine=None)
    assert themes.memory_parts(no_machine).claimed is None and themes.memory_parts(no_machine).free is None


# ---------------------------------------------------------------------------
# 5. height, folds and navigation
# ---------------------------------------------------------------------------


def test_every_page_fits_760pt_in_every_state_without_shrinking_a_row() -> None:
    """The overview and every page under a quiet Mac, the pressure figures, 16 sessions with 3
    idle, 9 leftovers, a moving batch and nothing read: the visible blocks sum to at most 617 pt
    (760 with the 143 every tab shows). Session rows stay 24 pt and group rows 38 pt."""
    for name, snap in _states().items():
        for page in B.MAC_PAGES:
            mac = _page(snap, page)
            height = sum(b.height for b in mac)
            assert mac and height <= TAB_PT, (name, page, height)
            for b in mac:
                if re.fullmatch(r"belkins-mac-session-\d+", b.key or ""):
                    assert b.height == 24.0, (name, b.key, b.height)
                if re.fullmatch(r"mac-group-row-[1-9]\d*", b.key or ""):
                    assert b.height == 38.0, (name, b.key, b.height)


def test_sixteen_sessions_fold_the_quiet_rows_and_never_an_idle_one_that_can_be_ended() -> None:
    snap = _sixteen()
    mac = _page(snap, "sessions")
    keys = [b.key for b in mac]
    room = snap.control
    for i, line in enumerate(room.sessions):
        if line.can_end or line.state == "working":
            assert f"belkins-mac-session-{i}" in keys, (line.name, keys)
    assert "belkins-mac-sessions-more" in keys, keys


def test_the_overview_folds_in_the_decisions_order() -> None:
    """Too tall: first the key's second column moves into the bar's tooltip, then the second
    idle row folds into ``+1 more``, then the disk card folds to its one line."""
    snap = _ui(ctab._calm(leftovers=(ctab.PROVEN,)), ctab._room((WAITS,) + _ends(2)))
    full = sum(b.height for b in _page(snap, "overview"))
    saved = B.MAC_TAB_PT
    try:
        seen = []
        # Measured: the key's fold gives 20 pt, the idle row's 8 (a 28 pt row for a 20 pt line).
        for budget in (full, full - 1.0, full - 21.0, full - 29.0):
            B.MAC_TAB_PT = budget
            mac = _page(snap, "overview")
            keys = [b.key for b in mac]
            seen.append((len(_texts([_key(mac, "mac-key")])), "mac-gain-idle-1" in keys, "mac-disk-move" in keys))
    finally:
        B.MAC_TAB_PT = saved
    assert seen == [(8, True, True), (4, True, True), (4, False, True), (4, False, False)], seen


def test_a_page_click_keeps_the_menu_open_and_lands_on_its_page() -> None:
    snap = _quiet()
    with base._belkins_sandbox():
        blocks = B.build(snap, NOW, themes.ThemeActions())
        row = _key(ctab._mac(blocks), "mac-pages")
        assert row.keep_open is True
        for x, page in ((B.X0 + 20.0, "sessions"), (B.W / 2.0, "worktrees"), (B.X1 - 20.0, "memory")):
            row.on_click_x(x)
            assert B.get_mac_page() == page, (x, B.get_mac_page())
        for page in ("wt:yours", "wt:work", "wt:stay"):
            B.set_mac_page(page)
            back = _key([b for b in blocks if b.tab == "mac" and b.is_visible()], "mac-back")
            assert back.keep_open is True and "Worktrees" in _texts([back])
            back.action()
            assert B.get_mac_page() == "worktrees"
        group = _key([b for b in blocks if b.tab == "mac" and b.is_visible()], "mac-wt-group-wt:local")
        group.action()
        assert B.get_mac_page() == "wt:local" and group.keep_open is True
        B.set_mac_page("wt:safe")
        gone = B.build(_ui(ctab._calm(), ctab._room(QUIET_SESSIONS), wtab._snap_wt(*YOURS)), NOW, themes.ThemeActions())
        assert {b.mac_page for b in gone if b.tab == "mac" and b.is_visible()} == {"worktrees"}, \
            "a group page with no row falls back to Worktrees"
        B.set_mac_page("overview")


# ---------------------------------------------------------------------------
# 6. moving, the Trash, and the view models
# ---------------------------------------------------------------------------


def test_a_running_batch_replaces_the_button_and_dims_every_other_move() -> None:
    """A batch that names no group (an older worker, or a bare ask) is the safe group's: the
    only move a bare ask can make. Its progress and Stop replace the safe button everywhere."""
    rec = _Rec()
    snap = _moving()
    for page in ("overview", "worktrees", "wt:safe"):
        mac = _page(snap, page, rec.actions())
        run = [b for b in mac if (b.key or "").endswith("-moving")]
        assert len(run) == 1 and "Moving 1 of 3" in _texts(run), (page, [b.key for b in mac])
        run[0].on_click_x(B.X1 - 8.0)
    assert rec.halts == 3
    yours = _key(_page(snap, "wt:yours", rec.actions()), "mac-group-move-yours")
    assert yours.action is None and {d["role"] for d in _drawn([yours]) if d["text"].startswith("Move 2")} == \
        {"belkins_cmm_sub"}
    for b in _page(snap, "wt:work", rec.actions()):
        if b.on_click_x is not None:
            b.on_click_x(B.X1 - 8.0)
    assert rec.ones == [] and rec.tiers == [], (rec.ones, rec.tiers)


_GROUP_OF = {"safe": SAFE, "yours": YOURS, "local": LOCAL, "work": WORK}


def test_a_batch_of_each_group_is_drawn_under_its_own_group() -> None:
    """The worker says which group moves (``moving_tier``). Its progress and Stop sit under that
    group on the Worktrees page and on that group's own page, and every other move is dimmed: a
    Stop drawn under another group reads as stopping the wrong folders, and a live safe button
    beside a running batch invites a second one."""
    for tier, rows in _GROUP_OF.items():
        rec = _Rec()
        snap = _moving(tier)
        wt = _page(snap, "worktrees", rec.actions())
        keys = [b.key for b in wt]
        run = [i for i, k in enumerate(keys) if k == "mac-wt-moving"]
        assert len(run) == 1 and keys[run[0] - 1] == f"mac-wt-group-wt:{tier}", (tier, keys)
        if tier != "safe":
            safe_btn = _key(wt, "mac-wt-move-safe")
            assert safe_btn.action is None, tier
            assert {d["role"] for d in _drawn([safe_btn]) if d["text"].startswith("Move 3")} == {"belkins_cmm_sub"}
        own = _page(snap, f"wt:{tier}", rec.actions())
        assert [b.key for b in own if (b.key or "").endswith("-moving")] == ["mac-group-moving"], tier
        assert not [b for b in own if (b.key or "").startswith("mac-group-move-")], tier
        for other in _GROUP_OF:
            if other != tier:
                assert not [b for b in _page(snap, f"wt:{other}") if (b.key or "").endswith("-moving")], (tier, other)
        overview = _page(snap, "overview", rec.actions())
        okeys = [b.key for b in overview]
        assert okeys.count("mac-disk-moving") == 1, (tier, okeys)
        if tier == "safe":
            assert "mac-disk-move" not in okeys
        else:
            # Another group's batch: the safe button stays, dimmed, and the progress follows the
            # line that leads to the other groups.
            assert _key(overview, "mac-disk-move").action is None
            assert okeys.index("mac-disk-moving") > okeys.index("mac-disk-more"), (tier, okeys)
        for page in ("overview", "worktrees", f"wt:{tier}"):
            for b in _page(snap, page, rec.actions()):
                if (b.key or "").endswith("-moving"):
                    b.on_click_x(B.X1 - 8.0)
        assert rec.halts == 3 and rec.tiers == [], (tier, rec.halts, rec.tiers)
        assert len(rows) >= 2


def _shape(snap: Any) -> list[tuple[str, list[tuple[Any, ...]]]]:
    out = []
    for page in B.MAC_PAGES:
        blocks = _page(snap, page)
        out.append((page, [(b.key, b.height, b.tooltip, b.ax, b.action is None) for b in blocks] +
                    [tuple(_texts(blocks))]))
    return out


def test_a_declined_ask_changes_nothing_drawn() -> None:
    """A move button only asks; the app's sheet may say no, and a batch the native menu starts
    never passes through this button. So a click remembers nothing: every page of a snapshot
    draws the same before and after every move button is clicked and declined, and a safe batch
    started afterwards from the native menu is drawn under Can go, with Hold local files' button
    dimmed (review of wave 3, SHOULD 1, 4 and 10). This also keeps these tests independent of
    the order they run in."""
    declined: list[str] = []
    acts = wtab._plus(themes.ThemeActions(),
                      worktree_trash_tier=lambda tier, rows: (declined.append(tier), False)[1],
                      worktree_trash_one=lambda row: (declined.append("one"), False)[1])
    batch = _moving("safe")
    before_quiet, before_batch = _shape(_quiet()), _shape(batch)
    for page in ("overview", "worktrees", "wt:safe", "wt:yours", "wt:local", "wt:work"):
        for b in _page(_quiet(), page, acts):
            if (b.key or "").startswith(("mac-disk-move", "mac-wt-move-", "mac-group-move-")):
                b.action()
            elif re.fullmatch(r"mac-group-row-\d+", b.key or "") and page == "wt:work":
                b.on_click_x(B.X1 - 8.0)
    assert sorted(set(declined)) == ["local", "one", "safe", "yours"], declined
    assert _shape(_quiet()) == before_quiet
    assert _shape(batch) == before_batch
    wt = _page(batch, "worktrees")
    keys = [b.key for b in wt]
    assert keys[keys.index("mac-wt-moving") - 1] == "mac-wt-group-wt:safe", keys
    local = _key(_page(batch, "wt:local"), "mac-group-move-local")
    assert local.action is None, "a declined local ask left its group looking as if it moves"


def test_after_a_batch_moved_counts_only_what_the_trash_holds() -> None:
    """``Moved N from <group>`` counts the batch's tokens that the Trash now holds, whoever
    started the batch: a folder that was refused or already put back is not counted, nothing
    is said while the batch still runs, and no size is drawn, since a moved folder has left the
    list its size was measured in (an unread figure is never a guess)."""
    held = tuple(TrashedWorktree(r.token, r.repo, r.name, NOW - 60.0) for r in SAFE[:2])
    after = replace(W11, items=SAFE[2:] + YOURS + LOCAL + WORK + STAY, trashed=held)
    ended = _wt_plus(after, last_batch=tuple(r.token for r in SAFE), last_batch_tier="safe")
    mac = _page(_ui(ctab._calm(), ctab._room(QUIET_SESSIONS), ended), "worktrees")
    assert _texts([_key(mac, "mac-wt-moved")]) == ["Moved 2 from Can go"]
    assert all("Put back" in _texts([_key(mac, f"belkins-wt-trash-{i}")]) for i in range(2))
    local = _wt_plus(replace(after, trashed=held + (TrashedWorktree(LOCAL[0].token, "pat-notes", "keep-a", NOW),)),
                     last_batch=(LOCAL[0].token, LOCAL[0].token), last_batch_tier="local")
    assert B._mac_wt_moved_line(local) == "Moved 1 from Hold local files", "a repeated token counts once"
    running = _wt_plus(replace(after, moving=(2, 3)), last_batch=tuple(r.token for r in SAFE), last_batch_tier="safe")
    assert B._mac_wt_moved_line(running) == ""
    nothing = _wt_plus(after, last_batch=(YOURS[0].token,), last_batch_tier="yours")
    assert B._mac_wt_moved_line(nothing) == "", "a batch whose folders were all refused moved nothing"
    assert B._mac_wt_moved_line(after) == "", "no batch reported, no line"
    assert "mac-wt-moved" not in [b.key for b in _page(_ui(ctab._calm(), ctab._room(QUIET_SESSIONS), after),
                                                       "worktrees")]


def test_the_tier_view_models() -> None:
    tiers = themes.worktree_tiers(W11)
    assert [(g.tier, g.title, g.count) for g in tiers] == [
        ("safe", "Can go", 3), ("yours", "Made by you or Codex", 2), ("local", "Hold local files", 2),
        ("work", "Hold work", 2), ("", "Stay", 2)]
    safe, local = tiers[0], tiers[2]
    assert (safe.size, safe.floor, safe.size_text) == (600 * MIB, False, "at least 600 MB")  # SPEC 14.7
    assert [r.token for r in safe.rows] == [r.token for r in SAFE]
    assert [r.token for r in local.rows] == [LOCAL[0].token, LOCAL[1].token], "an unsized row goes last"
    assert themes.wt_keeps(LOCAL[0]) == "keeps .env, media, shots and 2 more"
    assert themes.wt_keeps(WORK[0]) == "3 uncommitted or untracked files"
    assert themes.wt_keeps(SAFE[0]) == ""
    assert tiers[4].line == "1 folder gone, 1 in use"
    assert themes.wt_total_line(W11) == "11 worktrees · at least 826 MB"
    assert themes.worktree_tiers(None) is None
    assert themes.worktree_tiers(wtab._snap_wt(ok=False)) is None
    assert themes.wt_tier(replace(SAFE[0], tier="later")) == ""


def test_the_memory_parts_come_from_measured_fields_only() -> None:
    cap = ctab._calm()
    parts = themes.memory_parts(cap)
    m = cap.machine
    sessions = sum(int(s.footprint) for s in cap.sessions)
    other = sum(int(g.footprint) for g in cap.other_apps + cap.tools if g.kind != capacity.KIND_RESIDENT)
    assert parts.sessions == sessions and parts.other_apps == other
    assert parts.rest == m.wanted - sessions - other and parts.free == m.available and parts.ram == m.ram_total
    small = replace(cap, machine=replace(m, wanted=1))
    assert themes.memory_parts(small).rest is None, "a negative rest is not known, never a guess"
    assert themes.memory_parts(replace(cap, ok=False)) == themes.MemoryParts()


def test_names_are_never_cut_to_the_same_string_on_two_rows() -> None:
    names = ["atlas-work-session-b6", "atlas-work-session-c7", "short"]
    cut = B._fit_names(names, "secondary_med", 80.0)
    assert len(set(cut)) == 3 and cut[2] == "short", cut
    assert cut[0].endswith("b6") and cut[1].endswith("c7") and "…" in cut[0], cut
    # On a group page the folder name is cut where it is drawn, at the width that row leaves it.
    twins = tuple(wtab._wt(700 + i, "changes", "1 uncommitted or untracked", tier="work", repo="orbit-very-long-repo",
                           name=f"folderly-suite-session-number-{i}", size_min=(900 - i) * MIB) for i in range(2))
    drawn = [ctab._fitted([b])[3] for b in _page(_ui(ctab._calm(), ctab._room(QUIET_SESSIONS), wtab._snap_wt(*twins)),
                                                 "wt:work") if re.fullmatch(r"mac-group-row-\d+", b.key or "")]
    assert len(drawn) == 2 and drawn[0] != drawn[1], drawn


def _cut_one_step_at_a_time(name: str, fk: str, width: float) -> str:
    """The reference cut: the longest head (at least one character) that fits with ``…``."""
    m = B._Measure()
    if B.text_w(m, name, fk) <= width:
        return name
    head = len(name)
    while head > 1 and B.text_w(m, name[:head].rstrip() + "…", fk) > width:
        head -= 1
    return name[:head].rstrip() + "…"


def test_a_name_is_cut_by_halving_and_to_the_longest_head_that_fits() -> None:
    """The fold loops cut names on every rebuild; a cut that measured every shorter prefix in
    turn cost one measure per character and pushed those one-off prefixes into the 2048-entry
    width cache that the rest of the layout reuses (review of wave 3, CONSIDER 5). A cut measures
    about log2 of the name's length and still keeps the longest head that fits."""
    names = ["folderly-suite-session-number-forty-two-and-then-some-more-words", "orbit-7c agent 0001  tail",
             "a" * 90, "vega-ui", "x"]
    for width in (12.0, 40.0, 80.0, 150.0):
        assert B._fit_names(names, "secondary_med", width) == \
            [_cut_one_step_at_a_time(n, "secondary_med", width) for n in names], width
    calls = [0]
    real = B.text_w

    def counting(pen: Any, s: str, fk: str) -> float:
        calls[0] += 1
        return real(pen, s, fk)

    B.text_w = counting
    try:
        B._fit_names([names[0]], "secondary_med", 60.0)
    finally:
        B.text_w = real
    assert calls[0] <= 9, f"{calls[0]} measures to cut one 64-character name"


def test_the_switch_the_queue_and_activity_monitor() -> None:
    rec = _Rec()
    mac = _page(_quiet(), "memory", rec.actions())
    _key(mac, "mac-mem-notify").action()
    _key(mac, "mac-mem-am").action()
    assert rec.settings == [("capacity_notifications_enabled", False)] and rec.opened == 1
    # The heavy-check row says what was read, in the native menu's words (heavy_queue.queue_words):
    # a queue never read (Capacity off, before its first pass) is "not read", never "not
    # installed", which would state as fact that hq is missing (review of wave 3, SHOULD 2, 3, 9).
    assert _quiet().queue is None
    assert "not read" in _texts([_key(mac, "mac-mem-queue")])
    lanes = (QueueLane("mem", 2, 1, 2), QueueLane("cpu", 1, 0, 1))
    for q, want in ((None, "not read"), (QueueState(installed=False, off=False), "not installed"),
                    (QueueState(installed=True, off=True), "off"),
                    (QueueState(installed=True, off=False, unavailable="the folder could not be read"), "not read"),
                    (QueueState(installed=True, off=False, lanes=lanes), "1 running, 3 waiting")):
        row = _key(_page(replace(_quiet(), queue=q), "memory"), "mac-mem-queue")
        assert want in _texts([row]) and row.tooltip == f"Heavy checks: {want}", (q, want, _texts([row]))
    # Drawn whole, not only in the tooltip: "3 running, 0 waiting" was cut to "waiti..." at a fixed
    # 110 pt on the real screen (5 Dec 2026); the figure may use the room the short title leaves.
    busy = (QueueLane("mem", 1, 12, 4), QueueLane("cpu", 2, 0, 6))
    row = _key(_page(replace(_quiet(), queue=QueueState(installed=True, off=False, lanes=busy)), "memory"), "mac-mem-queue")
    assert "12 running, 10 waiting" in _texts([row]), _texts([row])


# ---------------------------------------------------------------------------
# runner
# ---------------------------------------------------------------------------


def test_a_holder_row_gives_its_figure_the_room_its_title_leaves() -> None:
    """The figure of a Memory-page row may use the room a short title leaves: "3 running, 0 waiting"
    (110.7 pt) was cut to "waiti..." at a fixed 110 pt on the real screen (5 Dec 2026). The shared
    paint recorder keeps strings before any cut, so this test reads the width each one is given."""
    from cc_usage_widget.card_base import Pen

    seen: list[tuple[str, Any]] = []
    real_text = B.text

    def recording(pen: Any, s: str, fk: str, role: str, x: float, baseline: float, **kw: Any) -> float:
        seen.append((s, kw.get("maxw")))
        w = B.text_w(pen, s, fk)
        return min(w, kw["maxw"]) if kw.get("maxw") is not None else w

    B.text = recording  # type: ignore[assignment]
    try:
        figure = "12 running, 10 waiting"
        B._mac_name_row("Heavy checks", "", figure)(Pen(), 0.0)
    finally:
        B.text = real_text  # type: ignore[assignment]
    given = [m for t, m in seen if t == figure]
    need = B.text_w(Pen(), figure, "num")
    assert given and given[0] is not None and given[0] >= need, (given, need)


def test_a_session_at_a_limit_says_so_in_its_cell_and_it_fits() -> None:
    """A stop at a limit or on credits sits under "Waiting for you", whose title does not say why,
    so its cell keeps a one-word reason; and the cell fits its 54 pt column whole. Splitting on the
    first space drew "a limit 5..." in the live bar (5 Dec 2026)."""
    from cc_usage_widget.card_base import Pen
    cell = B._ses_right_cell
    assert cell("limit", "at a limit 5m+") == "limit 5m+"
    assert cell("limit", "at a limit") == "limit"
    assert cell("credits", "out of credits 30m+") == "no credits"
    assert cell("waiting", "waiting 15m+") == "15m+"
    assert cell("working", "working") == "working"
    pen = Pen()
    for text_s in ("limit 30m+", "no credits", "limit 48h"):
        assert B.text_w(pen, text_s, "caption") <= B._SES_COL_RIGHT, (text_s, B.text_w(pen, text_s, "caption"))
    # and the drawn row uses it: a session at a limit, on the Sessions page.
    limited = ctab._line(950, "orbit-limit", "limit", mb=400, usd=3.0, since=NOW - 400)
    mac = _page(_ui(ctab._calm(), ctab._room(QUIET_SESSIONS + (limited,))), "sessions")
    drawn = [t for b in mac if (b.key or "").startswith("belkins-mac-session-") for t in _texts([b])]
    assert any(t.startswith("limit") for t in drawn), drawn
    assert not any(t.startswith("a limit") for t in drawn), drawn


def _tests() -> list[tuple[str, Any]]:
    items = [(name, obj) for name, obj in globals().items() if name.startswith("test_") and callable(obj)]
    return sorted(items, key=lambda pair: pair[1].__code__.co_firstlineno)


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
