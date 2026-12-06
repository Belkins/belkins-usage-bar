"""A string handed to Objective-C must not stay for the life of the process.

``cc_usage_widget/bridge.py`` says why this needs a test: PyObjC keeps a Python
``str`` for ever when the SAME object crosses to Objective-C a second time before
the autorelease pool drains, and a menu rebuild did that to about 245 strings in
the default layout: 150 KB a rebuild, about 25 MB an hour in a running panel.
What each test defends:

===  ====================================================================  =================================================================
 1   ``ns()`` gives an Objective-C string that may be handed over twice     :func:`test_ns_makes_a_string_that_can_be_handed_over_twice`
 2   a block's tooltip and label go with its menu item                      :func:`test_a_blocks_tooltip_and_label_do_not_outlive_its_menu_item`
 3   a text that was measured can then be a title and a tooltip             :func:`test_a_text_that_was_measured_can_be_a_title_and_a_tooltip`
 4   a section header does not keep its title                               :func:`test_a_section_header_does_not_keep_its_title`
 5   drawing a text does not keep it (measured, then drawn)                 :func:`test_drawing_a_text_does_not_keep_it`
 6   every layout: a rebuild leaves no strings behind                       :func:`test_rebuilding_the_menu_leaves_no_strings_behind`
===  ====================================================================  =================================================================

The probe is the string's own reference count: a proxy that was never released
holds one reference for ever, so a string that is still referenced after
everything built from it is gone has been leaked. :func:`_bridge_keeps` proves
the probe on the bare bridge first; if a later PyObjC stops leaking, every test
here still passes and that function says so.

No test here opens a window, runs the app or reads a process. Names are synthetic.

Run with pytest if it is available, or directly::

    PY=~/.local/share/uv/tools/claude-swap/bin/python
    $PY tests/test_bridge.py
"""

from __future__ import annotations

import gc
import itertools
import os
import re
import sys
import traceback
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")  # never open Finder from a test

import objc  # noqa: E402
from Foundation import NSMutableArray  # noqa: E402

from cc_usage_widget import app as app_mod  # noqa: E402
from cc_usage_widget import card_base, render  # noqa: E402
from cc_usage_widget.bridge import ns  # noqa: E402

_COUNTER = itertools.count(1)


def _fresh(tag: str) -> str:
    """A string no other code holds: unique, not interned, long enough not to be cached."""
    return f"{tag} {next(_COUNTER):06d} · " + "x" * 300


def _kept(use: Callable[..., Any], *texts: str) -> list[int]:
    """References *use* leaves on each of *texts* once everything it built is gone.

    ``use`` runs inside an autorelease pool, as one event of the app does; what it returns
    is dropped before the pool drains. 0 for a string is "nothing kept it".
    """
    before = _refs(texts)
    with objc.autorelease_pool():
        made = use(*texts)
        # What the app's own rebuild does with a menu it is done with: rumps records every item
        # it makes and never lets one go (app._retire_natives). Without this the items stay,
        # and their strings with them, by an ordinary Python reference that is no leak of ours.
        app_mod._retire_natives(app_mod._menu_natives(made if isinstance(made, (list, tuple)) else [made]))
        del made
    # The two text caches are bounded and hold their keys on purpose; they are not the subject.
    card_base._WIDTH_CACHE.clear()
    card_base._FIT_CACHE.clear()
    gc.collect()
    return [now - was for now, was in zip(_refs(texts), before)]


def _refs(texts: tuple[str, ...]) -> list[int]:
    """Each string's reference count, read the same way every time so two readings compare."""
    return [sys.getrefcount(text) for text in texts]


def _twice_raw(text: str) -> Any:
    array = NSMutableArray.array()
    array.addObject_(text)
    array.addObject_(text)
    return array


def _bridge_keeps() -> bool:
    """True while this PyObjC keeps a string that crossed twice (11.1 to 13.1 all do)."""
    return _kept(_twice_raw, _fresh("bare bridge")) == [1]


