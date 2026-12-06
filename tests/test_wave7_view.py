"""Wave 7 as the Belkins widget draws it (SPEC-CAPACITY 19.7, with 19.1 to 19.5 for the shapes).

What these tests hold, and why each matters:

* the Memory page's MCP line is ``McpCost.sentence`` as the engine made it, the parent of a
  submenu that lists each kind's words with its tip; with an empty sentence (no server runs)
  there is no line at all: a line about nothing reads as a cost nobody pays;
* the container VM's holder row is the parent of a submenu: each container's own name (as its
  tool printed it, never joined to a path), its memory and its limit, the read's advice, and
  ``Open <app>`` that sends exactly that row's offer: an Open sent with another row's offer
  would open the wrong app. A failed read says the containers could not be listed, a size not
  read is ``unknown`` and never zero;
* opening the Memory page asks the worker for one container read; a rebuild of the open page
  is not an opening: the menu rebuilds every few seconds and a read runs a command line;
* the tuning findings are one line each under ``Ways to free memory here``, only when there
  are any, in the report's words;
* the Sessions page's vendor line with proven Codex sessions is the parent of a submenu of
  their words and tips; a line with none draws exactly as it did before wave 7;
* the Machine rows carry the 15-minute load and the core kinds, each only when it was read: an
  unread figure drawn as 0 would read as an idle Mac or a processor with no cores;
* every page still fits 760 pt, and the Memory page folds the six-hour lines first, then the
  tuning findings, then holders.

The other lanes add the fields in their own trees: the stand-ins here carry exactly the fields
SPEC 19.1 to 19.4 name, and a snapshot proxy carries the new ``UiSnapshot`` fields. Fixtures are
invented names (orbit-db, pat, /work/orbit). Nothing here opens, reads containers or signals:
every action is a recording stand-in.

Run standalone:
    CC_USAGE_WIDGET_NO_REVEAL=1 ~/.local/share/uv/tools/claude-swap/bin/python tests/test_wave7_view.py
"""

from __future__ import annotations

import os
import re
import sys
import traceback
from dataclasses import dataclass, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from cc_usage_widget import card_base, themes  # noqa: E402
from cc_usage_widget import vendors as vendors_mod  # noqa: E402
from cc_usage_widget.themes import belkins as B  # noqa: E402

import test_apps_view as apv  # noqa: E402
import test_capacity_ui as base  # noqa: E402
import test_control_tab as ctab  # noqa: E402
import test_mac_widget as mw  # noqa: E402
import test_needs_view as nv  # noqa: E402

MIB = 1024**2
GIB = 1024**3
NOW = base.NOW
TAB_PT = 760.0 - 143.0
"""The menu's 760 pt less the 143 every tab shows (the full hero 68, the tab bar 35, the dock 40)."""


# ---------------------------------------------------------------------------
# stand-ins with exactly the fields of SPEC-CAPACITY 19.1 to 19.4
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class McpKind:
    label: str
    sessions: int
    procs: int
    footprint: int | None
    called_sessions: int | None
    calls: int | None
    text: str
    tip: str
    names: str = ""
    figure: str = ""


@dataclass(frozen=True)
class McpCost:
    built_at: float
    kinds: tuple[Any, ...]
    footprint: int | None
    sessions: int
    sentence: str
    schema: str = "bswap.mcp/1"
    idle_sessions: int | None = None
    idle_footprint: int | None = None


@dataclass(frozen=True)
class TuningReport:
    days: tuple[Any, ...]
    findings: tuple[tuple[str, str, str], ...]
    schema: str = "bswap.tuning/1"


@dataclass(frozen=True)
class ContainerRead:
    read_at: float
    ok: bool
    rows: tuple[tuple[str, int | None, int | None], ...]
    vm_bytes: int | None
    used_bytes: int | None
    advice: str
    note: str


@dataclass(frozen=True)
class CodexSession:
    pid: int
    start_us: int
    place: str
    account: str
    thread: str
    footprint: int | None
    running_for: str
    text: str
    tip: str
    names: str = ""
    figure: str = ""


@dataclass(frozen=True)
class VendorLine:
    """``vendors.VendorLine``'s fields with wave 7's ``rows`` as the new last one."""

    key: str
    title: str
    count: int | None
    noun: str
    footprint: int | None
    usd: float | None
    usd_note: str
    text: str
    tip: str
    rows: tuple[Any, ...] = ()


class _Plus:
    """A snapshot with the fields another lane adds (``mcp``, ``tuning``, ``containers``): every
    other attribute is the real one's. Only ``getattr`` reaches the new fields, as in the view."""

    def __init__(self, inner: Any, **extra: Any) -> None:
        self._inner = inner
        self.__dict__.update(extra)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


SERVER = McpKind("server.py", 10, 10, 422 * MIB, 2, 31,
                 "server.py · 10 sessions · 422 MB · called in 2 since yesterday",
                 "server.py runs in 10 sessions and was called in 2 of them since yesterday.",
                 "server.py · 10 sessions", "422 MB · called in 2 since yesterday")
