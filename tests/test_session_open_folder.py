"""Open folder for a session row, and the Settings handlers of wave 6 (SPEC-CAPACITY 18.1, 18.2).

What each test holds, and why it matters:

* the ``session_open_folder`` command's payload is exactly one identity, two plain positive
  ints and the drawn row's session id: never a path (the AppKit thread holds none to send)
  and never a list; a row with no session id sends nothing;
* the worker reads the registry again at the click, for that pid AND that process start: a
  row drawn a minute ago may have ended, and its pid may now belong to a session in another
  folder, whose folder would be shown under the first one's name;
* a session that ended or changed shows nothing and says so once in the menu, by its row's
  name and never its folder; a read that fails says so too, with no error text;
* the reveal's own log line names the session by its row name and never the folder, and the
  other callers of the reveal helper log no path either (a folder can carry a client's name);
* under ``CC_USAGE_WIDGET_NO_REVEAL`` nothing is revealed, so a test run never opens Finder;
* the folder picker stores its choice as ``worktree_root`` through the writer every Settings
  control uses, which starts the worktrees read again; a cancel changes nothing;
* the settings toggle takes the three switches of 18.2 and refuses a key settings.json does
  not keep; switching Capacity off and on from the panel does what editing settings.json does.

Nothing here opens a window, a panel or Finder: AppKit is a recording stand-in, the reads are
literals and ``submit`` is a recorder where a handler is tested.

Run standalone:
    CC_USAGE_WIDGET_NO_REVEAL=1 ~/.local/share/uv/tools/claude-swap/bin/python tests/test_session_open_folder.py
"""

from __future__ import annotations

import os
import re
import sys
import time
import traceback
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator

os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cc_usage_widget import app as app_mod  # noqa: E402
from cc_usage_widget import control, fleet, themes  # noqa: E402
from cc_usage_widget.capacity import Machine, SessionLoad  # noqa: E402
from cc_usage_widget.contracts import SETTINGS_DEFAULTS, normalize_settings  # noqa: E402

MIB = 1024**2
GIB = 1024**3
PID = 4243
START_S = float(int(time.time()) - 7200)
START_US = int(START_S * 1_000_000) + 437_219
CANARY = "OPEN_FOLDER_CANARY_5w_do_not_leak"
FOLDER = f"/clients/{CANARY}/orbit"
SID = "0f0e0d0c-1111-4000-8000-000000004243"


def _row(**over: Any) -> fleet.SessionRow:
    base: dict[str, Any] = dict(
        pid=PID, cwd=FOLDER, name="orbit-7c", status="idle", status_since=time.time() - 1200,
        entrypoint="cli", proc_start=START_S, session_id=SID,
    )
    base.update(over)
    return fleet.SessionRow(**base)


def _worker(rows: Any) -> tuple[Any, list[Any]]:
    """A worker whose published room draws ``orbit-7c`` with the process table's start, and
    whose fresh registry read is *rows* (``None``: a read that came back with nothing)."""
    at = time.time()
    load = SessionLoad(pid=PID, start_us=START_US, name="orbit-7c", footprint=600 * MIB)
    # Drawn with Capacity on, as the panel draws it: the worker rebuilds the room on each
    # publish from its own reading, which therefore stays current.
    reading = SimpleNamespace(
        ok=True, stale=False, sampled_at=at, machine=SimpleNamespace(pressure="normal", wall_used=None,
                                                                     wall_limit=None),
        headroom=4, state="calm", pressure_recent="", sessions=(load,), leftovers=(), tools=(), other_apps=(),
        system_big=(),
    )
    room = control.ControlRoom(built_at=at, sessions=control.join_sessions(
        (_row(),), reading, None, account_of=lambda _s: "", now=at))
    worker = app_mod.BackgroundWorker(
        publish=lambda _snap: None,
        snapshot=app_mod.UiSnapshot(settings=normalize_settings(dict(SETTINGS_DEFAULTS)), sessions=(_row(),),
                                    control=room, capacity=reading),
        sources=(),
    )
    worker._capacity_read_at = at
    reads: list[Any] = []

    def reader() -> Any:
        reads.append(1)
        return rows

    worker._session_folder_reader = reader
    return worker, reads


