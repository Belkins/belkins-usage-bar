"""Capacity in the menu (SPEC-CAPACITY phase 0, 3.1 and 4.13): the Mac section.

Every layout draws the same text model (``themes.capacity_view``) from
``UiSnapshot.capacity`` alone. What these tests hold, and why each matters:

* absent data is an absent section: Capacity off must not leave an empty
  heading, a stray tail row or a Hub strip;
* every layout shows the section and its key figures, in the order of SPEC
  3.1 (headline, machine, sessions, tools, other apps, runaways, the panel);
* a failed pass (``ok=False``) draws its notes and NO figure: a zero or a
  "calm" there would tell the user the Mac is fine when nobody knows;
* a name reaches a row only as the snapshot gives it: the menu reads no
  process, so an argv or a folder can never leak through it;
* a very long name cannot widen the menu past the fixed-width cards;
* the Belkins Hub stays inside its 760 pt budget with the strip on;
* the default title is byte-for-byte unchanged by a snapshot of any state;
* text is coloured with text roles, never with a bar fill;
* Open Activity Monitor honours ``CC_USAGE_WIDGET_NO_REVEAL``.

Fixtures are literals: synthetic names (orbit-7c, pat-notes), no live process.

Run standalone:
    CC_USAGE_WIDGET_NO_REVEAL=1 ~/.local/share/uv/tools/claude-swap/bin/python tests/test_capacity_ui.py
"""

from __future__ import annotations

import builtins
import os
import re
import subprocess
import sys
import tempfile
import traceback
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any, Iterator, Sequence

os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from cc_usage_widget import app as app_mod  # noqa: E402
from cc_usage_widget import belkins_game  # noqa: E402
from cc_usage_widget import capacity  # noqa: E402
from cc_usage_widget import card_base  # noqa: E402
from cc_usage_widget import procs  # noqa: E402
from cc_usage_widget import themes  # noqa: E402
from cc_usage_widget.app import UiSnapshot  # noqa: E402
from cc_usage_widget.capacity import (  # noqa: E402
    CapacitySnapshot,
    Machine,
    ProcLine,
    Runaway,
    SessionLoad,
    ToolGroup,
)
from cc_usage_widget.contracts import SETTINGS_DEFAULTS, normalize_settings  # noqa: E402
from cc_usage_widget.themes import belkins as belkins_theme  # noqa: E402

GIB = 1024**3
MIB = 1024**2
NOW = 1_795_000_000.0
CANARY = "ZQ9-canary"

# ---------------------------------------------------------------------------
# fixtures
# ---------------------------------------------------------------------------


def _machine(**over: Any) -> Machine:
    base = Machine(
        ram_total=16 * GIB,
        wanted=12 * GIB,
        available=6 * GIB,
        swap_used=2 * GIB,
        swap_total=3 * GIB,
        pressure="warning",
        cpu_busy_pct=42.0,
        load1=6.1,
        load5=5.0,
        ncpu=8,
        thermal="nominal",
        disk_free=120 * GIB,
        disk_total=460 * GIB,
    )
    return replace(base, **over)


def _cap(**over: Any) -> CapacitySnapshot:
    vitest = ProcLine(pid=102, start_us=2, label="node vitest", footprint=1 * GIB, cpu_pct=95.0, owner="orbit-7c")
    base = CapacitySnapshot(
        sampled_at=NOW,
        ok=True,
        machine=_machine(),
        headroom=4,
        per_session=550 * MIB,
        state=capacity.STATE_CALM,
        states=(),
        reason="2.0 GB already in swap",
        sessions=(
            SessionLoad(pid=101, start_us=1, name="orbit-7c", status="busy", footprint=2 * GIB, procs=4,
                        cpu_pct=35.0, children=(vitest,)),
            SessionLoad(pid=201, start_us=3, name="pat-notes", status="idle", footprint=700 * MIB),
        ),
        tools=(
            ToolGroup(key="cursor", label="Cursor", procs=6, footprint=int(1.5 * GIB)),
            ToolGroup(key="local_models", label="Local models", procs=1, footprint=900 * MIB),
        ),
        other_apps=(
            ToolGroup(key="app:Browser", label="Browser", kind=capacity.KIND_APP, procs=30,
                      footprint=int(3.4 * GIB)),
        ),
        top_cpu=(vitest,),
        runaways=(
            Runaway(pid=102, start_us=2, label="node vitest", owner="orbit-7c", rule=capacity.RULE_FAST,
                    footprint=4 * GIB, growth_mb_min=900.0),
        ),
        self_footprint=180 * MIB,
    )
    return replace(base, **over)


def _critical() -> CapacitySnapshot:
    return _cap(state=capacity.STATE_CRITICAL, states=(capacity.STATE_CRITICAL, capacity.STATE_FEW_LEFT),
                headroom=0, machine=_machine(pressure="critical"))


def _failed() -> CapacitySnapshot:
    """A failed pass that still carries old figures: none of them may be drawn."""
    return _cap(ok=False, notes=("the process table could not be read",))


def _snapshot(cap: CapacitySnapshot | None, **settings: Any) -> UiSnapshot:
    s = normalize_settings({**SETTINGS_DEFAULTS, **settings})
    return UiSnapshot(settings=s, capacity=cap)


# Every figure the calm fixture must show, as each layout prints it.
KEY_FIGURES = (
    "+4 · calm · 2.0 GB already in swap",
    "12.0 of 16.0 GB wanted",
    "2.0 GB in use of 3.0 GB",
    "warning",
    "42% busy · load 6.1 on 8 cores",
    "nominal",
    "120.0 GB free of 460.0 GB",
    "orbit-7c",
    "busy · 2.0 GB",
    "Cursor",
    "1.5 GB",
    "Browser",
    "3.4 GB",
    "orbit-7c · grew fast",
    "This panel",
    "180 MB",
)

# What a card layout (Apple, Dense, Cards) draws while the fixture's runaway is there: the
# figure and the state, the state's sentence, the alarm. Everything else in KEY_FIGURES is
# one row lower, in the tail's "Mac" submenu.
CARD_FIGURES = ("+4 · runaway", "2.0 GB already in swap", "Runaways", "node vitest", "orbit-7c · grew fast")
CARD_LEAVES_OUT = ("pat-notes", "Cursor", "Browser", "Disk", "Heat", "Memory", "Swap", "This panel",
                   "Sessions by footprint")

# A figure as a person reads one: a size, a share, a headroom token, a load.
_FIGURE = re.compile(r"\d+(\.\d+)? ?(GB|MB)|\d+%|\+\d|\bload \d")

# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


@contextmanager
def _app() -> Iterator[Any]:
    app = app_mod.CCUsageWidgetApp()
    try:
        yield app
    finally:
        app._running = False
        app._worker.stop(timeout=2.0)


