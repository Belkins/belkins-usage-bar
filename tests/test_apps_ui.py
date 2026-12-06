"""Quit and Restart for the big apps in the panel (SPEC-CAPACITY 16.3): the commands, the worker,
the AppKit handlers, the theme's actions and sheets, and ``UiSnapshot.apps``.

What each test holds, and why it matters:

* the ``app_quit`` and ``app_restart`` payload is exactly one identity
  ``(bundle_id, pid, launched_at)``: anything else is refused and logged, and nothing is listed
  or sent. Quit and Restart are one app at a time (16.4);
* the worker lists the running apps again at the moment of the quit and sends one polite quit
  through its seam only to the same app; a sent quit wakes Capacity;
* a refusal or a failure after the person said yes is told once in the menu's problem lines,
  the way a refused Stop is, with the app's name and no path;
* a restart waits for the app on a thread of its own, so the worker's loop never stops for
  a minute; a second restart while one runs is refused; the result comes back through the
  worker's queue and only then is told;
* after each Capacity pass the worker publishes the offers with their six-hour line; a figure
  alone moving does not rebuild the menu; Capacity off clears them;
* the AppKit handler asks first with the sheet built from the offer alone, sends exactly that
  offer's identity on yes and nothing on no, and asks nothing for an app not offered;
* the theme's action waits for the menu to close before it asks;
* ``UiSnapshot.apps`` is the last field, with an empty default.

Nothing here touches a real app: the running apps are literals, the terminator, the opener and
the waiter are recorders, and ``submit`` is a recorder where the handler is tested.

Run standalone:
    CC_USAGE_WIDGET_NO_REVEAL=1 ~/.local/share/uv/tools/claude-swap/bin/python tests/test_apps_ui.py
"""

from __future__ import annotations

import dataclasses
import os
import re
import sys
import threading
import traceback
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any, Iterator

os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cc_usage_widget import app as app_mod  # noqa: E402
from cc_usage_widget import apps, themes  # noqa: E402
from cc_usage_widget.capacity import CapacitySnapshot, ToolGroup  # noqa: E402
from cc_usage_widget.contracts import SETTINGS_DEFAULTS, normalize_settings  # noqa: E402

GIB = 1024**3
CANARY = "APPS_UI_CANARY_4K8_do_not_leak"
LAUNCHED = 1_764_900_000.5
ATLAS = apps.RunningApp("com.example.atlas", 700, LAUNCHED, "Atlas", f"/home/pat/{CANARY}/Atlas.app")
IDENT = ("com.example.atlas", 700, LAUNCHED)


def _snap(footprint: int = 3 * GIB, *, ok: bool = True) -> CapacitySnapshot:
    return CapacitySnapshot(sampled_at=LAUNCHED, ok=ok,
                            other_apps=(ToolGroup(key="app:Atlas", label="Atlas", procs=9, footprint=footprint),))


class _Recorder:
    def __init__(self, answer: Any = True) -> None:
        self.calls: list[Any] = []
        self.answer = answer

    def __call__(self, *args: Any) -> Any:
        self.calls.append(args)
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self.answer


def _worker(listed: Any = (ATLAS,), hosts: Any = frozenset()) -> tuple[Any, dict[str, Any]]:
    """A worker whose app seams are recorders: the running apps are *listed*, the hosts
    *hosts*, the terminator answers yes, the wake is recorded instead of run."""
    published: list[Any] = []
    worker = app_mod.BackgroundWorker(
        publish=published.append,
        snapshot=app_mod.UiSnapshot(settings=normalize_settings(dict(SETTINGS_DEFAULTS))),
        sources=(),
    )
    seen: dict[str, Any] = {"reads": [], "hosts": [], "wakes": [], "published": published,
                            "term": _Recorder(True), "opener": _Recorder(True), "waiter": _Recorder(True)}

    def reader() -> Any:
        seen["reads"].append(1)
        return listed

    def hosts_reader() -> tuple[Any, Any]:
        seen["hosts"].append(1)
        return hosts, None

    worker._apps_reader = reader
    worker._apps_hosts_reader = hosts_reader
    worker._apps_terminator = seen["term"]
    worker._apps_opener = seen["opener"]
    worker._apps_waiter = seen["waiter"]
    worker._handle_external_wake = lambda scopes: seen["wakes"].append(tuple(scopes))  # type: ignore[method-assign]
    return worker, seen