DOCS = McpKind("docs-mcp", 2, 2, 31 * MIB, None, None, "docs-mcp · 2 sessions · 31 MB",
               "docs-mcp could not be tied to a tool name: no call figure.", "docs-mcp · 2 sessions", "31 MB")
MCP = McpCost(NOW, (SERVER, DOCS), 453 * MIB, 10, "MCP servers: 12 in 10 sessions hold 453 MB")
FINDINGS = (("forked_workers", "Test workers: up to 8 at once, 9.6 GB (seen on 4 of 7 days)",
             "The largest number of test workers seen at once on a day, and their memory."),
            ("repeated_typechecks", "Typechecks: 41 runs, 12 overlapped another (seen on 5 of 7 days)",
             "Typecheck runs that started while another was still running."))
TUNING = TuningReport((), FINDINGS)
ADVICE = "The VM holds 4.5 GB and its containers use 1.1 GB: its memory limit can be lowered in the app's own settings"
READ = ContainerRead(NOW, True, (("orbit-db", 812 * MIB, 2 * GIB), ("pat-cache", 300 * MIB, None)), int(4.5 * GIB),
                     int(1.1 * GIB), ADVICE, "")
FAILED = ContainerRead(NOW, False, (), None, None, "", "the container tool did not answer in 4 s")
ROW_A = CodexSession(5101, 1_700_000_000_000_000, "orbit", "work", "a1b2c3d4", 410 * MIB, "2h",
                     "orbit · work · 410 MB · 2h", "Codex thread a1b2c3d4 in orbit, on account work.", "orbit · work",
                     "410 MB · 2h")
ROW_B = CodexSession(5102, 1_700_000_100_000_000, "pat-notes", "", "e5f6a7b8", None, "15m",
                     "pat-notes · default · 15m", "Codex thread e5f6a7b8 in pat-notes, on the default home.",
                     "pat-notes · default", "15m")

def _codex_rows(rows: tuple[Any, ...] = (ROW_A, ROW_B)) -> VendorLine:
    c = nv.CODEX
    return VendorLine(c.key, c.title, c.count, c.noun, c.footprint, c.usd, c.usd_note, c.text, c.tip, rows)


def _mem_snap(**extra: Any) -> Any:
    """The four offered holders of ``test_apps_view`` (the container VM third) and *extra*."""
    return _Plus(apv._snap(), **extra)


class _Rec:
    def __init__(self) -> None:
        self.opened: list[Any] = []
        self.reads = 0

    def actions(self) -> Any:
        from test_worktrees_tab import _plus

        def read() -> None:
            self.reads += 1

        return _plus(themes.ThemeActions(), app_open=self.opened.append, containers_read=read)


def _memory(snap: Any, actions: Any = None) -> list[Any]:
    return mw._page(snap, "memory", actions)


def _keys(blocks: list[Any]) -> list[str]:
    return [b.key or "" for b in blocks]


def _sub(block: Any) -> tuple[Any, ...]:
    return tuple(getattr(block, "submenu_rows", None) or ())


def _vm_row(blocks: list[Any]) -> Any:
    return apv._row(blocks, "Container VM")


class _SymPen(base._Rec):
    """A real pen that also records the symbols it draws."""

    def __init__(self, sink: list[dict[str, Any]], syms: list[str]) -> None:
        super().__init__(sink)
        self.syms = syms

    def symbol(self, name: str, *a: Any, **k: Any) -> Any:
        self.syms.append(name)
        return super().symbol(name, *a, **k)


def _symbols(block: Any) -> list[str]:
    from AppKit import NSImage

    syms: list[str] = []
    img = NSImage.alloc().initWithSize_((card_base.W, max(1.0, block.height)))
    img.lockFocus()
    try:
        block.paint(_SymPen([], syms), card_base.W, block.height)
    finally:
        img.unlockFocus()
    return syms


# ---------------------------------------------------------------------------
# 1. the MCP line
# ---------------------------------------------------------------------------


def test_the_mcp_line_is_the_sentence_and_its_submenu_lists_each_kind_with_its_tip() -> None:
    """The line is the engine's sentence word for word; its submenu is each kind's words with
    its tip and nothing to click (the panel never edits Claude Code's configuration)."""
    mac = _memory(_mem_snap(mcp=MCP))
    line = mw._key(mac, "mac-mem-mcp")
    assert " ".join(mw._texts([line])) == "MCP servers: 12 in 10 sessions hold 453 MB", mw._texts([line])
    # Names, then the figure apart: a row too wide for the submenu loses names, never its figure.
    assert _sub(line) == (
        ("server.py · 10 sessions", "422 MB · called in 2 since yesterday",
         "server.py runs in 10 sessions and was called in 2 of them since yesterday.", None),
        ("docs-mcp · 2 sessions", "31 MB", "docs-mcp could not be tied to a tool name: no call figure.", None),
    ), _sub(line)
    assert "called none" not in line.tooltip, "an unknown idle count was drawn"
    # The calls are today's and yesterday's (Y8 of the wave 7 fix round): no word the view
    # writes itself about them says today.
    assert "its calls since yesterday" in line.tooltip and "today" not in line.tooltip, line.tooltip
    idle = mw._key(_memory(_mem_snap(mcp=replace(MCP, idle_sessions=7, idle_footprint=300 * MIB))), "mac-mem-mcp")
    assert idle.tooltip.splitlines()[:2] == ["MCP servers: 12 in 10 sessions hold 453 MB",
                                             "7 of the 10 sessions that run them called none since yesterday."], \
        idle.tooltip
    zero = mw._key(_memory(_mem_snap(mcp=replace(MCP, idle_sessions=0))), "mac-mem-mcp")
    assert "0 of the 10 sessions that run them called none since yesterday." in zero.tooltip, \
        "a read zero is a figure"
    assert line.keep_open is True and "chevron.right" in _symbols(line)
    keys = _keys(mac)
    # Under the holders, above the ways to free memory: it is a holder of memory, not a move.
    assert keys.index("mac-mem-holder-3") < keys.index("mac-mem-mcp") < keys.index("mac-mem-queue"), keys