def _titles(items: Any) -> list[str]:
    """Every title in *items*, submenus included, depth first."""
    out: list[str] = []
    for item in items:
        if item is None or not hasattr(item, "title"):
            continue
        out.append(str(item.title))
        try:
            children = list(item.values())
        except Exception:
            children = []
        out += _titles(children)
    return out


class _Rec(card_base.Pen):
    """A real Pen that records every string it draws: text, role, extent."""

    def __init__(self, sink: list[dict[str, Any]]) -> None:
        super().__init__()
        self.sink = sink

    def text(self, s: str, x: float, baseline_y: float, size: float, weight: Any = "regular",
             role: Any = "label", *, mono: bool = False, right: bool = False, center: bool = False,
             maxw: float | None = None, code: bool = False, kern: float | None = None,
             rounded: bool = False) -> float:
        w = super().text(s, x, baseline_y, size, weight, role, mono=mono, right=right, center=center,
                         maxw=maxw, code=code, kern=kern, rounded=rounded)
        if s:
            x0 = x - w if right else (x - w / 2 if center else x)
            self.sink.append({"text": str(s), "role": role, "x0": x0, "x1": x0 + w})
        return w

    def pill(self, text: str, x: float, baseline_y: float, size: float = 10.0, *, role: Any = "accent_tag",
             bg: Any = "accent_pill", weight: Any = "semibold") -> float:
        w = super().pill(text, x, baseline_y, size, role=role, bg=bg, weight=weight)
        if text:
            self.sink.append({"text": str(text), "role": role, "x0": x, "x1": x + w})
        return w


def _paint(blocks: list[Any]) -> list[dict[str, Any]]:
    """Paint *blocks* into a real offscreen context; every string they draw."""
    from AppKit import NSImage

    sink: list[dict[str, Any]] = []
    for block in blocks:
        img = NSImage.alloc().initWithSize_((card_base.W, max(1.0, block.height)))
        img.lockFocus()
        try:
            block.paint(_Rec(sink), card_base.W, block.height)
        finally:
            img.unlockFocus()
    return sink


def _cap_blocks(theme: str, snap: UiSnapshot) -> list[Any]:
    blocks = themes.build_blocks(theme, snap, NOW, themes.ThemeActions())
    return [b for b in blocks if "capacity" in (b.key or "")]


@contextmanager
def _belkins_sandbox() -> Iterator[None]:
    with tempfile.TemporaryDirectory() as td:
        orig_path = belkins_game._shop_save_path
        orig_tab = belkins_theme.get_active_tab()
        try:
            belkins_game._shop_save_path = lambda: Path(td) / "belkins_shop.json"
            belkins_theme._LIVE_SETTINGS.clear()
            belkins_theme.set_active_tab("party")
            yield
        finally:
            belkins_theme.set_active_tab(orig_tab)
            belkins_theme._LIVE_SETTINGS.clear()
            belkins_game._shop_save_path = orig_path


def _strip(snap: UiSnapshot) -> Any:
    return belkins_theme._hub_capacity_strip_block(snap, themes.ThemeActions())


def _layout_text(app: Any, theme: str, snap: UiSnapshot) -> list[str]:
    """Everything the Mac section of *theme* puts in front of a person."""
    if theme == "glance":
        sections = dict(app._glance_sections(snap))
        return _titles(sections.get("capacity", []))
    if theme == "classic":
        return _titles(app._capacity_items(snap)) if any(
            t.startswith("Mac  ") for t in _titles(app._rebuild_classic(snap))) else []
    if theme == "belkins":
        block = _strip(snap)
        if block is None:
            return []
        return [d["text"] for d in _paint([block])] + (block.tooltip or "").split("\n")
    if theme == "tail":
        rows = [r for r in themes.tail_rows(replace(snap, settings={**snap.settings, "menu_theme": "apple"}))
                if r and r["id"] == "capacity"]
        if not rows:
            return []
        return _titles([app._card_tail_item(snap, rows[0])])
    return [d["text"] for d in _paint(_cap_blocks(theme, snap))]


# ---------------------------------------------------------------------------
# absent data, absent section
# ---------------------------------------------------------------------------


def test_no_section_anywhere_when_capacity_is_none() -> None:
    """Capacity off (or not yet sampled) leaves no heading, tail row or strip:
    an empty "Mac" section would read as a machine with nothing on it."""
    snap = _snapshot(None)
    assert themes.capacity_view(None) is None
    with _app() as app:
        assert "capacity" not in [name for name, _ in app._glance_sections(snap)]
        assert app._capacity_items(snap) == []
        assert not any(t.startswith("Mac") for t in _titles(app._rebuild_classic(snap)))
    for theme in ("apple", "dense", "cards"):
        tsnap = replace(snap, settings={**snap.settings, "menu_theme": theme})
        assert _cap_blocks(theme, tsnap) == [], theme
        assert not any(r and r["id"] == "capacity" for r in themes.tail_rows(tsnap)), theme
    assert _strip(snap) is None
    with _belkins_sandbox():
        blocks = belkins_theme.build(snap, NOW, themes.ThemeActions())
        assert not any("cap-strip" in (b.key or "") for b in blocks)


# ---------------------------------------------------------------------------
# every layout shows the section
# ---------------------------------------------------------------------------


def test_every_layout_shows_the_section_and_its_key_figures() -> None:
    """The point of the feature: on every theme a person sees how full the Mac
    is and who holds it, with the same figures printed the same way."""
    snap = _snapshot(_cap())
    with _app() as app:
        for theme in ("glance", "classic", "tail"):
            tsnap = replace(snap, settings={**snap.settings, "menu_theme": theme})
            joined = "\n".join(_layout_text(app, theme, tsnap))
            missing = [fig for fig in KEY_FIGURES if fig not in joined]
            assert not missing, (theme, missing, joined)
        # A card layout draws the short form; its tail (checked just above) carries the rest.
        for theme in ("apple", "dense", "cards"):
            tsnap = replace(snap, settings={**snap.settings, "menu_theme": theme})
            drawn = _layout_text(app, theme, tsnap)
            joined = "\n".join(drawn)
            missing = [fig for fig in CARD_FIGURES if fig not in joined]
            assert not missing, (theme, missing, joined)
            again = [word for word in CARD_LEAVES_OUT if word in joined]
            assert not again, f"{theme} drew the long list in its card again: {again}"
            assert "+4 · runaway" in drawn, f"{theme}: the header must be the short form, whole: {drawn}"
            assert "+4 · calm" not in drawn, f"{theme}: the header says calm beside a runaway"
        # The tail submenu is the detail: the busiest processes with their owner.
        tail = "\n".join(_layout_text(app, "tail", snap))
        assert "node vitest  95% CPU · orbit-7c" in tail, tail
        assert "Open Activity Monitor" in tail, tail
    # Belkins carries the headline and the ONE largest holder on the strip itself (a figure is
    # never cut mid-number); every other figure rides in its tooltip.
    with _belkins_sandbox():
        quiet_block = _strip(_snapshot(_cap(runaways=())))
        quiet = [d["text"] for d in _paint([quiet_block])]
        assert any(t == "Mac · 4 slots · Browser 3.4 GB" for t in quiet), quiet
        assert not any("orbit-7c 2.0 GB" in t for t in quiet), quiet
        assert "orbit-7c" in (quiet_block.tooltip or ""), quiet_block.tooltip
        assert "calm" in quiet, quiet
        # With the fixture's runaway the alarm takes the holders' place, on the strip itself.
        block = _strip(snap)
        drawn = [d["text"] for d in _paint([block])]
        assert any(t.startswith("Mac · 4 slots · node vitest · grew fast") for t in drawn), drawn
        assert "runaway" in drawn and "calm" not in drawn, drawn
        tip = block.tooltip
        for fig in ("Memory: 12.0 of 16.0 GB wanted", "Cursor: 1.5 GB", "node vitest: orbit-7c · grew fast",
                    "This panel: 180 MB", "pat-notes: idle · 700 MB"):
            assert fig in tip, (fig, tip)