@contextmanager
def _log() -> Iterator[list[str]]:
    lines: list[str] = []
    saved = app_mod._log
    app_mod._log = lambda message: lines.append(str(message))  # type: ignore[assignment]
    try:
        yield lines
    finally:
        app_mod._log = saved  # type: ignore[assignment]


def _told(worker: Any) -> list[str]:
    return [text for text in worker._snapshot.wiring_errors if text.startswith(app_mod.CAPACITY_STOP_NOTE_MARKER)]


def _drain(worker: Any) -> None:
    """Run what the restart's thread handed back, as the worker's loop would."""
    while not worker._commands.empty():
        worker._handle_command(worker._commands.get_nowait())


# ---------------------------------------------------------------------------
# the commands
# ---------------------------------------------------------------------------


def test_the_payload_is_exactly_one_identity() -> None:
    assert (app_mod._CMD_APP_QUIT, app_mod._CMD_APP_RESTART) == ("app_quit", "app_restart")
    assert app_mod._app_identity(IDENT) == IDENT
    assert app_mod._app_identity(("com.example.atlas", 700, 1_764_900_000)) == ("com.example.atlas", 700, 1_764_900_000.0)
    for bad in (None, 700, ("com.example.atlas", 700), ["com.example.atlas", 700, LAUNCHED],
                ("com.example.atlas", True, LAUNCHED), ("com.example.atlas", "700", LAUNCHED),
                ("com.example.atlas", 1, LAUNCHED), ("com.example.atlas", 700, 0), ("com.example.atlas", 700, -5.0),
                ("com.example.atlas", 700, float("inf")), ("com.example.atlas", 700, float("nan")),
                ("com.example.atlas", 700, True), ("com.example/atlas", 700, LAUNCHED), ("", 700, LAUNCHED),
                ("com.example.atlas", 700, LAUNCHED, 1), (IDENT, IDENT), ("com.example.atlas", 700.0, LAUNCHED)):
        assert app_mod._app_identity(bad) is None, bad


def test_a_malformed_command_lists_nothing_and_sends_nothing() -> None:
    worker, seen = _worker()
    with _log() as lines:
        worker._handle_command((app_mod._CMD_APP_QUIT, ["com.example.atlas", 700, LAUNCHED]))
        worker._handle_command((app_mod._CMD_APP_RESTART, ("com.example.atlas", 700)))
    assert (seen["reads"], seen["term"].calls, seen["wakes"]) == ([], [], []), seen
    assert any("ignored a malformed app_quit" in line for line in lines), lines
    assert any("ignored a malformed app_restart" in line for line in lines), lines


def test_the_worker_quits_on_a_fresh_listing_and_wakes_capacity() -> None:
    worker, seen = _worker()
    with _log() as lines:
        worker._handle_command((app_mod._CMD_APP_QUIT, IDENT))
    assert seen["reads"] == [1], "the running apps are listed at the moment of the quit"
    assert seen["term"].calls == [(ATLAS,)], seen["term"].calls
    assert seen["wakes"] == [("capacity",)] and _told(worker) == [], (seen["wakes"], _told(worker))
    assert lines == ["app quit: sent Atlas"], lines