def test_no_mcp_line_when_the_sentence_is_empty_or_there_is_no_cost() -> None:
    """``sentence`` is ``""`` when no server runs: no line, even if kinds were left in the object."""
    for snap in (_mem_snap(mcp=replace(MCP, sentence="  ")), _mem_snap(mcp=None), apv._snap()):
        assert "mac-mem-mcp" not in _keys(_memory(snap)), _keys(_memory(snap))
        # The view's own answer, which the native menus read too: no sentence, no kinds.
        assert themes.mcp_line(snap) == ("", ()), themes.mcp_line(snap)


# ---------------------------------------------------------------------------
# 2. the container row
# ---------------------------------------------------------------------------


def test_the_container_row_lists_each_container_by_its_own_name_with_memory_and_limit() -> None:
    rec = _Rec()
    mac = _memory(_mem_snap(containers=READ), rec.actions())
    sub = _sub(_vm_row(mac))
    left = [r[0] for r in sub]
    # Each name exactly as the tool printed it: never joined to a folder or path.
    assert left[:2] == ["orbit-db", "pat-cache"], left
    assert sub[0][1] == "812 MB · limit 2.0 GB", sub[0]
    # A limit not read is unknown, never 0 MB.
    assert sub[1][1] == "300 MB · limit unknown", sub[1]
    assert not [s for r in sub for s in r[:3] if "/" in str(s)], sub
    # The advice is the read's own sentence on as many lines as a submenu title holds (56
    # characters), each line carrying the whole sentence as its tip; nothing of it is cut.
    assert left[2:4] == ["The VM holds 4.5 GB and its containers use 1.1 GB: its",
                         "memory limit can be lowered in the app's own settings"], left
    assert " ".join(left[2:4]) == ADVICE and sub[2][2] == sub[3][2] == ADVICE, sub
    assert all(len(x) <= 56 for x in left[2:4])
    assert left[4:] == [f"read {themes.wt_clock(NOW)}", "Open Container VM"], left
    # Only the container VM's row has the containers.
    for b in apv._holders(mac):
        if b is not _vm_row(mac):
            assert not _sub(b), (b.key, _sub(b))


def test_open_sends_exactly_the_container_rows_offer() -> None:
    """Open goes through ``app_open`` with that row's own offer, never another row's."""
    rec = _Rec()
    mac = _memory(_mem_snap(containers=READ), rec.actions())
    open_row = next(r for r in _sub(_vm_row(mac)) if r[0].startswith("Open "))
    open_row[3]()
    assert rec.opened == [apv.VM], rec.opened
    # The row's pills keep their own click.
    assert apv._pills(_vm_row(mac)) == ["Quit…", "Restart…"], apv._pills(_vm_row(mac))


def test_a_failed_read_says_the_containers_could_not_be_listed() -> None:
    mac = _memory(_mem_snap(containers=FAILED), _Rec().actions())
    sub = _sub(_vm_row(mac))
    assert sub[0] == ("Containers could not be listed", "", "the container tool did not answer in 4 s", None), sub
    assert [r[0] for r in sub] == ["Containers could not be listed", f"read {themes.wt_clock(NOW)}",
                                   "Open Container VM"], sub
    # Before any read: said, never an empty list read as "no container".
    unread = _sub(_vm_row(_memory(_mem_snap(), _Rec().actions())))
    assert unread[0][0] == "Containers not read yet", unread
    # A read that listed nothing says so.
    empty = _sub(_vm_row(_memory(_mem_snap(containers=replace(READ, rows=(), advice="")), _Rec().actions())))
    assert [r[0] for r in empty] == ["No container is running", f"read {themes.wt_clock(NOW)}",
                                     "Open Container VM"], empty
    # A memory figure not read is unknown, never zero.
    blind = replace(READ, rows=(("orbit-db", None, 2 * GIB),))
    assert _sub(_vm_row(_memory(_mem_snap(containers=blind))))[0][1] == "unknown · limit 2.0 GB"