def test_the_native_machine_rows_say_the_swap_growth_and_the_compressor_once() -> None:
    """The swap's growth over ten minutes and the compressor's size (SPEC-CAPACITY 18.1) come
    from the one shared view. A second copy in the native menus drew the growth twice on the
    Swap line and two Compressor lines; a Mac with neither figure read draws neither."""
    grown = _snapshot(_cap(machine=_machine(swap_growth_10min=2 * GIB, compressor_occupied=3 * GIB // 2,
                                            compressor_stored=4 * GIB)))
    calm = _snapshot(_cap(machine=_machine(swap_growth_10min=0, compressor_occupied=0, compressor_stored=0)))
    with _app() as app:
        for detail in (False, True):
            titles = _titles(app._capacity_items(grown, detail=detail))
            text = " ".join(" ".join(t.split()) for t in titles)
            assert len([t for t in titles if t.strip().startswith("Swap")]) == 1, (detail, titles)
            assert len([t for t in titles if t.strip().startswith("Compressor")]) == 1, (detail, titles)
            # A native title holds about 270 pt: the longer Swap line continues on a second
            # line, whole. Its tail cut read ``2.0 GB in use of 3.0 GB · 2.0 GB…``.
            assert text.count("2.0 GB in use of 3.0 GB") == 1 and text.count("2.0 GB more in 10 min") == 1, text
            assert text.count("1.5 GB of RAM holding 4.0 GB") == 1, text
            start = next(i for i, t in enumerate(titles) if t.strip().startswith("Memory"))
            end = next(i for i, t in enumerate(titles) if t.strip().startswith("Pressure"))
            assert not [t for t in titles[start:end + 1] if t.endswith("…")], titles[start:end + 1]
            quiet = _titles(app._capacity_items(calm, detail=detail))
            assert not [t for t in quiet if "more in 10 min" in t or t.strip().startswith("Compressor")], quiet
            assert len([t for t in quiet if t.strip().startswith("Swap")]) == 1, quiet
        # Figures as a loaded Mac has them: each row breaks where its words allow, the label
        # whole (never ``Compre…``) and never a number on one line with its unit on the next.
        big = _snapshot(_cap(machine=_machine(swap_used=11 * GIB + GIB // 5, swap_total=12 * GIB,
                                              swap_growth_10min=int(1.4 * GIB),
                                              compressor_occupied=int(11.5 * GIB), compressor_stored=34 * GIB)))
        wide = [" ".join(t.split()) for t in _titles(app._capacity_items(big, detail=True))]
        i = wide.index("Swap 11.2 GB in use of 12.0 GB")
        assert wide[i + 1] == "1.4 GB more in 10 min", wide[i:i + 2]
        j = next(k for k, t in enumerate(wide) if t.startswith("Compressor"))
        assert wide[j:j + 2] == ["Compressor 11.5 GB of RAM holding", "34.0 GB"], wide[j:j + 2]
        # SPEC-CAPACITY 19.5 as joined: three loads on 18 cores break after the separator, whole;
        # the kinds of core are in the tooltip in the Mac's own names, never a word of ours.
        loaded = _snapshot(_cap(machine=_machine(load1=6.1, load5=7.0, load15=8.0, ncpu=18,
                                                 core_kinds=(("Super", 6), ("Performance", 12)))))
        cpu_items = [it for it in app._capacity_items(loaded, detail=True)
                     if "load 6.1" in str(it._menuitem.toolTip() or "")]
        cpu = [" ".join(t.split()) for t in _titles(cpu_items)]
        assert cpu == ["CPU 42% busy", "load 6.1 / 7.0 / 8.0 on 18 cores"], cpu
        tip = str(cpu_items[0]._menuitem.toolTip())
        assert "6 Super and 12 Performance cores" in tip and "efficiency" not in tip.lower(), tip


def test_sections_keep_the_spec_order() -> None:
    """SPEC 3.1: headline, machine, sessions, tools, other apps, runaways, the
    panel. A reader scans top-down from "how full" to "who"."""
    snap = _snapshot(_cap())
    order = ["+4 · calm", "Memory", "Swap", "Pressure", "CPU", "Heat", "Disk", "orbit-7c", "Cursor",
             "Browser", "Runaways", "This panel"]
    # The short form keeps the same direction: the state, how full, how many, who, what is wrong.
    card_order = ["+4 · runaway", "2.0 GB already in swap", "Runaways", "grew fast"]
    with _app() as app:
        for theme, want in (("tail", order), ("glance", order), ("apple", card_order), ("dense", card_order),
                            ("cards", card_order)):
            text = _layout_text(app, theme, replace(snap, settings={**snap.settings, "menu_theme": theme}))
            idx = [next((i for i, t in enumerate(text) if word in t), -1) for word in want]
            assert -1 not in idx and idx == sorted(idx), (theme, list(zip(want, idx)), text)