# ---------------------------------------------------------------------------
# the helper
# ---------------------------------------------------------------------------


def test_ns_makes_a_string_that_can_be_handed_over_twice() -> None:
    """The whole fix rests on this: an ``NSString`` built from the text's bytes crosses any
    number of times and takes the Python string with it nowhere. The bare bridge is tried first,
    so a pass here means "ns() cures it", not "this probe cannot see it"."""
    if not _bridge_keeps():
        print("note: this PyObjC no longer keeps a string that crosses twice; ns() is now only tidy")

    def twice_through_ns(text: str) -> Any:
        array = NSMutableArray.array()
        made = ns(text)
        array.addObject_(made)
        array.addObject_(made)
        array.addObject_(ns(text))
        return array

    assert _kept(twice_through_ns, _fresh("through ns")) == [0]
    text = _fresh("same words")
    made = ns(text)
    assert made == text and len(made) == len(text) and type(made) is not str, type(made)
    assert ns(made) is made, "a string Objective-C gave us must go back as it is"
    assert ns(None) is None and ns(7) == 7 and ns("") == ""
    lone = "half a pair \ud83d"
    assert ns(lone) is lone, "a string with no UTF-8 must not raise"
    plain = "plain ASCII " + "y" * 300
    assert ns(plain) == plain and _kept(twice_through_ns, plain) == [0]
    for odd in ("above the BMP \U0001F680 and back", "a NUL \x00 inside", "комбинация ́ и ё", "\u2028 line separator"):
        assert ns(odd) == odd and len(ns(odd)) == len(odd), repr(odd)


# ---------------------------------------------------------------------------
# the places a rebuild hands one string over twice
# ---------------------------------------------------------------------------


def test_a_blocks_tooltip_and_label_do_not_outlive_its_menu_item() -> None:
    """A block's tooltip goes to its view AND to its menu item, and its label is measured, is
    the item's title, and is the view's accessibility label: three strings in two places each,
    on about 120 blocks per rebuild. Also the case one row makes in two Hub views: the same
    label object on two blocks of one rebuild."""

    def one_block(tooltip: str, label: str) -> Any:
        return card_base.menu_items_for([card_base.Block(20.0, None, tooltip=tooltip, ax=label, key="probe")])

    assert _kept(one_block, _fresh("tooltip"), _fresh("label")) == [0, 0]
    short = f"short label {next(_COUNTER)}"  # fits the menu: fit_menu_title hands back the same object
    assert _kept(one_block, _fresh("tooltip"), short) == [0, 0]

    def same_text_both(text: str) -> Any:  # a one-line tooltip is its own accessibility label
        return card_base.menu_items_for([card_base.Block(20.0, None, tooltip=text, ax=text, key="probe")])

    assert _kept(same_text_both, _fresh("tooltip and label")) == [0]

    def two_blocks(label: str) -> Any:
        blocks = [card_base.Block(20.0, None, ax=label, key=f"probe-{i}") for i in range(2)]
        return card_base.menu_items_for(blocks)

    assert _kept(two_blocks, f"shared label {next(_COUNTER)}") == [0]


def test_a_text_that_was_measured_can_be_a_title_and_a_tooltip() -> None:
    """Every native row does this: the full text is measured to fit the menu, the fitted text
    is the title, and the full text is the tooltip. When it fits, all three are one object."""
    import rumps

    def row(full: str) -> Any:
        title = card_base.fit_menu_title(full)
        item = rumps.MenuItem(title, callback=None)
        assert render.set_tooltip(item, full)
        card_base.apply_native_title(item, [(title, "label")])
        return item

    # The string under test must not cross before it is measured here: a first crossing outside
    # the probe would already have leaked it, and the probe would read "nothing more was kept".
    assert _kept(row, f"fits {next(_COUNTER)}") == [0]
    assert _kept(row, _fresh("too long to fit")) == [0]
    other = f"fits {next(_COUNTER)}"
    assert card_base.fit_menu_title(other) is other, "the case above: a text that fits comes back as the same object"