def test_opening_the_memory_page_asks_for_one_container_read_not_one_per_rebuild() -> None:
    """A read runs the container tool's command line, so it is asked for at each OPENING of the
    Memory page and at nothing else (SPEC-CAPACITY 19.3, as the join decided). Three openings:
    the page shown from another page, the Mac tab shown with the page chosen (built a moment
    after the click, as the menu builds a tab only when it is shown, 19.5), and the menu opening
    on both (the page stays chosen between openings). A rebuild is never one: the menu rebuilds
    every few seconds."""
    rec = _Rec()
    snap = _mem_snap(containers=READ)
    with base._belkins_sandbox():
        try:
            B.set_mac_page("memory")  # chosen while the Hub is shown: nothing of it is seen
            blocks = B.build(snap, NOW, rec.actions())
            B.menu_opened()
            assert rec.reads == 0, "a page that is not shown asked for a read"
            # The Mac tab clicked: shown before it is built; its builder serves the opening once.
            B.set_active_tab("mac")
            assert rec.reads == 0, "asked before the tab was built from the newest snapshot"
            assert any(b.tab == "mac" for b in blocks)  # the open menu builds the shown tab
            assert rec.reads == 1, rec.reads
            for _ in range(3):  # the menu rebuilds every few seconds while the page is open
                B.build(snap, NOW, rec.actions())
            B.set_mac_page("memory")  # a click on the page already shown is no opening
            assert rec.reads == 1, rec.reads
            B.menu_opened()  # the menu opens again on the Memory page
            assert rec.reads == 2, rec.reads
            B.set_mac_page("overview")
            B.menu_opened()  # the overview shown: no opening of the Memory page
            B.set_mac_page("memory")
            assert rec.reads == 3, rec.reads
            B.set_active_tab("party")
            B.menu_opened()
            B.set_active_tab("mac")  # the tab was built from this snapshot already: asked at once
            assert rec.reads == 4, rec.reads
            # An opening that came before its tab was built, then left before the build, is none.
            B.set_active_tab("party")
            later = B.build(snap, NOW, rec.actions())
            B.set_active_tab("mac")
            B.set_active_tab("party")
            B.every_tab(later)
            assert rec.reads == 4, "a tab built while another was shown asked for a read"
            # With no container row there is nothing to show a read in: nothing is asked, and a
            # rebuild that brings the row back is still no opening.
            no_vm = _Plus(apv._snap(cap=apv._cap(tools=(apv.ToolGroup(key="chatgpt_codex", label="ChatGPT / Codex",
                                                                      procs=93, footprint=int(7.9 * GIB)),))))
            no_vm_blocks = B.build(no_vm, NOW, rec.actions())
            B.set_active_tab("mac")
            assert any(b.tab == "mac" for b in no_vm_blocks)
            B.menu_opened()
            B.set_mac_page("overview")
            B.set_mac_page("memory")
            assert rec.reads == 4, rec.reads
            B.build(snap, NOW, rec.actions())
            assert rec.reads == 4, "a rebuild that brought the row back asked for a read"
        finally:
            B.set_mac_page("overview")


def test_only_the_newest_builds_actions_are_asked() -> None:
    """``build`` forgets the ask of the build before it: a Mac tab clicked in a menu built from a
    newer snapshot asks through that menu's actions, never an older one's."""
    old, new = _Rec(), _Rec()
    snap = _mem_snap(containers=READ)
    with base._belkins_sandbox():
        try:
            B.set_mac_page("memory")
            B.set_active_tab("mac")
            B.build(snap, NOW, old.actions())
            B.set_active_tab("party")
            blocks = B.build(snap, NOW, new.actions())
            B.set_active_tab("mac")
            list(blocks)
            assert (old.reads, new.reads) == (0, 1), (old.reads, new.reads)
        finally:
            B.set_mac_page("overview")


def test_the_container_row_says_when_it_was_read_and_how_before_any_read() -> None:
    """Before any read the line says so and its tip says when a read comes; a read's last line
    before ``Open`` is ``read HH:MM`` from the read's own time, so a list kept from an earlier
    opening never reads as now."""
    import time as _t

    unread = _sub(_vm_row(_memory(_mem_snap(), _Rec().actions())))
    assert unread[0][:3] == ("Containers not read yet", "", "They are read when this page opens, at most once a "
                             "minute, and never while memory is critical. The list fills in here when the read "
                             "ends."), unread[0]
    at = _t.mktime((2026, 12, 5, 14, 2, 0, 0, 0, -1))
    for read in (replace(READ, read_at=at), replace(FAILED, read_at=at)):
        left = [r[0] for r in _sub(_vm_row(_memory(_mem_snap(containers=read), _Rec().actions())))]
        assert left[-2:] == ["read 14:02", "Open Container VM"], left
    # A read with no usable time draws no time.
    left = [r[0] for r in _sub(_vm_row(_memory(_mem_snap(containers=replace(READ, read_at=float("nan"))),
                                               _Rec().actions())))]
    assert not [x for x in left if x.startswith("read ")], left


# ---------------------------------------------------------------------------
# 3. tuning findings
# ---------------------------------------------------------------------------