def test_a_card_layout_is_one_tail_row_on_a_calm_mac_and_a_short_block_on_an_alarm() -> None:
    """Height is why. With their nine tail rows the Apple and Cards menus are 843 and 865 pt on
    the rich fixture before any Mac block, and a 14-inch screen leaves a menu about 940 pt:
    listing everything (about 500 pt on a working Mac), or even a seven-row summary, turned the
    menu into a scrolling list. So on a calm Mac a card layout draws NO block and its tail
    carries one row, ``Mac  +4 · calm``, with the whole list in its submenu. When something
    needs a person the layout also draws a block of at most 130 pt: the figure and the state in
    the header, the state's sentence whole (a header cut it mid-word) on at most two lines of
    48 characters, and the alarms. Never the lists."""
    calm = _snapshot(_cap(runaways=()))
    assert themes.capacity_view(calm.capacity).card_rows() == ()
    for theme in ("apple", "dense", "cards"):
        tsnap = replace(calm, settings={**calm.settings, "menu_theme": theme})
        assert _cap_blocks(theme, tsnap) == [], f"{theme} draws a Mac block on a calm Mac"
        row = [r for r in themes.tail_rows(tsnap) if r and r["id"] == "capacity"]
        assert len(row) == 1 and row[0]["detail"] == "+4 · calm" and row[0]["submenu"], row

    reason = "Memory pressure has read warning with room for 2 more sessions of about 500 MB; 18.1 GB in swap."
    busy = _cap(
        state=capacity.STATE_SWAPPING,
        states=(capacity.STATE_SWAPPING, capacity.STATE_FEW_LEFT),
        headroom=2,
        reason=reason,
        machine=_machine(pressure="warning", thermal="heavy"),
        sessions=tuple(SessionLoad(pid=300 + i, start_us=i, name=f"orbit-{i}", status="idle",
                                   footprint=(20 - i) * 30 * MIB) for i in range(11)),
        tools=tuple(ToolGroup(key=f"tool{i}", label=f"Tool {i}", footprint=(4 - i) * GIB) for i in range(4)),
        other_apps=tuple(ToolGroup(key=f"app:A{i}", label=f"App{i}", kind=capacity.KIND_APP,
                                   footprint=(9 - i) * GIB) for i in range(3)),
    )
    view = themes.capacity_view(busy)
    lines = [row.left for row in view.card_rows() if row.group == "reason"]
    assert len(lines) == 2 and all(len(line) <= 48 for line in lines), lines
    assert " ".join(lines) == reason, "the sentence lost words on its way to the card"
    assert [row.group for row in view.card_rows()] == ["reason", "reason", "runaways"], view.card_rows()
    # A longer sentence than the engine writes still takes two lines, and says it was cut.
    long_lines = [r.left for r in themes.capacity_view(_cap(reason="word " * 40)).card_rows() if r.group == "reason"]
    assert len(long_lines) == 2 and long_lines[1].endswith("…") and all(len(x) <= 48 for x in long_lines), long_lines
    for theme in ("apple", "dense", "cards"):
        blocks = _cap_blocks(theme, _snapshot(busy, menu_theme=theme))
        height = sum(b.height for b in blocks)
        assert 0 < height <= 130.0, f"{theme}: the Mac block is {height:.0f} pt tall"
        drawn = [d["text"] for d in _paint(blocks)]
        assert "+2 · swapping" in drawn, (theme, drawn)
        assert lines[0] in drawn and lines[1] in drawn, (theme, drawn)
        assert not any(reason in text for text in drawn), f"{theme}: the whole sentence on one line is cut"
        assert "orbit-7c · grew fast" in drawn, (theme, drawn)
        assert not any(word in " ".join(drawn) for word in ("orbit-5", "Tool 0", "App0")), (theme, drawn)
        assert not any(text in ("Memory", "Swap", "CPU", "Disk") for text in drawn), (theme, drawn)

    # Each thing that needs a person brings the block by itself: a state, the panel's own cap, a stale reading.
    for name, cap in (
        ("a state", _cap(runaways=(), state=capacity.STATE_HEAT, states=(capacity.STATE_HEAT,))),
        ("the panel over its cap", _cap(runaways=(), self_over_cap=True)),
        ("a stale reading", _cap(runaways=(), stale=True)),
    ):
        assert themes.capacity_view(cap).card_rows(), f"{name} alone draws no block"
    over = [row.right for row in themes.capacity_view(_cap(runaways=(), self_over_cap=True)).card_rows()]
    assert "180 MB · over its cap" in over, over


def test_a_count_of_processes_is_spelled_as_a_word() -> None:
    """The first build's session and tool tooltips read "over 12 processs": the plural was
    made by adding an s to any word."""
    assert themes._plural(1, "process") == "1 process" and themes._plural(12, "process") == "12 processes"
    assert themes._plural(8, "core") == "8 cores" and themes._plural(2, "leftover") == "2 leftovers"
    assert themes._plural(1, "core") == "1 core"
    view = themes.capacity_view(_cap())
    texts = [view.tooltip] + [str(getattr(row, "tip", "") or "") for row in view.rows]
    assert any("processes" in text for text in texts), "the fixture no longer exercises a process count"
    assert not any("processs" in text for text in texts), texts


def test_sessions_fold_after_five_and_apps_after_three() -> None:
    """The five largest sessions by name then ``N more`` with their total; the
    three largest other apps. A sixth row would push the figures off screen."""
    loads = tuple(SessionLoad(pid=300 + i, start_us=i, name=f"orbit-{i}", status="idle",
                              footprint=(10 - i) * 100 * MIB) for i in range(7))
    apps = tuple(ToolGroup(key=f"app:A{i}", label=f"App{i}", kind=capacity.KIND_APP, footprint=(5 - i) * GIB)
                 for i in range(5))
    view = themes.capacity_view(_cap(sessions=loads, other_apps=apps))
    names = [row.left for row in view.group("sessions")]
    assert names == ["orbit-0", "orbit-1", "orbit-2", "orbit-3", "orbit-4", "2 more"], names
    assert view.group("sessions")[-1].right == "900 MB", view.group("sessions")[-1]
    assert [row.left for row in view.group("apps")] == ["App0", "App1", "App2"]
    # Sorted by footprint even when the snapshot is not.
    shuffled = themes.capacity_view(_cap(sessions=tuple(reversed(loads))))
    assert shuffled.group("sessions")[0].left == "orbit-0"


# ---------------------------------------------------------------------------
# honesty: a failed pass draws notes, never figures
# ---------------------------------------------------------------------------


def test_failed_pass_shows_its_note_and_no_figure_in_any_layout() -> None:
    """ok=False with stale figures still attached: every layout says why and
    draws no number, no zero and no "calm" (SPEC 3.3, fleet.py honesty rule)."""
    snap = _snapshot(_failed())
    with _app() as app:
        for theme in ("glance", "classic", "apple", "dense", "cards", "tail", "belkins"):
            text = _layout_text(app, theme, replace(snap, settings={**snap.settings, "menu_theme": theme}))
            joined = "\n".join(text)
            assert "the process table could not be read" in joined, (theme, text)
            assert "calm" not in joined, (theme, text)
            figures = [t for t in text if _FIGURE.search(t)]
            assert not figures, (theme, figures)
    rows = themes.tail_rows(replace(snap, settings={**snap.settings, "menu_theme": "dense"}))
    cap_row = next(r for r in rows if r and r["id"] == "capacity")
    assert cap_row["detail"] == "no reading", cap_row