def test_a_section_header_does_not_keep_its_title() -> None:
    """A native section header is built twice over: rumps makes an item from the title, then
    AppKit's ``sectionHeaderWithTitle_`` makes the real one from the same title."""
    assert _kept(render.section_header, f"Claude · {next(_COUNTER)}/4 room") == [0]


def test_drawing_a_text_does_not_keep_it() -> None:
    """A text is measured and then drawn, and a pill is measured by its caller and then drawn:
    on every redraw of an open menu, at animation speed."""
    from AppKit import NSImage

    def draw(text: str, tag: str) -> Any:
        image = NSImage.alloc().initWithSize_((card_base.W, 40.0))
        image.lockFocus()
        try:
            pen = card_base.Pen()
            pen.width(text, 12.0)
            pen.text(text, 10.0, 16.0, 12.0, maxw=200.0)
            pen.text(text, 10.0, 32.0, 12.0)
            pen.pill(tag, 250.0, 16.0)
            pen.pill(tag, 250.0, 32.0)
        finally:
            image.unlockFocus()
        return image

    assert _kept(draw, _fresh("drawn"), f"tag {next(_COUNTER)}") == [0, 0]


# ---------------------------------------------------------------------------
# the whole menu
# ---------------------------------------------------------------------------


def test_rebuilding_the_menu_leaves_no_strings_behind() -> None:
    """The guard for the next site nobody has thought of. Every layout is rebuilt forty times
    from one rich snapshot, each rebuild in its own autorelease pool as the run loop gives it,
    and Python's own count of live allocations may grow by fewer than 8 per rebuild. A leaked
    string is one allocation that never dies. Measured on 4 Dec 2026: 1 to 2 per rebuild with
    the fix; before it 247 in the default layout and 18 to 23 in Apple, Dense and Cards."""
    import test_ui_excellence as uix

    base = uix._rich_snapshot(hub_view="luxury", with_update=False, with_agy=True)
    grown: dict[str, float] = {}
    for theme in ("belkins", "apple", "dense", "cards", "glance", "classic"):
        settings = {**base.settings, "menu_theme": theme}
        snapshot = replace(base, settings=settings)
        app = app_mod.CCUsageWidgetApp(settings=settings, sources=())

        def rebuild(times: int) -> int:
            for _ in range(times):
                with objc.autorelease_pool():
                    app.rebuild_menu(snapshot)
            gc.collect()
            return sys.getallocatedblocks()

        start = rebuild(30)  # caches, fonts and images fill first
        grown[theme] = (rebuild(40) - start) / 40.0
    assert all(per_rebuild < 8.0 for per_rebuild in grown.values()), grown


LEAK_BOUND_BYTES = 64 * 1024
"""What 200 rebuilds may leave behind, in bytes Python still holds (SPEC-CAPACITY 19.5)."""


def _wave7_memory_snapshot(rich: Any) -> Any:
    """*rich* with the Mac tab's Memory page and every builder wave 7 grew fed: the room, the
    worktrees and the offered holders of ``test_apps_view`` (the container VM among them), an MCP
    cost with its kinds, two tuning findings, a container read with its advice, and a Codex vendor
    line with proven rows. The accounts stay *rich*'s: without them the panel draws its
    no-account menu, which has no tabs."""
    import test_apps_view as apv
    import test_wave7_view as wv

    mac = apv._snap()
    fields = {name: getattr(mac, name) for name in ("capacity", "control", "apps", "worktrees", "queue")
              if hasattr(mac, name)}
    return replace(rich, **fields, mcp=wv.MCP, tuning=wv.TUNING, containers=wv.READ,
                   vendors=(wv._codex_rows(),))


def _stop_every_worker() -> None:
    """Stop the worker thread of every app this process made (each test here makes some, and an
    app starts its worker): tracemalloc reads every thread, so their work on their own clock
    was read as the rebuilds' (73 KB for one way in a full run, 29 KB alone)."""
    for obj in gc.get_objects():
        if isinstance(obj, app_mod.BackgroundWorker):
            obj.stop(timeout=2.0)