def test_the_tuning_findings_are_one_line_each_under_ways_to_free_memory() -> None:
    mac = _memory(_mem_snap(tuning=TUNING))
    keys = _keys(mac)
    lines = [mw._key(mac, f"mac-mem-tuning-{i}") for i in range(2)]
    assert [" ".join(mw._texts([b])) for b in lines] == [FINDINGS[0][1], FINDINGS[1][1]], [mw._texts([b]) for b in lines]
    assert [b.tooltip for b in lines] == [FINDINGS[0][2], FINDINGS[1][2]]
    assert keys.index("mac-mem-ways") < keys.index("mac-mem-tuning-0") < keys.index("mac-mem-queue"), keys
    assert not [b for b in lines if b.action is not None], "a finding offers no click"
    assert "mac-mem-tuning-2" not in keys


def test_no_tuning_line_without_a_finding() -> None:
    """No finding, no line, and with no saver either no ``Ways to free memory here`` head."""
    for snap in (_mem_snap(tuning=TuningReport((), ())), _mem_snap(tuning=None),
                 _mem_snap(tuning=TuningReport((), (("queue_bypass", "  ", "tip"), ("bad",))))):
        assert not [k for k in _keys(_memory(snap)) if k.startswith("mac-mem-tuning")], _keys(_memory(snap))
    full = apv._snap()
    bare = replace(full, control=replace(full.control, savers=()))  # ``ctab._snap`` fills empty savers
    assert "mac-mem-ways" not in _keys(_memory(_Plus(bare, tuning=None)))
    with_findings = _keys(_memory(_Plus(bare, tuning=TUNING)))
    assert "mac-mem-ways" in with_findings and "mac-mem-tuning-1" in with_findings, with_findings


# ---------------------------------------------------------------------------
# 4. the Sessions page's vendor line
# ---------------------------------------------------------------------------


def test_a_vendor_line_with_proven_sessions_lists_them_in_its_submenu() -> None:
    snap = nv._snap(vendors=(_codex_rows(), nv.AGY))
    mac = mw._page(snap, "sessions")
    codex, agy = mw._key(mac, "belkins-mac-vendor-0"), mw._key(mac, "belkins-mac-vendor-1")
    assert " ".join(mw._texts([codex])) == nv.CODEX.text
    assert _sub(codex) == ((ROW_A.names, ROW_A.figure, ROW_A.tip, None),
                           (ROW_B.names, ROW_B.figure, ROW_B.tip, None)), _sub(codex)
    # A row with no split keeps its whole words as names.
    plain = mw._key(mw._page(nv._snap(vendors=(_codex_rows((replace(ROW_A, names="", figure=""),)),)), "sessions"),
                    "belkins-mac-vendor-0")
    assert _sub(plain) == ((ROW_A.text, "", ROW_A.tip, None),), _sub(plain)
    assert codex.keep_open is True and "chevron.right" in _symbols(codex)
    assert codex.tooltip.startswith(nv.CODEX.tip), codex.tooltip
    assert not _sub(agy) and agy.action is None


def test_a_vendor_line_with_no_row_draws_exactly_as_before() -> None:
    """The real ``vendors.VendorLine`` as this base has it (no ``rows`` field) and a stand-in with
    ``rows=()`` draw the same block: same words, height, tooltip, no action, no submenu, no chevron."""
    c = nv.CODEX
    real_line = vendors_mod.VendorLine(c.key, c.title, c.count, c.noun, c.footprint, c.usd, c.usd_note, c.text, c.tip)
    real = mw._key(mw._page(nv._snap(vendors=(real_line,)), "sessions"), "belkins-mac-vendor-0")
    empty = mw._key(mw._page(nv._snap(vendors=(_codex_rows(()),)), "sessions"), "belkins-mac-vendor-0")
    for b in (real, empty):
        assert not _sub(b) and b.action is None and "chevron.right" not in _symbols(b), b.key
    assert (mw._texts([real]), real.height, real.tooltip, real.ax) == (
        mw._texts([empty]), empty.height, empty.tooltip, empty.ax)
    assert real.tooltip == nv.CODEX.tip


# ---------------------------------------------------------------------------
# 5. the Machine rows
# ---------------------------------------------------------------------------


class _M:
    """``capacity.Machine`` with wave 7's last fields."""

    def __init__(self, inner: Any, **extra: Any) -> None:
        self._inner = inner
        self.__dict__.update(extra)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


def _machine_rows(**extra: Any) -> dict[str, Any]:
    m = _M(base._machine(load1=6.1, load5=7.0), **extra)
    view = themes.capacity_view(base._cap(machine=m))
    return {r.left: r for r in view.rows if r.group == "machine"}