def test_unread_figures_say_not_read_instead_of_zero() -> None:
    """A machine figure the pass could not read is a note, never a zero."""
    view = themes.capacity_view(_cap(machine=_machine(pressure="unknown", thermal="unknown", disk_total=0,
                                                      disk_free=0, cpu_busy_pct=None), self_footprint=0))
    rows = {row.left: row.right for row in view.rows}
    assert rows["Pressure"] == "not read" and rows["Heat"] == "not read" and rows["Disk"] == "not read", rows
    assert rows["CPU"] == "load 6.1 on 8 cores", rows  # no "0% busy" on the first pass
    assert rows["This panel"] == "not read", rows


# ---------------------------------------------------------------------------
# names only as given; no process is read
# ---------------------------------------------------------------------------


def test_names_reach_rows_only_as_the_snapshot_gives_them() -> None:
    """A session or tool name is shown exactly as the snapshot carries it, and
    nothing else with the canary appears: the menu adds no argv, folder or
    environment of its own (trap 2.9)."""
    given = (f"orbit-{CANARY}", f"Tool {CANARY}", f"node {CANARY}", f"owner-{CANARY}")
    cap = _cap(
        sessions=(SessionLoad(pid=101, start_us=1, name=given[0], status="busy", footprint=2 * GIB),),
        tools=(ToolGroup(key="cursor", label=given[1], footprint=GIB),),
        runaways=(Runaway(pid=9, start_us=9, label=given[2], owner=given[3], rule="stuck", footprint=3 * GIB),),
    )
    snap = _snapshot(cap)
    pattern = re.compile(r"[\w ./-]*" + re.escape(CANARY))
    with _app() as app:
        for theme in ("glance", "apple", "dense", "cards", "tail", "belkins"):
            text = _layout_text(app, theme, replace(snap, settings={**snap.settings, "menu_theme": theme}))
            found = {m.group(0).strip() for t in text for m in pattern.finditer(t)}
            assert found, (theme, text)
            stray = {f for f in found if not any(f.endswith(g) or g.endswith(f) for g in given)}
            assert not stray, (theme, stray)
            # A card layout's block names the alarm (its owner); every other layout lists the session too.
            must = given[3] if theme in ("apple", "dense", "cards") else given[0]
            assert must in "\n".join(text), (theme, text)