@contextmanager
def _log() -> Iterator[list[str]]:
    lines: list[str] = []
    saved = app_mod._log
    app_mod._log = lambda message: lines.append(str(message))  # type: ignore[assignment]
    try:
        yield lines
    finally:
        app_mod._log = saved  # type: ignore[assignment]


def _notes(worker: Any) -> list[str]:
    return [t for t in worker._snapshot.wiring_errors if t.startswith(app_mod.SESSION_FOLDER_NOTE_MARKER)]


# ---------------------------------------------------------------------------
# the command and the worker
# ---------------------------------------------------------------------------


def test_the_payload_is_exactly_one_identity_of_plain_positive_ints() -> None:
    assert app_mod._CMD_SESSION_OPEN_FOLDER == "session_open_folder"
    assert app_mod._session_open_identity((PID, START_US, SID)) == (PID, START_US, SID)
    for bad in (PID, FOLDER, (PID, FOLDER), (PID,), (PID, START_US), [PID, START_US, SID], (True, START_US, SID),
                (PID, float(START_US), SID), (0, START_US, SID), (PID, 0, SID), (PID, START_US, ""),
                (PID, START_US, "  "), (PID, START_US, None), (PID, START_US, FOLDER.encode()),
                ((PID, START_US, SID),), None):
        assert app_mod._session_open_identity(bad) is None, bad


def test_a_malformed_command_reads_nothing_and_shows_nothing() -> None:
    worker, reads = _worker((_row(),))
    with _log() as lines:
        worker._handle_command((app_mod._CMD_SESSION_OPEN_FOLDER, (PID, FOLDER)))
    assert reads == [] and worker.take_desktop_requests() == (), reads
    assert any("ignored a malformed session_open_folder" in line for line in lines), lines


def test_the_folder_is_read_again_and_shown_under_the_rows_name() -> None:
    worker, reads = _worker((_row(),))
    with _log() as lines:
        worker._handle_command((app_mod._CMD_SESSION_OPEN_FOLDER, (PID, START_US, SID)))
    assert reads == [1], "the registry is read at the click"
    assert worker.take_desktop_requests() == ((app_mod._DESKTOP_REVEAL_SESSION, (FOLDER, "orbit-7c")),)
    assert _notes(worker) == [], _notes(worker)
    assert lines == ["session folder: showing the folder of session orbit-7c"], lines


def test_a_session_gone_or_changed_shows_nothing_and_says_so_once() -> None:
    """Ended: no registry row for the pid. Changed: the pid's registry row started at another
    time, so it is another session, perhaps in another folder. Unknown start: nothing ties it."""
    cases = (
        ((), "Could not show the folder of orbit-7c: the session has ended."),
        ((_row(proc_start=START_S + 60, cwd="/clients/other/atlas"),),
         "Could not show the folder of orbit-7c: its process is another session now."),
        ((_row(proc_start=None),), "Could not show the folder of orbit-7c: its process is another session now."),
        ((_row(cwd=""),), "Could not show the folder of orbit-7c: its folder is not known."),
        (None, "Could not show the folder of orbit-7c: the sessions could not be read again."),
    )
    for rows, said in cases:
        worker, _reads = _worker(rows)
        with _log() as lines:
            worker._handle_command((app_mod._CMD_SESSION_OPEN_FOLDER, (PID, START_US, SID)))
            worker._handle_command((app_mod._CMD_SESSION_OPEN_FOLDER, (PID, START_US, SID)))
        assert worker.take_desktop_requests() == (), rows
        assert _notes(worker) == [said], (_notes(worker), said)
        assert CANARY not in "\n".join(lines + _notes(worker)) and "/clients/" not in "\n".join(lines), lines
    # A later click that works takes the line out.
    worker, _reads = _worker(())
    worker._handle_command((app_mod._CMD_SESSION_OPEN_FOLDER, (PID, START_US, SID)))
    worker._session_folder_reader = lambda: (_row(),)
    worker._handle_command((app_mod._CMD_SESSION_OPEN_FOLDER, (PID, START_US, SID)))
    assert _notes(worker) == [] and len(worker.take_desktop_requests()) == 1