def test_a_refusal_after_yes_is_told_once_in_the_menu_with_no_path() -> None:
    """Atlas restarted between the click and the quit (same pid, new launch time): nothing is
    sent, the menu says so once with the app's name, and a second refusal replaces the line."""
    moved = replace(ATLAS, launched_at=LAUNCHED + 40)
    worker, seen = _worker(listed=(moved,))
    with _log() as lines:
        worker._handle_command((app_mod._CMD_APP_QUIT, IDENT))
        worker._handle_command((app_mod._CMD_APP_QUIT, IDENT))
    assert seen["term"].calls == [] and seen["wakes"] == [], seen
    assert _told(worker) == ["Could not stop Atlas: It has restarted since the row was drawn, so nothing was sent."]
    assert CANARY not in "\n".join(lines + list(worker._snapshot.wiring_errors))
    assert lines.count("app quit: refused (changed) Atlas") == 2, lines
    worker, seen = _worker(hosts=frozenset({700}))
    worker._handle_command((app_mod._CMD_APP_QUIT, IDENT))
    assert seen["term"].calls == [] and "session runs inside it now" in _told(worker)[0], _told(worker)


# ---------------------------------------------------------------------------
# restart
# ---------------------------------------------------------------------------


def test_a_restart_waits_on_its_own_thread_and_tells_through_the_queue() -> None:
    """The wait is up to a minute while the app decides whether to save. On the worker's loop
    it would freeze every reading and every publish for that minute, so the worker hands it to
    a thread and is free at once; a second restart meanwhile is refused and sends nothing."""
    worker, seen = _worker()
    release = threading.Event()
    entered = threading.Event()
    order: list[str] = []

    def waiter(app: apps.RunningApp, seconds: float) -> bool:
        order.append(f"wait {seconds}")
        entered.set()
        return release.wait(10.0)

    worker._apps_waiter = waiter
    worker._apps_opener = lambda bundle: order.append(f"open {bundle}") or True
    worker._handle_command((app_mod._CMD_APP_RESTART, IDENT))
    assert entered.wait(10.0), "the restart's thread started"
    assert worker._apps_restarting is not None and worker._apps_restarting.is_alive()
    worker._handle_command((app_mod._CMD_APP_RESTART, IDENT))
    told = _told(worker)
    assert len(seen["term"].calls) == 1, "the second restart sent nothing"
    assert len(told) == 1 and "another restart is still under way" in told[0], told
    assert order == ["wait 60.0"] and seen["wakes"] == [], order
    release.set()
    worker._apps_restarting.join(10.0)
    _drain(worker)
    assert order == ["wait 60.0", "open com.example.atlas"], order
    assert seen["wakes"] == [("capacity",)], seen["wakes"]


def test_a_restart_whose_app_stays_open_is_told_and_opens_nothing() -> None:
    worker, seen = _worker()
    worker._apps_waiter = _Recorder(False)
    worker._handle_command((app_mod._CMD_APP_RESTART, IDENT))
    worker._apps_restarting.join(10.0)
    assert _told(worker) == [], "nothing is told before the result is back on the worker"
    _drain(worker)
    assert seen["opener"].calls == [] and seen["wakes"] == [], seen
    assert _told(worker) == ["Could not stop Atlas: It was asked to quit and is still open after 60 seconds: "
                             "it may be asking to save. Nothing was opened again."], _told(worker)


# ---------------------------------------------------------------------------
# the offers on the snapshot
# ---------------------------------------------------------------------------


def test_the_worker_publishes_the_offers_with_their_line() -> None:
    worker, seen = _worker()
    assert worker._read_apps(_snap()) is True
    (offer,) = worker._snapshot.apps
    assert (offer.key, offer.title, offer.identity, offer.can_quit) == ("app:Atlas", "Atlas", IDENT, True), offer
    assert len(offer.history) == 1 and offer.history[0][1] == 3 * GIB, offer.history
    assert worker._read_apps(_snap(4 * GIB)) is False, "a figure alone does not rebuild the menu"
    assert worker._snapshot.apps[0].footprint == 4 * GIB
    worker._apps_reader = lambda: ()
    assert worker._read_apps(_snap()) is True and not worker._snapshot.apps[0].can_quit
    hosts_reads = len(seen["hosts"])
    worker._read_apps(_snap())
    assert len(seen["hosts"]) == hosts_reads, "no app running: the process table is not read"

    def broken() -> Any:
        raise OSError(CANARY)

    worker._apps_reader = broken
    with _log() as lines:
        worker._read_apps(_snap())
    assert worker._snapshot.apps == () and lines == ["apps read failed: OSError"], lines