def test_the_machine_rows_carry_the_15_minute_load_and_the_cores_when_read() -> None:
    """The CPU row says the three loads on its cores as before; the kinds of core go in its
    tooltip under the Mac's own names (the build Mac's are Super and Performance), never a
    ``performance`` or ``efficiency`` of ours, and there is no row of their own."""
    rows = _machine_rows(load15=8.0, core_kinds=(("Super", 6), ("Performance", 12)))
    assert rows["CPU"].right == "42% busy · load 6.1 / 7.0 / 8.0 on 8 cores", rows["CPU"]
    assert "15 minutes" in rows["CPU"].tip, rows["CPU"].tip
    assert "6 Super and 12 Performance cores" in rows["CPU"].tip, rows["CPU"].tip
    assert "Cores" not in rows and "efficiency" not in rows["CPU"].tip.lower(), rows
    three = _machine_rows(core_kinds=(("Super", 4), ("Performance", 6), ("Efficiency", 2)))
    assert "4 Super, 6 Performance and 2 Efficiency cores" in three["CPU"].tip, three["CPU"].tip


def test_an_unread_load_or_core_count_is_left_out_never_drawn_as_zero() -> None:
    rows = _machine_rows(load15=None, core_kinds=())
    assert rows["CPU"].right == "42% busy · load 6.1 on 8 cores", rows["CPU"]
    assert "cores" not in rows["CPU"].tip, rows["CPU"].tip
    assert _machine_rows()["CPU"].right == "42% busy · load 6.1 on 8 cores"  # a Machine with no such field
    one = _machine_rows(load15=float("nan"), core_kinds=(("Super", 10),))
    assert one["CPU"].right == "42% busy · load 6.1 on 8 cores", one["CPU"]
    # A list that is not whole says nothing of the kinds: half a processor is not the processor.
    for broken in ((("Super", 6), ("", 12)), (("Super", 6), ("Performance", None)), (("Super", True),),
                   (("Super", -1),), "Super 6"):
        assert themes.machine_cores_words(_M(base._machine(), core_kinds=broken)) == "", broken
    assert themes.machine_cores_words(_M(base._machine(), core_kinds=(("Super", 0), ("Performance", 4)))) == \
        "0 Super and 4 Performance cores", "a read zero is a figure"


# ---------------------------------------------------------------------------
# 6. 760 pt and the fold
# ---------------------------------------------------------------------------


def _everything() -> Any:
    """Every wave-7 line at once over the fixture with a system holder and the most savers."""
    snap = apv._snap(cap=apv._cap(system_big=apv.WINDOW_SERVER, leftovers=(ctab.PROVEN,)))
    three = TuningReport((), FINDINGS + (("queue_bypass", "Heavy runs outside the queue: 9 while it was on "
                                                          "(seen on 3 of 7 days)", "Heavy processes that ran "
                                                          "around the queue while it was on."),))
    return _Plus(snap, mcp=MCP, tuning=three, containers=READ)


def test_every_page_fits_760pt_with_every_wave7_line() -> None:
    states = {"memory": (_everything(), "memory"), "memory-none": (_mem_snap(), "memory"),
              "sessions": (nv._snap(vendors=(_codex_rows(), nv.AGY)), "sessions")}
    for name, (snap, page) in states.items():
        mac = mw._page(snap, page)
        height = sum(b.height for b in mac)
        assert mac and height <= TAB_PT, (name, height)
    for name, snap in mw._states().items():
        snap = _Plus(snap, mcp=MCP, tuning=TUNING, containers=READ)
        mac = _memory(snap)
        assert sum(b.height for b in mac) <= TAB_PT, (name, sum(b.height for b in mac))


def test_the_memory_page_folds_lines_then_tuning_then_holders() -> None:
    """Too tall: first the six-hour lines go, then the tuning findings from the bottom up, then
    holders; the MCP line stays. Measured on the drawn page, with a budget shrunk step by step."""
    snap = _everything()
    saved = B.MAC_TAB_PT
    seen: list[tuple[int, int, int, bool]] = []
    try:
        B.MAC_TAB_PT = 5000.0
        budget = sum(b.height for b in _memory(snap))  # the page with nothing folded
        while budget > 200.0:
            B.MAC_TAB_PT = budget
            mac = _memory(snap)
            keys = _keys(mac)
            height = sum(b.height for b in mac)
            n_tr = sum(1 for k in keys if k.startswith("mac-mem-trend-"))
            n_tu = sum(1 for k in keys if k.startswith("mac-mem-tuning-"))
            n_ho = sum(1 for k in keys if re.fullmatch(r"mac-mem-holder-\d+", k))
            seen.append((n_tr, n_tu, n_ho, "mac-mem-mcp" in keys))
            # While a holder is left to fold, the page fits its budget: never past it.
            assert n_ho == 1 or height <= budget, (budget, height, seen[-1])
            budget -= 9.0
    finally:
        B.MAC_TAB_PT = saved
    assert seen[0][:3] == (3, 3, 4), seen[0]
    for (tr0, tu0, ho0, _m0), (tr1, tu1, ho1, _m1) in zip(seen, seen[1:]):
        if tu1 < tu0:
            assert tr0 == 0, ("a tuning line folded while a six-hour line stood", seen)
        if ho1 < ho0:
            assert tr0 == 0 and tu0 == 0, ("a holder folded before the lines and findings", seen)
    assert all(m for *_x, m in seen), "the MCP line never folds"
    assert any(tu == 0 and ho == 4 for _tr, tu, ho, _m in seen), seen
    assert seen[-1][2] == 1, seen[-1]