def _leak_after_rebuilds(app: Any, snapshot: Any, *, tab: str, switch_to: str = "") -> tuple[int, int]:
    """Bytes Python still holds after 200 rebuilds of *app*'s menu from *snapshot* with *tab*
    shown, after 30 to warm up, for two windows of 200 one after the other. A leak grows in
    both; a structure that grows once grows in one window only, at a rebuild that moves with
    what ran before. Measured on 6 Dec 2026: after the earlier tests of this module the late-insert
    way's second window held 1.9 MB in ONE block, CPython's table of interned strings resizing
    (``sys.intern`` in pathlib, reached through ``belkins_game._shop_save_path``), and the windows
    after it 0.2 to 0.5 KB; so the guard reads the smaller window. With *switch_to*, every rebuild is followed by a click on that
    tab in the (offscreen) menu: :func:`card_base._sync_menu_visibility` inserts its blocks late
    (``_insert_shown_tabs``), with their submenus, as an open menu does.

    Every app's worker thread is stopped first (:func:`_stop_every_worker`): what a worker
    allocates on its own clock was read as the menu's (one way measured 1.9 MB in a window of
    200 rebuilds, then nothing more). The commands an opening sends it (the Memory page asks for
    the containers) are taken off its queue at every rebuild, as the running worker takes them."""
    import queue
    import tracemalloc

    from cc_usage_widget.themes import belkins as belkins_theme

    _stop_every_worker()

    def rebuild(times: int) -> int:
        for _ in range(times):
            with objc.autorelease_pool():
                belkins_theme.set_active_tab(tab)
                app.rebuild_menu(snapshot)
                if switch_to:
                    belkins_theme.set_active_tab(switch_to)
                    card_base._sync_menu_visibility(app._status_nsmenu())
            while True:
                try:
                    app._worker._commands.get_nowait()
                except queue.Empty:
                    break
        card_base._WIDTH_CACHE.clear()
        card_base._FIT_CACHE.clear()
        gc.collect()
        return tracemalloc.get_traced_memory()[0]

    tracemalloc.start(1)
    try:
        start = rebuild(30)
        middle = rebuild(200)
        return middle - start, rebuild(200) - middle
    finally:
        tracemalloc.stop()


def _drawn_keys(app: Any) -> set[str]:
    """The keys of the blocks in *app*'s menu that are shown now, inserted late ones included."""
    out = set()
    for native in app._status_nsmenu().itemArray():
        block = getattr(native.view(), "block", None) if native.view() is not None else None
        if block is not None and not native.isHidden() and block.key:
            out.add(str(block.key))
    return out