def test_a_capacity_pass_carries_the_offers_and_capacity_off_clears_them() -> None:
    worker, _seen = _worker()

    class Monitor:
        def refresh(self, _sessions: Any, force: bool = False) -> Any:
            return _snap()

    worker._capacity = Monitor()
    worker._queue_reader = lambda: None
    worker._run_capacity_job(force=True)
    published = _seen["published"]
    assert published and published[-1].apps and published[-1].apps[0].can_quit, published
    worker._snapshot = replace(worker._snapshot, settings={**worker._snapshot.settings, "capacity_enabled": False})
    worker._settings = lambda: worker._snapshot.settings  # type: ignore[method-assign]
    worker._run_capacity_job()
    assert published[-1].apps == () and published[-1].capacity is None, published[-1]


def test_the_snapshot_field_is_last_with_an_empty_default() -> None:
    """The theme lane reads ``getattr(snapshot, 'apps', ())``; every earlier wave added its
    field at the end with a default, so no existing constructor breaks."""
    names = [item.name for item in dataclasses.fields(app_mod.UiSnapshot)]
    # Wave 5 (SPEC-CAPACITY 17.1, 17.2) appended needs and vendors after it, each with a default.
    # Wave 7 (19.1 to 19.3) appended mcp, tuning and containers after those.
    assert names[-6] == "apps" and names[-7] == "queue", names[-8:]
    assert app_mod.UiSnapshot().apps == ()


# ---------------------------------------------------------------------------
# the AppKit handler and the theme's action
# ---------------------------------------------------------------------------


@contextmanager
def _app(answer: bool) -> Iterator[tuple[Any, list[tuple[Any, Any]], list[tuple[str, str, str]]]]:
    asked: list[tuple[str, str, str]] = []
    submitted: list[tuple[Any, Any]] = []

    def confirm(title: str, message: str, ok: str = "OK") -> bool:
        asked.append((title, message, ok))
        return answer

    app = app_mod.CCUsageWidgetApp(confirm=confirm)
    real_submit = app._worker.submit
    app._worker.submit = lambda name, payload=None: submitted.append((name, payload))  # type: ignore[method-assign]
    app._after_menu = lambda fn: fn()  # type: ignore[method-assign]
    try:
        yield app, submitted, asked
    finally:
        app._worker.submit = real_submit  # type: ignore[method-assign]
        app._running = False
        app._worker.stop(timeout=2.0)


def _offer(**over: Any) -> apps.AppOffer:
    base = apps.offers(_snap(), frozenset(), (ATLAS,))[0]
    return replace(base, **over)


def test_yes_sends_exactly_the_offers_identity_and_no_sends_nothing() -> None:
    offer = _offer()
    with _app(True) as (app, submitted, asked):
        assert app._on_app_quit(offer) is True
        assert app._on_app_restart(offer) is True
    assert submitted == [("app_quit", IDENT), ("app_restart", IDENT)], submitted
    assert asked[0] == themes.app_quit_sheet(offer) and asked[1] == themes.app_restart_sheet(offer), asked
    assert (asked[0][0], asked[0][2]) == ("Quit Atlas?", "Quit") and asked[1][2] == "Restart", asked
    assert "3.0 GB over 9 processes" in asked[0][1] and CANARY not in "".join(asked[0] + asked[1])
    with _app(False) as (app, submitted, asked):
        with _log() as lines:
            assert app._on_app_quit(offer) is False
            assert app._on_app_restart(offer) is False
    assert submitted == [] and len(asked) == 2, (submitted, asked)
    assert lines == ["app quit declined", "app restart declined"], lines


def test_an_app_not_offered_asks_nothing() -> None:
    offer = _offer()
    for bad, kind in ((replace(offer, can_quit=False, note=apps.NOTE_HOSTS), "quit"),
                      (replace(offer, can_restart=False), "restart"),
                      (replace(offer, launched_at=None), "quit"), (replace(offer, pid=0), "restart"), (None, "quit")):
        with _app(True) as (app, submitted, asked):
            handler = app._on_app_restart if kind == "restart" else app._on_app_quit
            assert handler(bad) is False
        assert (submitted, asked) == ([], []), bad