# ---------------------------------------------------------------------------
# 7. every new word measured in its real cell (the wave-7 join)
# ---------------------------------------------------------------------------

PLACE40 = "orbit-7c-knowledge-graph-ingest-pipeline"
CORE24 = "SuperPerformanceClusterX"
LABEL40 = "node orbit-7c-knowledge-graph-server.mjs"


class _Measured(card_base.Pen):
    """A real pen that records each string with the width it was given."""

    def __init__(self, sink: list[tuple[str, float, float | None]]) -> None:
        super().__init__()
        self.sink = sink

    def text(self, s: str, x: float, baseline_y: float, size: float, weight: Any = "regular",
             role: Any = "label", *, mono: bool = False, right: bool = False, center: bool = False,
             maxw: float | None = None, code: bool = False, kern: float | None = None,
             rounded: bool = False) -> float:
        if s:
            self.sink.append((str(s), self.width(s, size, weight, mono=mono, code=code, rounded=rounded), maxw))
        return super().text(s, x, baseline_y, size, weight, role, mono=mono, right=right, center=center,
                            maxw=maxw, code=code, kern=kern, rounded=rounded)


def _cell_lines(block: Any) -> list[str]:
    """The strings *block* draws; each must fit the width it is drawn in, by the pen's own
    measure: a wider one is cut by the pen, which is a word dropped unseen."""
    from AppKit import NSImage

    sink: list[tuple[str, float, float | None]] = []
    img = NSImage.alloc().initWithSize_((card_base.W, max(1.0, block.height)))
    img.lockFocus()
    try:
        block.paint(_Measured(sink), card_base.W, block.height)
    finally:
        img.unlockFocus()
    for s, width, maxw in sink:
        assert maxw is not None and width <= maxw + 0.5, (block.key, s, width, maxw)
    return [s for s, _w, _m in sink]


def _whole_at_spaces(lines: list[str], text_s: str) -> None:
    """*lines* are *text_s* broken at spaces only: nothing dropped, no number parted from its unit."""
    assert " ".join(lines) == " ".join(text_s.split()), (lines, text_s)
    for a, b in zip(lines, lines[1:]):
        assert not (a[-1:].isdigit() and b.split()[0] in ("GB", "MB", "KB", "TB", "B")), (a, b)


def _native_row_fits(names: str, figure: str) -> None:
    """A submenu row ``(names, figure)`` in its real cell (``app.WORKTREE_ROW_TITLE_W``): the
    title fits by the menu's own measure, and the figure is whole at its end."""
    from cc_usage_widget import app as app_mod

    title = app_mod._capacity_pair_title("", names, figure, app_mod.WORKTREE_ROW_TITLE_W)
    assert card_base.fit_menu_title(title, app_mod.WORKTREE_ROW_TITLE_W) == title, title
    if figure:
        assert title.endswith("  " + figure), (title, figure)
    else:
        assert title == names, (title, names)


def _longest_mcp(*, tied: bool) -> Any:
    """The MCP cost of 99 sessions, each running one server of a 40-character label that holds
    99.9 GB in all and was called 9,999 times since yesterday (``tied``: every session has its id, so the
    figure says in how many it was called; else the calls)."""
    from cc_usage_widget import mcp

    loads = tuple(SimpleNamespace(pid=1000 + i, kids=((LABEL40, int(99.9 * GIB / 99), 1.0, False),))
                  for i in range(99))
    cap = SimpleNamespace(ok=True, sessions=loads)
    ids = tuple(SimpleNamespace(pid=1000 + i, session_id=f"sid-{i}") for i in range(99 if tied else 98))
    calls = {f"sid-{i}": {"orbit-7c-knowledge-graph": 101} for i in range(99)}
    return mcp.build(cap, ids, calls, now=NOW)