def test_a_read_that_raises_shows_nothing_and_logs_no_error_text() -> None:
    worker, _reads = _worker(())

    def raising() -> Any:
        raise OSError(f"cannot read {FOLDER}")

    worker._session_folder_reader = raising
    with _log() as lines:
        worker._handle_command((app_mod._CMD_SESSION_OPEN_FOLDER, (PID, START_US, SID)))
    assert worker.take_desktop_requests() == ()
    assert _notes(worker) == ["Could not show the folder of orbit-7c: the sessions could not be read again."]
    assert CANARY not in "\n".join(lines), lines
    assert "session folder: the registry could not be read (OSError)" in lines, lines


def test_the_note_expires_with_the_stop_note() -> None:
    worker, _reads = _worker(())
    clock = [1000.0]
    worker._capacity_monotonic = lambda: clock[0]
    worker._handle_command((app_mod._CMD_SESSION_OPEN_FOLDER, (PID, START_US, SID)))
    assert len(_notes(worker)) == 1
    worker._expire_capacity_stop_note(1000.0 + 299.0)
    assert len(_notes(worker)) == 1, "it stands for five minutes"
    worker._expire_capacity_stop_note(1000.0 + 301.0)
    assert _notes(worker) == []


# ---------------------------------------------------------------------------
# the reveal on the AppKit thread
# ---------------------------------------------------------------------------


class _FakeWorkspace:
    def __init__(self, calls: list[Any], fail: bool) -> None:
        self.calls, self.fail = calls, fail

    def selectFile_inFileViewerRootedAtPath_(self, path: str, root: str) -> bool:  # noqa: N802
        if self.fail:
            raise OSError(f"Finder refused {path}")
        self.calls.append((path, root))
        return True


@contextmanager
def _fake_appkit(fail: bool = False) -> Iterator[list[Any]]:
    """A recording ``AppKit``: the real one is never imported, so no Finder window opens."""
    calls: list[Any] = []
    workspace = _FakeWorkspace(calls, fail)
    fake = SimpleNamespace(NSWorkspace=SimpleNamespace(sharedWorkspace=lambda: workspace))
    saved = sys.modules.get("AppKit")
    sys.modules["AppKit"] = fake  # type: ignore[assignment]
    try:
        yield calls
    finally:
        if saved is None:
            sys.modules.pop("AppKit", None)
        else:
            sys.modules["AppKit"] = saved


@contextmanager
def _switch(on: bool) -> Iterator[None]:
    saved = os.environ.get(app_mod._NO_REVEAL_ENV)
    if on:
        os.environ[app_mod._NO_REVEAL_ENV] = "1"
    else:
        os.environ.pop(app_mod._NO_REVEAL_ENV, None)
    try:
        yield
    finally:
        if saved is None:
            os.environ.pop(app_mod._NO_REVEAL_ENV, None)
        else:
            os.environ[app_mod._NO_REVEAL_ENV] = saved


def _handoff(action: str, path: Any) -> bool:
    # The method uses no instance state: called unbound, no app (and no worker thread) is built.
    return app_mod.CCUsageWidgetApp._desktop_handoff(None, action, path)  # type: ignore[arg-type]


def test_nothing_is_revealed_under_the_test_switch() -> None:
    with _fake_appkit() as calls, _switch(True), _log() as lines:
        assert _handoff(app_mod._DESKTOP_REVEAL_SESSION, (FOLDER, "orbit-7c")) is False
        assert app_mod._reveal_in_finder(Path(FOLDER)) is False
    assert calls == [], "the test switch must keep Finder shut"
    assert lines[0] == f"reveal suppressed ({app_mod._NO_REVEAL_ENV}): the folder of session orbit-7c", lines
    assert CANARY not in "\n".join(lines), lines


def test_the_reveal_names_the_session_never_the_folder() -> None:
    """The one place the folder goes is Finder's own call; every log line names the session,
    or for the other callers the item's own short name."""
    with _fake_appkit() as calls, _switch(False), _log() as lines:
        assert _handoff(app_mod._DESKTOP_REVEAL_SESSION, (FOLDER, "orbit-7c")) is True
        assert app_mod._reveal_in_finder(Path(f"/clients/{CANARY}/exports/usage.json")) is True
        assert app_mod._reveal_in_finder(Path(f"/clients/{CANARY}/settings.json"), label="settings.json") is True
    assert calls[0] == (FOLDER, FOLDER), calls
    assert lines == ["revealed the folder of session orbit-7c", "revealed usage.json", "revealed settings.json"], lines
    with _fake_appkit(fail=True) as calls, _switch(False), _log() as lines:
        assert _handoff(app_mod._DESKTOP_REVEAL_SESSION, (FOLDER, "orbit-7c")) is False
    assert lines == ["could not reveal the folder of session orbit-7c: OSError"], lines