def test_two_hundred_rebuilds_of_the_whole_menu_leave_at_most_64_kb_behind() -> None:
    """SPEC-CAPACITY 19.5: the panel's own cost. A count of live allocations misses a leak of a
    few large objects, so the bytes Python still holds are read too: 200 rebuilds from one rich
    snapshot, each in its own autorelease pool, after 30 to warm up. The two text caches are
    bounded and hold their keys on purpose (they fill to their bound and then clear), so they are
    emptied at both readings, and the clock is pinned so no countdown makes a new text.

    Only the shown tab is built (19.5), so the default tab alone never built the Mac tab or a
    tab inserted into an open menu (Y19 of the wave 7 fix round). Three ways under one bound:
    the default tab shown; the Mac tab shown on its Memory page, from a snapshot that holds an MCP
    cost, tuning findings, a container read and Codex rows; and the Mac tab switched to in the
    offscreen menu after every rebuild, so the late insert and its submenus are counted. The
    Codex rows are drawn on the Sessions page, so that page is a fourth way. Each way shows it
    drew what it is meant to count. Measured on 6 Dec 2026 on the development Mac, in a whole run
    of this module, the two windows of each way (bytes): default tab 27,061 and 2,316; Memory
    page 51,029 and 15,593; inserted late 36,178 and 1,924,931 (the one-block resize above);
    Sessions page 90,386 and 15,520. A leak of one 330-byte object a rebuild reaches the bound in
    every window."""
    import test_ui_excellence as uix

    from cc_usage_widget.themes import belkins as belkins_theme

    base = uix._rich_snapshot(hub_view="luxury", with_update=False, with_agy=True)
    settings = {**base.settings, "menu_theme": "belkins"}
    rich = replace(base, settings=settings)
    memory = _wave7_memory_snapshot(rich)
    tab_before, page_before = belkins_theme.get_active_tab(), belkins_theme.get_mac_page()
    left: dict[str, tuple[int, int]] = {}
    try:
        wave7 = {"mac-mem-mcp", "mac-mem-tuning-0", "mac-mem-tuning-1"}
        for way, snapshot, page, tab, switch_to, drawn in (
                ("default tab", rich, "memory", "party", "", set()),
                ("Mac tab, Memory page", memory, "memory", "mac", "", wave7),
                ("Mac tab inserted late", memory, "memory", "party", "mac", wave7),
                ("Mac tab, Sessions page", memory, "sessions", "mac", "", {"belkins-mac-vendor-0"})):
            belkins_theme.set_mac_page(page)
            app = app_mod.CCUsageWidgetApp(settings=settings, sources=())
            app._now = lambda: 1_800_000_000.0  # type: ignore[method-assign]
            left[way] = _leak_after_rebuilds(app, snapshot, tab=tab, switch_to=switch_to)
            keys = _drawn_keys(app)
            assert drawn <= keys, (way, sorted(drawn - keys))
            if not drawn:
                assert not any(k.startswith("mac-mem-") for k in keys), (way, "the Mac tab was built")
    finally:
        belkins_theme.set_active_tab(tab_before)
        belkins_theme.set_mac_page(page_before)
    print(f"note: 200 rebuilds left behind (bytes, two windows): {left}")
    assert all(min(pair) <= LEAK_BOUND_BYTES for pair in left.values()), f"200 rebuilds left {left} bytes behind"


# ---------------------------------------------------------------------------
# every site, read from the source
# ---------------------------------------------------------------------------

_STRING_SETTERS = frozenset(
    {"setToolTip_", "setAccessibilityLabel_", "initWithString_attributes_", "initWithString_"}
)


def test_every_text_set_on_a_native_object_goes_through_ns_or_is_written_in_place() -> None:
    """The guard for each site on its own. A text set as a tooltip, an accessibility label, an
    attributed string or a badge is the usual second crossing: it is also a title, or it was
    just measured. Whether it is the second depends on the data (a tooltip equal to its title,
    a label that fits), so with the snapshot above eight of these sites cross once, and taking
    ``ns()`` away from any one of them moved no measurement (4 Dec 2026: eight planted bugs,
    eight survivors). So the source is read: in the three modules that build the menu, every
    such call passes ``ns(...)``, or a text written in place, which is a new object that
    crosses once."""
    import ast

    bare: list[str] = []
    seen = 0
    for name in ("app.py", "card_base.py", "render.py"):
        path = Path(app_mod.__file__).with_name(name)
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in _STRING_SETTERS
                and node.args
            ):
                continue
            seen += 1
            first = node.args[0]
            through_ns = (
                isinstance(first, ast.Call)
                and isinstance(first.func, ast.Name)
                and first.func.id in ("ns", "_ns")
            )
            in_place = isinstance(first, ast.JoinedStr) or (
                isinstance(first, ast.Constant) and isinstance(first.value, str)
            )
            if not (through_ns or in_place):
                bare.append(f"{name}:{node.lineno}")
    assert not bare, f"a text reaches Objective-C without bridge.ns(): {bare}"
    assert seen >= 10, f"only {seen} such calls were found: has the menu code moved?"


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


def _tests() -> list[tuple[str, Any]]:
    items = [
        (name, obj)
        for name, obj in globals().items()
        if name.startswith("test_") and callable(obj)
    ]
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