def test_the_theme_actions_wait_for_the_menu_to_close() -> None:
    asked: list[Any] = []
    app = app_mod.CCUsageWidgetApp(confirm=lambda *a: asked.append(a) or False)
    try:
        defaults = themes.ThemeActions()
        assert defaults.app_quit(_offer()) is None and defaults.app_restart(_offer()) is None
        actions = app._theme_actions(app.snapshot())
        actions.app_quit(_offer())
        actions.app_restart(_offer())
        assert asked == [], asked
        pending = getattr(app, "_after_menu_pending", [])
        assert len(pending) == 2, pending
        for timer in list(pending):
            timer.callback(timer)
        assert [a[0] for a in asked] == ["Quit Atlas?", "Restart Atlas?"], asked
    finally:
        app._running = False
        app._worker.stop(timeout=2.0)


# ---------------------------------------------------------------------------
# review fixes (wave 4, lane fixa): the cost of each pass, and fresh reads to act
# ---------------------------------------------------------------------------


def _quill_snap() -> CapacitySnapshot:
    return CapacitySnapshot(sampled_at=LAUNCHED, other_apps=(ToolGroup(key="app:Quill", label="Quill", footprint=3 * GIB),))


def test_the_hosts_for_drawing_are_read_at_most_once_a_minute() -> None:
    """A Capacity pass comes every 10 s, and reading the session hosts walks every process and
    often forks ``ps``. For drawing, a minute-old answer is enough: the action reads again."""
    worker, seen = _worker()
    clock = [1000.0]
    worker._capacity_monotonic = lambda: clock[0]
    worker._read_apps(_snap())
    clock[0] += 10.0
    worker._read_apps(_snap())
    clock[0] += 49.0
    worker._read_apps(_snap())
    assert len(seen["hosts"]) == 1, "three passes inside a minute read the hosts once"
    assert worker._snapshot.apps[0].can_quit, worker._snapshot.apps
    clock[0] += 1.0
    worker._read_apps(_snap())
    assert len(seen["hosts"]) == 2, "a minute after the last read, they are read again"


def test_a_pass_with_no_candidate_reads_no_hosts() -> None:
    """No group of 1 GiB or more names a running app: no app can be judged, so the process
    table is not walked for the hosts at all (it used to be, on every pass, because the
    listing always holds Finder)."""
    worker, seen = _worker()
    worker._read_apps(_quill_snap())  # Quill holds 3 GiB but is not running
    worker._read_apps(_snap(GIB - 1))  # Atlas runs but holds under 1 GiB
    assert seen["hosts"] == [], seen["hosts"]
    assert len(seen["reads"]) == 2, "the listing itself is still read each pass"


def test_the_action_reads_fresh_hosts_every_time() -> None:
    """The drawing keeps a minute-old answer; a Quit must not. A session started inside Atlas
    after the row was drawn is seen at the moment of the quit, inside that minute, and nothing
    is sent; each action reads the hosts again."""
    answers = [frozenset(), frozenset({700}), frozenset({700})]
    worker, seen = _worker()
    worker._apps_hosts_reader = lambda: (seen["hosts"].append(1) or answers[len(seen["hosts"]) - 1], None)
    worker._capacity_monotonic = lambda: 1000.0
    worker._read_apps(_snap())
    assert worker._snapshot.apps[0].can_quit and len(seen["hosts"]) == 1
    worker._handle_command((app_mod._CMD_APP_QUIT, IDENT))
    assert len(seen["hosts"]) == 2 and seen["term"].calls == [], (seen["hosts"], seen["term"].calls)
    assert "session runs inside it now" in _told(worker)[0], _told(worker)
    worker._handle_command((app_mod._CMD_APP_RESTART, IDENT))
    worker._apps_restarting.join(10.0)
    _drain(worker)
    assert len(seen["hosts"]) == 3 and seen["term"].calls == [] and seen["opener"].calls == [], seen