def test_the_settings_reveals_log_no_path() -> None:
    app = app_mod.CCUsageWidgetApp.__new__(app_mod.CCUsageWidgetApp)
    with _switch(True), _log() as lines:
        app._on_reveal_settings(None)
        app._on_reveal_codex_accounts(None)
    assert lines == [f"reveal suppressed ({app_mod._NO_REVEAL_ENV}): settings.json",
                     f"reveal suppressed ({app_mod._NO_REVEAL_ENV}): codex_accounts.json"], lines


# ---------------------------------------------------------------------------
# the AppKit handlers and the theme's actions
# ---------------------------------------------------------------------------


@contextmanager
def _app() -> Iterator[tuple[Any, list[tuple[Any, Any]]]]:
    submitted: list[tuple[Any, Any]] = []
    app = app_mod.CCUsageWidgetApp(confirm=lambda *_a: False)
    real_submit = app._worker.submit
    app._worker.submit = lambda name, payload=None: submitted.append((name, payload))  # type: ignore[method-assign]
    try:
        yield app, submitted
    finally:
        app._worker.submit = real_submit  # type: ignore[method-assign]
        app._running = False
        app._worker.stop(timeout=2.0)


def _line() -> control.SessionLine:
    load = SessionLoad(pid=PID, start_us=START_US, name="orbit-7c", footprint=600 * MIB)
    return control.join_sessions((_row(),), SimpleNamespace(ok=True, sessions=(load,)), None,
                                 account_of=lambda _s: "", now=time.time())[0]


def test_the_row_action_sends_only_the_rows_identity() -> None:
    line = _line()
    assert themes.ThemeActions().session_open_folder(line) is None, "the default action does nothing"
    assert themes.ThemeActions().pick_worktree_root() is None
    with _app() as (app, submitted):
        app._theme_actions(app.snapshot()).session_open_folder(line)
        assert app._on_session_open_folder(replace(line, start_us=0)) is False
        assert app._on_session_open_folder(None) is False
    assert submitted == [("session_open_folder", (PID, START_US, SID))], submitted


def test_a_fresh_row_of_another_session_on_the_same_pid_and_start_shows_nothing() -> None:
    """The drawn row's session id goes with the click, and the worker reveals only a registry
    row with that pid, that start AND that session id (review O1). A process start agrees to
    within two seconds, so a registry row of another session with the same pid and start
    would otherwise have its folder shown under the clicked row's name. A drawn row with no
    session id sends nothing: nothing would tie the click to one session."""
    line = _line()
    with _app() as (app, submitted):
        assert app._on_session_open_folder(line) is True
    assert len(submitted) == 1, submitted
    other = _row(session_id="9a9a9a9a-2222-4000-8000-000000000777", cwd="/work/atlas")
    worker, _reads = _worker((other,))
    with _log() as lines:
        worker._handle_command(submitted[0])
    assert worker.take_desktop_requests() == (), "another session's folder must not be shown"
    assert _notes(worker) == ["Could not show the folder of orbit-7c: its process is another session now."], (
        _notes(worker))
    assert "/work/atlas" not in "\n".join(lines), lines
    # The same session, read again, is still shown: the id is a tie, not a new refusal.
    worker, _reads = _worker((other, _row()))
    worker._handle_command(submitted[0])
    assert worker.take_desktop_requests() == ((app_mod._DESKTOP_REVEAL_SESSION, (FOLDER, "orbit-7c")),)
    with _app() as (app, submitted):
        assert app._on_session_open_folder(replace(line, session_id="")) is False
    assert submitted == [], submitted