def test_every_wave7_line_fits_its_real_cell_or_wraps_at_a_space() -> None:
    """In wave 5 a word two characters too wide was dropped from its row unseen. Each line wave
    7 draws, made by its own model from realistic large values (99 sessions, 99.9 GB, 9,999
    calls, 128 cores, a 24-letter core name, a 40-character place), measured with the widget's
    own measure in the cell it is drawn in."""
    from cc_usage_widget import app as app_mod
    from cc_usage_widget import codex_sessions, containers, tuning

    for tied in (True, False):
        cost = _longest_mcp(tied=tied)
        assert cost.sentence == "MCP servers: 99 in 99 sessions hold 99.9 GB", cost.sentence
        page = _memory(_mem_snap(mcp=cost))
        line = mw._key(page, "mac-mem-mcp")
        _whole_at_spaces(_cell_lines(line), cost.sentence)
        for names, figure, _tip, _act in _sub(line):  # the MCP kind rows, names then figure
            # The two-day words (Y8 of the wave 7 fix round), at their longest; the grouped
            # spelling of the count is one character wider, and fits too (Y18).
            assert figure.endswith("called in 99 since yesterday" if tied else "9999 calls since yesterday"), figure
            _native_row_fits(names, figure)
            if not tied:
                _native_row_fits(names, figure.replace("9999 calls", "9,999 calls"))
    days = tuple(tuning.TuningDay(f"2026-11-{d:02d}", passes=8640, workers_most=128, workers_bytes=int(99.9 * GIB),
                                  typecheck_runs=9999, typecheck_overlaps=9999, queue_passes=8640,
                                  bypass_passes=8640, bypass_most=128) for d in range(1, 31))
    report = tuning.report(days)
    assert len(report.findings) == 3, report.findings
    page = _memory(_mem_snap(tuning=report))
    for i, (_key, text_s, _tip) in enumerate(report.findings):
        _whole_at_spaces(_cell_lines(mw._key(page, f"mac-mem-tuning-{i}")), text_s)
    # The container row's submenu: a 40-character name with its sizes, and the advice.
    out = "".join(f'"{PLACE40}-{i}"\t99.9GiB / 99.9GiB\n' for i in range(2))
    read = containers.read(lambda _argv, _t: out, vm_bytes=int(999.9 * GIB), docker="/opt/example/docker", now=NOW)
    assert read.ok and read.advice, read
    for left, right, _tip, _act in _sub(_vm_row(_memory(_mem_snap(containers=read), _Rec().actions()))):
        _native_row_fits(left, right)
    # A Codex session row in the vendor line's submenu.
    _text, _tip, names, figure = codex_sessions._words(PLACE40, "pat-orbit-7c-team-account", False,
                                                       "019aec3b-7d21", int(99.9 * GIB), 99 * 86400.0)
    vend = mw._key(mw._page(nv._snap(vendors=(_codex_rows((replace(ROW_A, names=names, figure=figure),)),)),
                            "sessions"), "belkins-mac-vendor-0")
    assert _sub(vend)[0][:2] == (names, figure), _sub(vend)
    _native_row_fits(names, figure)
    # A session under a minute old reads <1 min (X17): the row builder and the cell take the text
    # unchanged, the angle bracket included (Y18 of the wave 7 fix round).
    _text, _tip, names, young = codex_sessions._words(PLACE40, "pat-orbit-7c-team-account", False,
                                                      "019aec3b-7d21", int(99.9 * GIB), 30.0)
    assert young.endswith("<1 min"), young
    vend = mw._key(mw._page(nv._snap(vendors=(_codex_rows((replace(ROW_A, names=names, figure=young),)),)),
                            "sessions"), "belkins-mac-vendor-0")
    assert _sub(vend)[0][:2] == (names, young), _sub(vend)
    _native_row_fits(names, young)
    # The CPU row with three loads on 128 cores: its native cell continues on a second line,
    # whole; the kinds, with a 24-letter name, are in its tooltip.
    machine = _M(base._machine(load1=128.0, load5=127.5, ncpu=128, cpu_busy_pct=100.0), load15=126.25,
                 core_kinds=((CORE24, 64), ("Performance", 64)))
    cpu = next(r for r in themes.capacity_view(base._cap(machine=machine)).rows if r.left == "CPU")
    assert cpu.right == "100% busy · load 128.0 / 127.5 / 126.2 on 128 cores", cpu.right
    assert f"64 {CORE24} and 64 Performance cores" in cpu.tip, cpu.tip
    titles = [" ".join(str(it.title).split()) for it in app_mod._capacity_row_items(cpu, "  ")]
    # The break is at the last separator that leaves two lines that fit: the figure whole.
    assert titles == ["CPU 100% busy", "load 128.0 / 127.5 / 126.2 on 128 cores"], titles
    for t in app_mod._capacity_row_items(cpu, "  "):
        assert card_base.fit_menu_title(str(t.title)) == str(t.title), t.title


# ---------------------------------------------------------------------------
# runner
# ---------------------------------------------------------------------------


def _tests() -> list[tuple[str, Any]]:
    items = [(name, obj) for name, obj in globals().items() if name.startswith("test_") and callable(obj)]
    return sorted(items, key=lambda pair: pair[1].__code__.co_firstlineno)


def _uncollected_tests(collected: list[tuple[str, Any]]) -> list[str]:
    """Test names in the SOURCE that never reached ``globals()``."""
    try:
        source = Path(__file__).read_text(encoding="utf-8")
    except OSError:  # pragma: no cover - the file is right there
        return []
    declared = re.findall(r"^def (test_\w+)", source, re.MULTILINE)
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
    total = len(tests)
    print(f"\n{total - len(failures)} passed, {len(failures)} failed, out of {total}")
    if failures:
        print("failed: " + ", ".join(failures))
    orphans = _uncollected_tests(tests)
    if orphans:
        print(
            f"ERROR: {len(orphans)} test(s) are defined in this file but were never "
            f"collected — they sit below the `if __name__` guard: " + ", ".join(orphans)
        )
    return 1 if (failures or orphans) else 0


if __name__ == "__main__":
    raise SystemExit(main())