def test_builders_read_no_process_and_do_no_io() -> None:
    """Every capacity builder runs on the AppKit thread: it must be pure over
    the snapshot. Reading a process or a file there would stall the menu and
    could leak an argv; with every such door booby-trapped they still draw."""
    snap = _snapshot(_cap())

    def boom(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("capacity builder touched a process or a file")

    patched = [
        (builtins, "open"), (subprocess, "Popen"), (os, "getcwd"), (os, "listdir"), (os, "scandir"),
        (procs, "default_table"), (capacity, "default_table"),
        (procs.LibprocTable, "pids"), (procs.LibprocTable, "argv"), (procs.LibprocTable, "cwd"),
        (procs.LibprocTable, "path"), (procs.LibprocTable, "host"), (procs.LibprocTable, "info"),
    ]
    with _app() as app:
        saved = [(obj, name, getattr(obj, name)) for obj, name in patched]
        try:
            for obj, name, _orig in saved:
                setattr(obj, name, boom)
            view = themes.capacity_view(snap.capacity)
            assert view is not None and view.ok
            assert app._capacity_items(snap) and app._capacity_items(snap, detail=True)
            for theme in ("apple", "dense", "cards"):
                assert _cap_blocks(theme, snap), theme
            assert _strip(snap) is not None
        finally:
            for obj, name, orig in saved:
                setattr(obj, name, orig)


# ---------------------------------------------------------------------------
# width and keys
# ---------------------------------------------------------------------------


def _menu_width(text: str) -> float:
    from AppKit import NSAttributedString, NSFont, NSFontAttributeName

    font = NSFont.menuFontOfSize_(0)
    return float(NSAttributedString.alloc().initWithString_attributes_(text, {NSFontAttributeName: font})
                 .size().width)


def test_a_very_long_name_cannot_widen_the_menu() -> None:
    """A 200-character session name stays inside the 270 pt native title cap
    and inside the 360 pt cards; its size stays visible (the name is cut, not
    the figure)."""
    # Wide glyphs: 28 of them (the view's own name cap) still overflow a row
    # unless the layout bounds the text itself.
    long_name = "orbit-" + "W" * 200
    cap = _cap(
        sessions=(SessionLoad(pid=101, start_us=1, name=long_name, status="busy", footprint=2 * GIB),),
        other_apps=(ToolGroup(key="app:L", label="M" * 150, kind=capacity.KIND_APP, footprint=5 * GIB),),
        reason="r" * 300,
    )
    snap = _snapshot(cap)
    with _app() as app:
        for items in (app._capacity_items(snap), app._capacity_items(snap, detail=True)):
            titles = _titles(items)
            wide = [(t, _menu_width(t)) for t in titles if _menu_width(t) > card_base.MENU_TITLE_W + 0.5]
            assert not wide, wide
        detail = _titles(app._capacity_items(snap, detail=True))
        row = next(t for t in detail if t.startswith("  orbit-W"))
        assert row.endswith("busy · 2.0 GB"), row
    for theme in ("apple", "dense", "cards"):
        blocks = _cap_blocks(theme, replace(snap, settings={**snap.settings, "menu_theme": theme}))
        drawn = _paint(blocks)
        over = [d for d in drawn if d["x1"] > card_base.W - 10 or d["x0"] < 0]
        assert not over, (theme, over)
        assert any("grew fast" in d["text"] for d in drawn), (theme, [d["text"] for d in drawn])
        # Inside a row the name must stop before the figure: an overlap draws
        # the size on top of the name and neither can be read.
        for block in blocks:
            parts = _paint([block])
            clash = [(a["text"], b["text"]) for i, a in enumerate(parts) for b in parts[i + 1:]
                     if a["x0"] < b["x1"] - 0.5 and b["x0"] < a["x1"] - 0.5]
            assert not clash, (theme, block.key, clash)
    with _belkins_sandbox():
        drawn = _paint([_strip(snap)])
        assert all(d["x1"] <= card_base.W - 10 for d in drawn), drawn


def test_identical_rows_keep_unique_rumps_keys() -> None:
    """Two sessions that render the same line must both stay in the menu:
    rumps keys items by title and drops a duplicate silently."""
    twins = tuple(SessionLoad(pid=400 + i, start_us=i, name="twin", status="idle", footprint=GIB)
                  for i in range(2))
    snap = _snapshot(_cap(sessions=twins))
    with _app() as app:
        detail = app._capacity_items(snap, detail=True)
        titles = [str(i.title) for i in detail if i is not None]
        assert len(titles) == len(set(titles)), titles
        assert sum(1 for t in titles if t.replace(app_mod._ZWSP, "") == "  twin  idle · 1.0 GB") == 2, titles
        folded = next(i for i in app._capacity_items(snap) if str(i.title).startswith("  Sessions by footprint"))
        kids = [str(c.title) for c in folded.values()]
        assert len(kids) == 2 and len(set(kids)) == 2, kids


# ---------------------------------------------------------------------------
# colour
# ---------------------------------------------------------------------------


def test_text_takes_text_roles_by_severity_never_a_fill() -> None:
    """The header is tinted by the state's severity (crit -> crit_text), and an
    alarm on a calm Mac raises it to the warning tone: a process growing by
    gigabytes must not sit under a green dot and the word "calm". No capacity
    text is ever drawn in a bar fill (ok/warn/crit/good are fills: systemBlue
    text on a card reads as a link, a raw orange as noise)."""
    fills = {"ok", "warn", "crit", "good", "cards_warn_fill", "cards_crit_fill", "belkins_good_fill",
             "belkins_warn_fill", "belkins_crit_fill"}
    over_cap = _cap(runaways=(), self_over_cap=True)
    for state_snap, want, pill_word in (
        (_cap(runaways=()), "label", "calm"),
        (_cap(), "warn_text", "runaway"),
        (over_cap, "warn_text", "over cap"),
        (_critical(), "crit_text", "memory critical"),  # the state outranks the alarm's word and tone
        (_cap(state=capacity.STATE_SWAPPING), "warn_text", "swapping"),
    ):
        view = themes.capacity_view(state_snap)
        for theme in ("apple", "dense", "cards"):
            snap = _snapshot(state_snap, menu_theme=theme)
            drawn = _paint(_cap_blocks(theme, snap))
            bad = [d for d in drawn if d["role"] in fills]
            assert not bad, (theme, bad)
            if pill_word == "calm":
                assert not drawn, f"{theme} draws a block on a calm Mac"
                continue
            head = [d for d in drawn if d["text"] == view.head]
            assert head and head[0]["role"] == want, (theme, head, want)
        with _belkins_sandbox():
            drawn = _paint([_strip(_snapshot(state_snap))])
            assert not [d for d in drawn if d["role"] in fills], drawn
            pill = [d for d in drawn if d["text"] == pill_word]
            assert pill and pill[0]["role"] == want, (pill_word, want, [(d["text"], d["role"]) for d in drawn])
    # The word a header shows never contradicts its tone: the alarm's word on a calm Mac, the
    # state's own word otherwise, and the tail row reads the same.
    assert themes.capacity_view(_cap(runaways=())).head == "+4 · calm"
    assert themes.capacity_view(_cap()).head == "+4 · runaway" and themes.capacity_view(_cap()).detail == "+4 · calm"
    assert themes.capacity_view(over_cap).head == "+4 · over cap"
    assert themes.capacity_view(_critical()).head == "mem! · memory critical"
    assert themes.capacity_view(_failed()).head == "no reading"
    tail = [r for r in themes.tail_rows(_snapshot(_cap(), menu_theme="apple")) if r and r["id"] == "capacity"]
    assert tail and tail[0]["detail"] == "+4 · runaway", tail
    # The severity itself stays the state's; only the tone is raised.
    assert themes.capacity_view(_cap()).severity == "ok" and themes.capacity_view(_cap()).tone == "warn"
    assert themes.capacity_view(over_cap).alert_line == "this panel is over its memory cap"
    two = _cap(runaways=tuple(Runaway(pid=i, start_us=i, label="node vitest", owner="orbit-7c", rule="stuck",
                                      footprint=3 * GIB) for i in (1, 2)))
    assert themes.capacity_view(two).alert_line == "node vitest · stuck at full CPU · +1 more"
    # A failed pass is neutral: it has no severity to show.
    assert themes.capacity_view(_failed()).severity == "" and themes.capacity_view(_failed()).tone == ""


# ---------------------------------------------------------------------------
# Belkins Hub budget and tabs
# ---------------------------------------------------------------------------


def test_hub_strip_fits_the_760pt_budget_in_every_hub_view() -> None:
    """The strip shows on all four Hub views, and Hub/luxury with Update Ready,
    the Reset Radar, the AGY strip AND the Mac strip stays <= 760 pt
    (tests/test_ui_excellence.py's gate). The Mac tab of SPEC-CAPACITY 13.5 is the eighth tab;
    the strip stays on the Hub and leads into it."""
    import test_ui_excellence as uix

    assert len(belkins_theme.TABS) == 5 and ("mac", "Mac") in belkins_theme.TABS, belkins_theme.TABS
    with _belkins_sandbox():
        for upd in (True, False):
            for view in ("luxury", "detailed", "bento", "cleanmymac"):
                snap = replace(uix._rich_snapshot(hub_view=view, with_update=upd, with_agy=True),
                               capacity=_critical())
                blocks = belkins_theme.build(snap, NOW, themes.ThemeActions())
                belkins_theme.set_active_tab("party")
                vis = [b for b in blocks if b.is_visible is None or b.is_visible()]
                keys = [b.key for b in vis]
                assert any(k.endswith("-cap-strip") for k in keys), (view, keys)
                if view == "luxury":
                    assert any("agy-strip" in k for k in keys) and any("radar" in k for k in keys), keys
                    height = sum(b.height for b in vis)
                    assert height <= 760.0, (upd, height)
                # The strip is a Hub thing: no other tab draws it.
                belkins_theme.set_active_tab("claude")
                assert not any((b.key or "").endswith("-cap-strip")
                               for b in blocks if b.is_visible is None or b.is_visible())
                belkins_theme.set_active_tab("party")


# ---------------------------------------------------------------------------
# the title
# ---------------------------------------------------------------------------


def test_default_title_is_unchanged_by_a_capacity_snapshot_of_any_state() -> None:
    """With the default settings the title must stay byte for byte what it is
    today (title_show_capacity is off; tests/test_regressions.py pins a quiet
    machine): a capacity snapshot of any state adds nothing to it."""
    import test_regressions as reg

    with _app() as app:
        for base in (reg._ux_quiet_claude_snapshot(), _snapshot(None)):
            want = app.render_title(base)
            want_tokens = app.title_tokens(base)
            for cap in (_cap(), _critical(), _failed(), _cap(state=capacity.STATE_HEAT)):
                snap = replace(base, capacity=cap)
                assert app.render_title(snap) == want, (cap.state, app.render_title(snap), want)
                assert app.title_tokens(snap) == want_tokens


# ---------------------------------------------------------------------------
# the control room's joined rows in the native menus (SPEC-CAPACITY 13.7)
# ---------------------------------------------------------------------------


SENTENCE = "Start another: tight, +3 by free memory but memory pressure is high"
# AppKit's measured breakpoint can differ between macOS releases. The contract is the
# two-line, whole-word sentence; it is not a particular font's choice of which space wins.


def _assert_sentence_lines(lines: Sequence[str], *, first_prefix: str, continuation_prefix: str) -> None:
    actual = tuple(str(line) for line in lines)
    assert len(actual) == 2, lines
    for line, prefix in zip(actual, (first_prefix, continuation_prefix)):
        assert line.startswith(prefix), lines
        assert not line[len(prefix):].startswith(" "), lines
    content = tuple(line[len(prefix):].strip() for line, prefix in zip(
        actual, (first_prefix, continuation_prefix)
    ))
    assert " ".join(content) == SENTENCE, lines


def _room() -> Any:
    """A room from literals: a waiting session with a spend row, one that reported no
    status and was not measured, and a helper session."""
    from cc_usage_widget import control

    orbit = control.SessionLine(pid=101, session_id="sid-orbit", name="orbit-7c", place="orbit-7c", slot=2,
                                account="main", status="waiting", state="waiting", state_since=NOW - 1000.0,
                                footprint=2 * GIB, cpu_pct=35.0, procs=4, usd=12.4, tokens=9000)
    notes = control.SessionLine(pid=201, session_id="sid-notes", name="pat-notes", place="pat-notes",
                                spend_note="none_yet")
    helper = control.SessionLine(pid=301, session_id="sid-helper", name="helper", helper=True,
                                 footprint=148 * MIB, spend_note="helper")
    return control.ControlRoom(
        built_at=NOW, sessions=(orbit, notes), helpers=(helper,),
        start=control.StartAnother("tight", 3, ("pressure_warning",), SENTENCE),
    )


# The rows as a person reads them: every cell is control.row_cells' (literals here).
ORBIT_ROW = "orbit-7c  #2 $12.40 2.0 GB waiting 15m+"
NOTES_ROW = "pat-notes  — — — —"
HELPERS = "1 helper session · 148 MB · spend not recorded"
HELPERS_LINES = ("1 helper session · 148 MB · spend not", "  recorded")


def _tooltip(item: Any) -> str:
    return str(item._menuitem.toolTip() or "")


def _walk(items: Any) -> list[Any]:
    out: list[Any] = []
    for item in items:
        if item is None or not hasattr(item, "title"):
            continue
        out.append(item)
        try:
            out += _walk(list(item.values()))
        except Exception:
            pass
    return out


def test_glance_and_the_tail_list_the_joined_rows_under_the_sentence() -> None:
    """Glance's Mac section opens (under its head) with the start-another sentence and
    lists the room's rows in a ``Sessions · 2`` submenu in place of Capacity's own; the
    tail's ``Mac`` submenu of the card layouts lists the same rows inline. Each row's
    tooltip is :func:`control.row_tip`; the helper is one line; no row offers a stop."""
    from cc_usage_widget import control

    room = _room()
    snap = replace(_snapshot(_cap()), control=room)
    with _app() as app:
        glance = dict(app._glance_sections(snap))["capacity"]
        titles = _titles(glance)
        _assert_sentence_lines(titles[1:3], first_prefix="  ", continuation_prefix="    ")
        assert _tooltip(dict((str(i.title), i) for i in glance)[titles[1]]) == SENTENCE
        assert "  Sessions · 2" in titles and not any("Sessions by footprint" in t for t in titles), titles
        assert ORBIT_ROW in titles and NOTES_ROW in titles and HELPERS_LINES[0] in titles, titles
        items = {str(i.title): i for i in _walk(glance)}
        assert _tooltip(items[ORBIT_ROW]) == control.row_tip(room.sessions[0], at=NOW), _tooltip(items[ORBIT_ROW])
        assert _tooltip(items[NOTES_ROW]) == control.row_tip(room.sessions[1], at=NOW)
        rows = [items[ORBIT_ROW], items[NOTES_ROW]]
        assert all(getattr(i, "callback", None) is None for i in rows), "a session row offers no action"
        assert not any("Stop" in t for t in titles), titles

        tail = _layout_text(app, "tail", snap)
        # tail[0] is the tail row itself, tail[1] the submenu's head, then the sentence.
        _assert_sentence_lines(tail[2:4], first_prefix="", continuation_prefix="  ")
        assert f"  {ORBIT_ROW}" in tail and f"  {NOTES_ROW}" in tail, tail
        assert "Sessions · 2" in tail and f"  {HELPERS_LINES[0]}" in tail, tail
        assert not any("Sessions by footprint" in t for t in tail), tail


def test_classic_session_items_are_the_joined_rows_and_keep_their_pin_choices() -> None:
    """Classic's sessions section: the heading, the sentence, then one row per session
    in the model's words (its pin choices kept under it), the helper folded into its
    line and never a row; with no room the section says the details could not be read."""
    from cc_usage_widget import control, fleet

    # The registry's order is not the model's: the waiting session must still come first.
    rows = (
        fleet.SessionRow(pid=201, cwd="/work/notes", name="pat-notes", status="", session_id="sid-notes"),
        fleet.SessionRow(pid=301, cwd="/work/helper", name="helper", status="busy", session_id="sid-helper",
                         entrypoint="sdk-cli"),
        fleet.SessionRow(pid=101, cwd="/work/orbit", name="orbit-7c", status="waiting", session_id="sid-orbit"),
    )
    room = _room()
    snap = replace(_snapshot(_cap()), sessions=rows, control=room)
    with _app() as app:
        items = app._session_items(snap)
        titles = [str(i.title) for i in items]
        _assert_sentence_lines(titles[1:3], first_prefix="  ", continuation_prefix="    ")
        assert f"  {ORBIT_ROW}" in titles and f"  {NOTES_ROW}" in titles, titles
        assert titles.index(f"  {ORBIT_ROW}") < titles.index(f"  {NOTES_ROW}"), "the model's order"
        assert f"  {HELPERS_LINES[0]}" in titles, titles
        # The helper is no row in any spelling: neither the registry's label nor the model's.
        assert not any(t.strip().startswith(("helper", "● helper")) for t in titles), titles
        orbit = next(i for i in items if str(i.title) == f"  {ORBIT_ROW}")
        assert _tooltip(orbit) == control.row_tip(room.sessions[0], at=NOW), _tooltip(orbit)
        assert any(str(c.title).startswith("Pin directory to") for c in orbit.values()), list(orbit.values())

        legacy = app._session_items(replace(snap, control=None))
        ltitles = [str(i.title) for i in legacy]
        assert "  ! Session details could not be read" in ltitles, ltitles
        assert not any(t.strip().startswith("Start another:") for t in ltitles), ltitles
        assert not any(t.strip() in (ORBIT_ROW, HELPERS_LINES[0]) for t in ltitles), ltitles


def test_the_sentence_takes_the_models_tone_in_the_native_menu() -> None:
    """Every surface colours the sentence with :func:`control.sentence_tone` (review C14):
    yes is good, tight warns, no is critical, and "by memory alone, tight" warns here as it
    does in the CLI (the menu drew it plain); no tone is the menu's plain text."""
    from cc_usage_widget import control

    def start(verdict: str, machine: str) -> Any:
        return control.ControlRoom(built_at=NOW, start=control.StartAnother(
            verdict, 3, (), f"Start another: {verdict} {machine}", machine=machine))

    roles: list[str] = []
    saved = app_mod._capacity_tint
    app_mod._capacity_tint = lambda _item, role: roles.append(role)  # type: ignore[assignment]
    try:
        for verdict, machine, want in (
            ("yes", "yes", "label"),
            ("tight", "tight", "warn_text"),
            ("no", "yes", "crit_text"),
            ("unknown", "tight", "warn_text"),
            ("unknown", "yes", "label"),
            ("unknown", "unknown", "label"),
        ):
            roles.clear()
            items = app_mod.CCUsageWidgetApp._control_sentence_items(None, start(verdict, machine), "  ")
            assert items and roles == [want] * len(items), (verdict, machine, roles)
        # The menu reads the model's tone, not a mapping of its own.
        real = control.sentence_tone
        control.sentence_tone = lambda _start: "crit"  # type: ignore[assignment]
        try:
            roles.clear()
            app_mod.CCUsageWidgetApp._control_sentence_items(None, start("yes", "yes"), "  ")
        finally:
            control.sentence_tone = real  # type: ignore[assignment]
        assert roles == ["crit_text"], roles
    finally:
        app_mod._capacity_tint = saved  # type: ignore[assignment]


def _wrap_word_by_word(text: str, pad: str) -> tuple[str, str]:
    """The break as it was first written: the longest run of whole words that fits, tried
    from the longest down. Slow (a fitting per cut point), and the reference for the fast one."""
    first, rest = text, ""
    if app_mod._capacity_title(f"{pad}{text}") != f"{pad}{text}":
        words = text.split(" ")
        for cut in range(len(words) - 1, 0, -1):
            head = " ".join(words[:cut])
            if app_mod._capacity_title(f"{pad}{head}") == f"{pad}{head}":
                first, rest = head, " ".join(words[cut:])
                break
    return first, rest


WRAP_TEXTS = (
    SENTENCE,
    HELPERS,
    "4 helper sessions · 585 MB · spend not recorded",
    "Start another: by memory alone, tight, room for 3 but the Mac is running hot · accounts not read",
    "Start another: no, 0 of 4 accounts have room · next 00:00",
    "Start another: yes, room for 12 · main 5h 42%",
    "Start another: unknown, machine reading is old · 2 of 3 accounts have room",
    "Start another: tight, room for 2 · studio is full, switch first (1 of 3 have room)",
    "spend not counted",
    "a i a i a i a i a i a i a i a i a i a i a i a i a i a i a i a i a i a i a i a i a i",
    "Supercalifragilisticexpialidociousandthensomemorewithoutanyspaceatall and then words",
)


def test_the_wrap_breaks_where_the_word_by_word_search_did_with_few_fittings() -> None:
    """The two-line wrap starts from the prefix one fitting of the whole line found and backs
    off to a space (review C17). It must break exactly where the slow search over every cut
    point broke, and the start-another sentence must cost at most 5 fittings (it cost 8, and
    a long one 16)."""
    for pad in ("", "  ", "    "):
        for text in WRAP_TEXTS:
            first, rest = _wrap_word_by_word(text, pad)
            want = [app_mod._capacity_title(f"{pad}{first}")] + ([app_mod._capacity_title(f"{pad}  {rest}")] if rest else [])
            got = [str(item.title) for item in app_mod._capacity_wrapped_items(text, pad)]
            assert got == want, (pad, text, got, want)
    calls = [0]
    real = card_base.fit_menu_title

    def counting(text: str, *a: Any, **k: Any) -> str:
        calls[0] += 1
        return real(text, *a, **k)

    card_base.fit_menu_title = counting  # type: ignore[assignment]
    try:
        for text in (SENTENCE, WRAP_TEXTS[3], HELPERS):
            calls[0] = 0
            app_mod._capacity_wrapped_items(text, "  ")
            assert calls[0] <= 5, (text, calls[0])
    finally:
        card_base.fit_menu_title = real  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# Open Activity Monitor
# ---------------------------------------------------------------------------


def test_open_activity_monitor_honours_no_reveal_on_every_route() -> None:
    """Under CC_USAGE_WIDGET_NO_REVEAL no route opens an app: the helper, the
    theme action (Belkins strip) and the native row. Without it the helper
    asks ``open`` for Activity Monitor by bundle id (stubbed here)."""
    calls: list[list[str]] = []

    class _Done:
        returncode = 0

    def fake_spawn(cmd: list[str], **_k: Any) -> Any:
        calls.append(list(cmd))
        return _Done()

    orig = app_mod.spawn_run
    app_mod.spawn_run = fake_spawn
    try:
        assert os.environ.get("CC_USAGE_WIDGET_NO_REVEAL")
        assert app_mod._open_activity_monitor() is False
        with _app() as app:
            snap = _snapshot(_cap(), menu_theme="apple")
            app._theme_actions(snap).open_activity_monitor()
            row = next(i for i in app._capacity_items(snap) if "Open Activity Monitor" in str(i.title))
            row.callback(row)
            strip = _strip(snap)
            assert strip.action is not None
        assert calls == [], calls
        saved = os.environ.pop("CC_USAGE_WIDGET_NO_REVEAL")
        try:
            assert app_mod._open_activity_monitor() is True
        finally:
            os.environ["CC_USAGE_WIDGET_NO_REVEAL"] = saved
        assert calls == [["open", "-b", "com.apple.ActivityMonitor"]], calls
    finally:
        app_mod.spawn_run = orig


def _tests() -> list[tuple[str, Any]]:
    items = [
        (name, obj)
        for name, obj in globals().items()
        if name.startswith("test_") and callable(obj)
    ]
    return sorted(items, key=lambda pair: pair[1].__code__.co_firstlineno)


def _uncollected_tests(found: list[tuple[str, Any]]) -> list[str]:
    source = Path(__file__).read_text(encoding="utf-8")
    declared = re.findall(r"^def (test_\w+)\(", source, flags=re.MULTILINE)
    names = {name for name, _ in found}
    return [name for name in declared if name not in names]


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