def test_the_folder_picker_stores_the_choice_and_a_cancel_changes_nothing() -> None:
    with _app() as (app, submitted):
        for cancelled in (None, "", "work/relative"):
            app._folder_picker = lambda value=cancelled: value
            with _log() as lines:
                assert app._on_pick_worktree_root() is False
            assert submitted == [], (cancelled, submitted)
            assert app.snapshot().settings["worktree_root"] == "", cancelled
        app._folder_picker = lambda: f"/clients/{CANARY}/repos"
        with _log() as lines:
            assert app._on_pick_worktree_root() is True
        assert submitted == [(app_mod._CMD_SET_SETTING, ("worktree_root", f"/clients/{CANARY}/repos"))], submitted
        assert app.snapshot().settings["worktree_root"] == f"/clients/{CANARY}/repos"
        assert lines == ["worktree root: chose repos"], lines
        # The theme's action waits for the menu to close before the modal panel opens.
        submitted.clear()
        app._theme_actions(app.snapshot()).pick_worktree_root()
        assert submitted == [], "nothing before the menu closes"
        for timer in list(getattr(app, "_after_menu_pending", [])):
            timer.callback(timer)
        assert submitted == [(app_mod._CMD_SET_SETTING, ("worktree_root", f"/clients/{CANARY}/repos"))], submitted


def test_a_root_whose_name_ends_in_a_space_is_stored_and_read_exactly() -> None:
    """macOS allows a folder name that ends in a space, and the owner's projects folder has
    one (review O2). A strip anywhere between the picker and the engine stores the sibling
    without the space, and the worktrees read walks that other folder if it exists. So the
    handler stores exactly what the picker gave, the settings rule reads it back unchanged,
    and the worker hands it on as stored; empty still means not set, a non-string is dropped."""
    chosen = "/synthetic/Projects "
    with _app() as (app, submitted):
        app._folder_picker = lambda: chosen
        with _log() as lines:
            assert app._on_pick_worktree_root() is True
        assert submitted == [(app_mod._CMD_SET_SETTING, ("worktree_root", chosen))], submitted
        assert app.snapshot().settings["worktree_root"] == chosen
    assert lines == ["worktree root: chose Projects "], "the log names the folder by its own name, space and all"
    from cc_usage_widget.contracts import normalize_worktree_root

    for raw in (chosen, " /synthetic/Projects", "/synthetic/Projects/", "/synthetic//Projects", "~/Projects "):
        # A hand-written ``~`` is the home folder, as 1.5.0 took it, trailing space kept.
        want = raw if raw.startswith("/") else os.path.expanduser(raw) if raw.startswith("~") else ""
        assert normalize_worktree_root(raw) == want, (raw, normalize_worktree_root(raw))
        assert normalize_settings({"worktree_root": raw})["worktree_root"] == want, raw
    assert normalize_settings({"worktree_root": ""})["worktree_root"] == ""
    assert normalize_settings({"worktree_root": 5})["worktree_root"] == ""
    worker, _reads = _worker(())
    stored: list[dict[str, Any]] = []
    roots: list[str] = []
    worker._persist_settings = stored.append
    worker._worktree_engine_factory = lambda root: roots.append(root)
    worker._worktree_process_dirs = lambda: []
    worker._worktree_job = None
    saved_start = worker._start_worktree_job
    worker._start_worktree_job = lambda root, sessions=(): roots.append(root)  # type: ignore[method-assign]
    try:
        worker._set_setting("worktree_root", chosen)
    finally:
        worker._start_worktree_job = saved_start  # type: ignore[method-assign]
    assert stored[-1]["worktree_root"] == chosen and roots == [chosen], (stored, roots)


def test_the_default_picker_opens_nothing_under_the_test_switch() -> None:
    opened: list[Any] = []
    fake = SimpleNamespace(NSOpenPanel=SimpleNamespace(openPanel=lambda: opened.append(1)))
    saved = sys.modules.get("AppKit")
    sys.modules["AppKit"] = fake  # type: ignore[assignment]
    try:
        with _switch(True), _log():
            assert app_mod._pick_folder() is None
    finally:
        if saved is None:
            sys.modules.pop("AppKit", None)
        else:
            sys.modules["AppKit"] = saved
    assert opened == []