def test_one_kept_table_serves_the_listing_the_hosts_and_the_figures() -> None:
    """``LibprocTable`` says "construct it once and keep it"; each pass used to build two. The
    worker keeps one, hands it to the listing (a launch time AppKit lacks), reads the hosts
    from it, and measures each app's own tree with it."""
    from cc_usage_widget import procs

    table = procs.StaticTable({
        700: dict(ppid=1, footprint=2 * GIB, path="/work/orbit/Atlas.app/Contents/MacOS/Atlas"),
        701: dict(ppid=700, footprint=GIB),
        790: dict(ppid=1, footprint=5 * GIB, path="/opt/tools/bin/codex"),
    })
    built: list[Any] = []
    handed: list[Any] = []
    saved_default, saved_list = procs.default_table, apps.list_running_apps
    procs.default_table = lambda: built.append(1) or table  # type: ignore[assignment]
    apps.list_running_apps = lambda *, table=None: handed.append(table) or (ATLAS,)  # type: ignore[assignment]
    try:
        worker, _seen = _worker()
        worker._apps_reader = None
        worker._apps_hosts_reader = None
        clock = [1000.0]
        worker._capacity_monotonic = lambda: clock[0]
        for _ in range(3):
            worker._read_apps(_snap(9 * GIB))
            clock[0] += 61.0
        worker._handle_command((app_mod._CMD_APP_QUIT, IDENT))
    finally:
        procs.default_table, apps.list_running_apps = saved_default, saved_list  # type: ignore[assignment]
    assert built == [1], f"the live table was built {len(built)} times"
    assert handed and all(item is table for item in handed), handed
    (offer,) = worker._snapshot.apps
    assert (offer.footprint, offer.procs) == (3 * GIB, 2), "the figure is Atlas's own tree, read from the kept table"


def test_a_fixture_listing_is_never_measured_against_the_live_table() -> None:
    """A test's running apps carry invented pids; measuring them on this Mac's table would
    read real processes under those numbers. With a listing given and no table, the group's
    figure stands and no table is built."""
    from cc_usage_widget import procs

    built: list[Any] = []
    saved = procs.default_table
    procs.default_table = lambda: built.append(1) or None  # type: ignore[assignment]
    try:
        worker, _seen = _worker()
        worker._read_apps(_snap(9 * GIB))
    finally:
        procs.default_table = saved  # type: ignore[assignment]
    assert built == [] and worker._snapshot.apps[0].footprint == 9 * GIB, (built, worker._snapshot.apps)


def test_the_worker_payload_refuses_what_the_engine_refuses() -> None:
    """One rule, not two copies: a bundle id with a trailing newline and an infinite launch
    time are refused by the worker's payload check exactly as by the engine, and nothing is
    listed or sent."""
    for bad in (("com.example.atlas\n", 700, LAUNCHED), ("com.example.atlas", 700, float("inf"))):
        assert app_mod._app_identity(bad) is None and apps.as_identity(bad) is None, bad
        worker, seen = _worker()
        with _log() as lines:
            worker._handle_command((app_mod._CMD_APP_QUIT, bad))
        assert (seen["reads"], seen["term"].calls) == ([], []), bad
        assert any("ignored a malformed app_quit" in line for line in lines), lines
    assert not hasattr(app_mod, "_APP_BUNDLE_ID"), "the worker keeps no copy of the pattern"


# ---------------------------------------------------------------------------


def _tests() -> list[tuple[str, Any]]:
    items = [(name, obj) for name, obj in globals().items() if name.startswith("test_") and callable(obj)]
    return sorted(items, key=lambda pair: pair[1].__code__.co_firstlineno)


def _uncollected_tests(collected: list[tuple[str, Any]]) -> list[str]:
    source = Path(__file__).read_text(encoding="utf-8")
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
        print(f"ERROR: {len(orphans)} test(s) are defined in this file but were never collected: " + ", ".join(orphans))
    return 1 if (failures or orphans) else 0


if __name__ == "__main__":
    raise SystemExit(main())