def test_the_worker_starts_the_worktrees_read_again_on_a_new_root() -> None:
    worker, _reads = _worker(())
    synced: list[int] = []
    stored: list[dict[str, Any]] = []
    worker._worktrees_sync = lambda: synced.append(1)  # type: ignore[method-assign]
    worker._persist_settings = stored.append
    worker._set_setting("worktree_root", "/work/repos")
    assert synced == [1] and stored[-1]["worktree_root"] == "/work/repos", (synced, stored)


def test_the_settings_toggle_takes_the_three_switches_and_refuses_other_keys() -> None:
    with _app() as (app, submitted):
        for key in ("capacity_enabled", "notify_session_asking", "notify_thinking_dropped"):
            app._set_setting_from_theme(key, False)
            assert app.snapshot().settings[key] is False, key
        assert submitted == [(app_mod._CMD_SET_SETTING, ("capacity_enabled", False)),
                             (app_mod._CMD_SET_SETTING, ("notify_session_asking", False)),
                             (app_mod._CMD_SET_SETTING, ("notify_thinking_dropped", False))], submitted
        before = dict(app.snapshot().settings)
        with _log() as lines:
            app._set_setting_from_theme("no_such_setting", True)
        assert submitted[3:] == [] and app.snapshot().settings == before, submitted
        assert lines and "no_such_setting" in lines[0], lines


def test_capacity_off_and_on_from_the_panel_does_what_an_edit_of_settings_json_does() -> None:
    reading = SimpleNamespace(ok=True, sessions=(), machine=None)

    def fresh_worker() -> Any:
        worker, _reads = _worker(())
        worker._snapshot = replace(worker._snapshot, capacity=reading, queue=SimpleNamespace())
        worker._next_capacity = 5.0
        return worker

    by_panel, by_file = fresh_worker(), fresh_worker()
    disk: dict[str, Any] = dict(by_file._snapshot.settings)
    by_file._settings_store = SimpleNamespace(reload_if_changed=lambda: dict(disk))
    for on in (False, True):
        by_panel._set_setting("capacity_enabled", on)
        disk["capacity_enabled"] = on
        by_file._handle_external_wake(("settings",))
        for worker in (by_panel, by_file):
            assert worker._snapshot.settings["capacity_enabled"] is on
        if not on:
            assert by_panel._snapshot.capacity is None and by_file._snapshot.capacity is None
            assert by_panel._snapshot.queue is None and by_file._snapshot.queue is None
        assert by_panel._next_capacity == by_file._next_capacity == (0.0 if on else float("inf")), (
            on, by_panel._next_capacity, by_file._next_capacity)


def test_a_settings_wake_reads_the_shim_switch_again_and_publishes_a_change() -> None:
    """``bswap shim on|off`` sends a ``settings`` wake (review O4). The Settings Shim switch is
    drawn from the ownership probe, which is otherwise read again only every 300 s, so a wake
    that kept the cached answer left the switch wrong for up to five minutes. The wake drops
    that cache, and the worker publishes when the probe's answer changed; an unchanged answer
    on a wake that changed nothing else publishes nothing."""
    answers = [{"shim_active": True, "hooks_installed": True}]
    probes: list[int] = []

    def probe() -> dict[str, Any]:
        probes.append(1)
        return dict(answers[-1])

    worker, _reads = _worker(())
    published: list[Any] = []
    worker._publish = lambda snap, **_kw: (setattr(worker, "_snapshot", snap), published.append(snap))  # type: ignore[method-assign]
    worker._reload_disk_settings = lambda: None  # type: ignore[method-assign]
    worker._resolve_settings_store = lambda: None  # type: ignore[method-assign]
    worker.attach_ownership_env_probe(probe)
    worker._snapshot = replace(worker._snapshot, **worker._ownership_env_fields())
    assert worker._snapshot.shim_active is True and probes == [1]
    answers.append({"shim_active": False, "hooks_installed": True})  # bswap shim off, a second later
    worker._handle_external_wake(("settings",))
    assert probes == [1, 1], "the wake reads the probe again, not its 300-second cache"
    assert published and published[-1].shim_active is False, [getattr(p, "shim_active", None) for p in published]
    assert worker._snapshot.shim_active is False
    published.clear()
    worker._handle_external_wake(("settings",))
    assert published == [], "the same answer again is nothing a person can see change"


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
        print("NOT COLLECTED: " + ", ".join(orphans))
        return 1
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
