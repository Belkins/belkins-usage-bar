"""Wave 6, lane "cli": the gaps of the command line (SPEC-CAPACITY 18.3 and 18.4).

What each test defends, and why it matters:

* No colour code with ``NO_COLOR`` set or stdout not a terminal: an agent or a log reading the
  output gets escape codes as text otherwise.
* ``room.answer_for`` and ``bswap room --for``: a swarm asking "do 8 more fit" must not be told
  yes when one more fits; a heavy check must wait while one already waits for a lane or no slot
  is free; no queue is the session's answer, an unread queue or unread free slots are unknown; a
  bad scope is a usage error, never answered as another question.
* ``bswap sessions``: an unreported status is a dash, never "idle" (idle is a reading); a copied
  session names the session it was copied from when that one is listed.
* No launch record: nothing read it, so nothing writes ``launches.json`` and a launch goes
  through ``subprocess.run`` as it did before wave 6.
* ``bswap shim on|off`` wakes the panel.
* ``bswap handoff``: an ambiguous prefix or name launches nothing; the session's own note wins,
  a note named by time alone comes last and is flagged when the checkout is shared, another
  session's note is never taken; a relative ``--note`` is the caller's file in the preview and
  the prompt; the successor starts in the session's folder, and a folder that is not there
  starts nothing.
* The TUI's Capacity menu refreshes on a timer while it is open, and the timer stops when it
  closes.
* The SwiftBar plugin line and the ownership issue lines of ``bswap doctor``.
* ``bswap capacity``'s quota half from a fresh ``room.json`` (yes, tight and no), and its
  headline from ``themes.capacity_view``.

Every fixture is synthetic: temporary folders, @example.com addresses, made-up names. No process
is started, signalled or ended: launches go to recording stand-ins.

Run::

    CC_USAGE_WIDGET_NO_REVEAL=1 ~/.local/share/uv/tools/claude-swap/bin/python tests/test_cli_wave6.py
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import os
import plistlib
import re
import stat
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path
from types import SimpleNamespace
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")
os.environ.setdefault("CC_USAGE_WIDGET_HOME", tempfile.mkdtemp(prefix="cli-w6-home-"))

from cc_usage_widget import accounts as accounts_mod  # noqa: E402
from cc_usage_widget import bswap_cli, control, room  # noqa: E402
from cc_usage_widget import fleet as fleet_mod  # noqa: E402
from cc_usage_widget.capacity import CapacitySnapshot, Machine  # noqa: E402
from cc_usage_widget.contracts import VENDOR_CLAUDE, AccountRow  # noqa: E402
from cc_usage_widget.state import SettingsStore  # noqa: E402

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
GIB = 1024**3
NOW = 2_000_000.0


class _Skip(Exception):
    """Raised by a test whose optional dependency is missing: counted as a skip, never a pass."""


def _plain(text: str) -> str:
    return ANSI_RE.sub("", text)


@contextlib.contextmanager
def _patch_attrs(patches: list[tuple[Any, str, Any]]):
    saved = [(obj, name, getattr(obj, name)) for obj, name, _ in patches]
    for obj, name, val in patches:
        setattr(obj, name, val)
    try:
        yield
    finally:
        for obj, name, old in reversed(saved):
            setattr(obj, name, old)


@contextlib.contextmanager
def _env(values: dict[str, str | None]):
    saved = {k: os.environ.get(k) for k in values}
    for key, value in values.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value
    try:
        yield
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _run(fn: Any, *args: Any, **kw: Any) -> tuple[int, str]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        rc = fn(*args, **kw)
    return rc, buf.getvalue()


def _tmp() -> Path:
    return Path(tempfile.mkdtemp(prefix="cli-w6-"))


# ---------------------------------------------------------------------------
# 1. Colour: NO_COLOR or a stdout that is not a terminal prints no escape code
# ---------------------------------------------------------------------------


class _TtyBuffer(io.StringIO):
    """A stdout that says it is a terminal: the control case where colour must appear."""

    def isatty(self) -> bool:
        return True


_COLOUR_COMMANDS = (["room", "--help"], ["worktrees", "--help"], ["handoff", "--help"])
"""Three families: the agents' answer, the worktree list, the session handoff."""


def _main_output(argv: list[str], stream: io.StringIO) -> str:
    with _patch_attrs([(bswap_cli, "_maybe_print_update_notice", lambda _args: None)]):
        with contextlib.redirect_stdout(stream), contextlib.redirect_stderr(io.StringIO()):
            bswap_cli.main(list(argv))
    return stream.getvalue()


def test_no_color_or_a_pipe_prints_no_colour_code_in_three_families() -> None:
    """NO_COLOR (any value, the empty string too) or a stdout that is not a terminal: an agent
    reading `bswap room` and a log file must get words, not escape codes. The control (a terminal
    without NO_COLOR) proves the commands do colour, so the check can fail."""
    for argv in _COLOUR_COMMANDS:
        with _env({"NO_COLOR": None}):
            coloured = _main_output(argv, _TtyBuffer())
        assert "\x1b[" in coloured, (argv, "the control printed no colour: the check below proves nothing")
        for value in ("1", ""):
            with _env({"NO_COLOR": value}):
                out = _main_output(argv, _TtyBuffer())
            assert "\x1b" not in out, (argv, value, out[:200])
            assert _plain(coloured) == out, (argv, "NO_COLOR changed the words, not only the colour")
        with _env({"NO_COLOR": None}):
            piped = _main_output(argv, io.StringIO())
        assert "\x1b" not in piped, (argv, piped[:200])
    # One process, many calls: main() puts the constants back, so a later caller decides anew.
    assert bswap_cli.RESET == "\033[0m" and bswap_cli.ORANGE.startswith("\033["), (bswap_cli.RESET, bswap_cli.ORANGE)
    assert bswap_cli._xp_bar(0.5, 4).startswith(bswap_cli.ORANGE), bswap_cli._xp_bar(0.5, 4)


# ---------------------------------------------------------------------------
# 2. room.answer_for and bswap room --for
# ---------------------------------------------------------------------------


def _doc(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "schema": room.ROOM_SCHEMA, "written_at": NOW, "read_at": NOW, "verdict": "yes", "machine": "yes",
        "quota": "yes", "reasons": [], "headroom": 4, "wall_pct": 40, "sessions": 3, "helpers": 0,
        "queue": {"running": 1, "waiting": 0},
    }
    base.update(over)
    return base


def test_fanout_is_yes_only_when_n_fit_at_its_edges() -> None:
    """A swarm of N agents asks whether N more fit: yes only at headroom N or more, tight from one
    to N-1 (some fit, not all), no at zero. Told yes at N-1, the last agent tips the Mac into swap."""
    cases = [(0, "no", "no_headroom"), (1, "tight", "few_left"), (3, "tight", "few_left"), (4, "yes", None),
             (9, "yes", None)]
    for headroom, word, reason in cases:
        ans = room.answer_for(_doc(headroom=headroom), "fanout:4")
        assert ans["for"] == "fanout:4", ans
        assert (ans["machine"], ans["verdict"]) == (word, word), (headroom, ans)
        assert (reason in ans["reasons"]) if reason else ans["reasons"] == [], (headroom, ans["reasons"])
    one = room.answer_for(_doc(headroom=1), "fanout:1")
    assert one["machine"] == "yes", one
    big = room.answer_for(_doc(headroom=63), "fanout:64")
    assert big["machine"] == "tight", big


def test_fanout_with_no_headroom_read_is_unknown_and_never_lifts_a_no() -> None:
    """An unread headroom is unknown, never a guess; a scope only narrows: a machine that said no
    (swapping) stays no for any fan-out, however large the headroom figure."""
    unread = room.answer_for(_doc(headroom=None), "fanout:2")
    assert (unread["machine"], unread["verdict"]) == ("unknown", "unknown"), unread
    swapping = room.answer_for(_doc(machine="no", verdict="no", reasons=["swapping"], headroom=9), "fanout:2")
    assert (swapping["machine"], swapping["reasons"]) == ("no", ["swapping"]), swapping
    tight = room.answer_for(_doc(machine="tight", verdict="tight", reasons=["heat"], headroom=9), "fanout:2")
    assert tight["machine"] == "tight", tight
    full_accounts = room.answer_for(_doc(quota="no", verdict="no", headroom=9), "fanout:2")
    assert (full_accounts["machine"], full_accounts["verdict"]) == ("yes", "no"), full_accounts


def test_heavy_is_no_while_a_check_waits_and_no_queue_is_the_sessions_answer() -> None:
    """`heavy` asks whether one more heavy check may start: a check already waiting means its
    lane's slots are held, so no; so does a queue with no free slot. No queue at all (hq absent or
    switched off: null in room.json) says nothing, so the answer is the session's: refusing there
    would stall every heavy check on a Mac without hq."""
    full = room.answer_for(_doc(queue={"running": 2, "waiting": 1, "free": 2}), "heavy")
    assert (full["for"], full["machine"], full["verdict"]) == ("heavy", "no", "no"), full
    assert full["reasons"] == ["heavy_full"], full
    no_slot = room.answer_for(_doc(queue={"running": 4, "waiting": 0, "free": 0}), "heavy")
    assert (no_slot["machine"], no_slot["reasons"]) == ("no", ["heavy_full"]), no_slot
    room_left = room.answer_for(_doc(queue={"running": 2, "waiting": 0, "free": 1}), "heavy")
    assert (room_left["machine"], room_left["reasons"]) == ("yes", []), room_left
    no_queue = room.answer_for(_doc(queue=None), "heavy")
    assert (no_queue["machine"], no_queue["verdict"]) == ("yes", "yes"), no_queue
    tight = room.answer_for(_doc(machine="tight", verdict="tight", queue=None), "heavy")
    assert tight["machine"] == "tight", tight
    words = room.room_words(full, now=NOW)
    assert words[0] == "Room on this Mac: no (a heavy check is already waiting for a lane)", words


def test_heavy_is_unknown_when_the_queue_or_its_free_slots_were_not_read() -> None:
    """An installed, switched-on queue that could not be read is not "no queue": it may be full.
    And zero waiting is not a free lane: every slot can be held while nobody has queued yet. So an
    unread queue, or running checks in lanes whose size nobody read (free null), is unknown, never
    the session's yes; an idle queue (nothing running, nothing waiting) has every lane free."""
    unread = room.answer_for(_doc(queue={"running": None, "waiting": None, "free": None}), "heavy")
    assert (unread["machine"], unread["verdict"]) == ("unknown", "unknown"), unread
    assert unread["reasons"] == ["heavy_unread"], unread
    busy_unsized = room.answer_for(_doc(queue={"running": 2, "waiting": 0, "free": None}), "heavy")
    assert (busy_unsized["machine"], busy_unsized["verdict"]) == ("unknown", "unknown"), busy_unsized
    assert busy_unsized["reasons"] == ["heavy_unsized"], busy_unsized
    idle = room.answer_for(_doc(queue={"running": 0, "waiting": 0, "free": None}), "heavy")
    assert (idle["machine"], idle["verdict"], idle["reasons"]) == ("yes", "yes", []), idle
    # A scope only narrows: an unknown queue never lifts the machine's no.
    swapping = room.answer_for(_doc(machine="no", verdict="no", reasons=["swapping"],
                                    queue={"running": None, "waiting": None, "free": None}), "heavy")
    assert (swapping["machine"], swapping["reasons"]) == ("no", ["swapping"]), swapping
    # Through the file and the command: the exit status is 4 (unknown), never 0.
    path = _room_file(queue={"running": None, "waiting": None, "free": None})
    rc, out = _run(bswap_cli._cmd_room, ["--for", "heavy"], path=path, clock=lambda: NOW + 5)
    assert rc == 4, (rc, out)
    assert "heavy-check queue was not read" in _plain(out) and "heavy checks not read" in _plain(out), out
    path = _room_file(queue={"running": 3, "waiting": 0})  # a file from before `free`: sizes unknown
    rc, out = _run(bswap_cli._cmd_room, ["--for", "heavy"], path=path, clock=lambda: NOW + 5)
    assert rc == 4 and "size is not known" in _plain(out), (rc, out)


def test_session_is_todays_answer_and_bad_scopes_are_refused() -> None:
    """`session` adds only the `for` key; anything that is not one of the three scopes raises,
    so it can never be answered as a different question. No fresh answer is unknown everywhere."""
    doc = _doc(machine="tight", verdict="tight", reasons=["few_left"], headroom=1)
    same = room.answer_for(doc, "session")
    assert same == {**doc, "for": "session"}, same
    for scope in ("heavy", "fanout:3", "session"):
        ans = room.answer_for(None, scope)
        assert (ans["machine"], ans["verdict"], ans["for"]) == ("unknown", "unknown", scope), ans
    for bad in ("fanout:0", "fanout:65", "fanout:03", "fanout:+3", "fanout:", "fanout", "Heavy", "sessions",
                " heavy", "fanout:3 ", "", None, 3):
        try:
            room.answer_for(doc, bad)  # type: ignore[arg-type]
        except ValueError:
            continue
        raise AssertionError(f"scope {bad!r} was answered")


def _room_file(**over: Any) -> str:
    path = _tmp() / "room.json"
    path.write_text(json.dumps(_doc(**over)), encoding="utf-8")
    return str(path)


def test_bswap_room_for_exits_by_the_scoped_machine_half() -> None:
    """The exit status is what an agent acts on: 0 yes, 2 tight, 3 no, 4 unknown, by the scoped
    half; --json carries `for`; a bad scope is a usage error (1, since 2 means tight)."""
    path = _room_file(headroom=3, queue={"running": 2, "waiting": 1, "free": 0})
    clock = lambda: NOW + 5  # noqa: E731
    expected = {"session": 0, "fanout:3": 0, "fanout:4": 2, "heavy": 3}
    for scope, status in expected.items():
        rc, out = _run(bswap_cli._cmd_room, ["--for", scope], path=path, clock=clock)
        assert rc == status, (scope, rc, out)
        assert re.search(r"^  asked for: ", _plain(out), re.MULTILINE), out
        rc_json, out_json = _run(bswap_cli._cmd_room, [f"--for={scope}", "--json"], path=path, clock=clock)
        assert rc_json == status and json.loads(out_json)["for"] == scope, (scope, out_json)
    rc, out = _run(bswap_cli._cmd_room, ["--for", "fanout:4"], path=path, clock=clock)
    assert "asked for: 4 more agents at once" in out, out
    stale_rc, _ = _run(bswap_cli._cmd_room, ["--for", "fanout:1"], path=path, clock=lambda: NOW + 600)
    assert stale_rc == 4, stale_rc
    for bad in (["--for", "fanout:65"], ["--for"], ["--for=everything"]):
        rc, out = _run(bswap_cli._cmd_room, bad, path=path, clock=clock)
        assert rc == 1 and "--for" in out, (bad, rc, out)


def test_bswap_room_without_for_is_byte_for_byte_todays() -> None:
    """Nothing changes for an agent that does not ask --for: the same lines, the same JSON."""
    path = _room_file(headroom=3, wall_pct=40, queue={"running": 2, "waiting": 1})
    rc, out = _run(bswap_cli._cmd_room, [], path=path, clock=lambda: NOW + 5)
    assert rc == 0, out
    assert out == (
        "Room on this Mac: yes\n"
        "  room for 3 more by free memory · compressed memory at 40% of what macOS allows\n"
        "  whole answer yes · machine yes · accounts yes\n"
        "  3 sessions · 0 helpers · heavy checks 2 running, 1 waiting\n"
        "  answered 5 s ago\n"
    ), out
    rc, out = _run(bswap_cli._cmd_room, ["--json"], path=path, clock=lambda: NOW + 5)
    assert rc == 0 and "for" not in json.loads(out), out


# ---------------------------------------------------------------------------
# 3. bswap sessions, the launch record, bswap shim
# ---------------------------------------------------------------------------


def _row(slot: int, alias: str, *, is_active: bool = False, five_hour_pct: float = 10.0) -> AccountRow:
    return AccountRow(slot=slot, alias=alias, email=f"{alias}@example.com", is_active=is_active,
                      five_hour_pct=five_hour_pct, seven_day_pct=20.0, plan_type="claude_max_20x",
                      vendor=VENDOR_CLAUDE)


class _FakeAccountSource:
    def __init__(self, rows: list[AccountRow]) -> None:
        self._rows = list(rows)

    def refresh(self, *, force: bool = False) -> None:
        _ = force

    def rows(self) -> tuple[AccountRow, ...]:
        return tuple(self._rows)

    def active(self) -> AccountRow | None:
        return next((r for r in self._rows if r.is_active), None)

    def sentinels(self) -> dict[int, str]:
        return {}

    def switch_to(self, target: str) -> bool:
        raise AssertionError(f"a test switched the login to {target}")


def _sess(pid: int, sid: str, cwd: str, *, name: str = "", status: str = "busy", parent: str = "",
          **flags: Any) -> SimpleNamespace:
    base: dict[str, Any] = dict(
        pid=pid, cwd=cwd, name=name, status=status, slot=1, pinned=True, owner_slot=1, owner_account_slot=1,
        org_shifted=False, latched_credits=False, hit_rate_limit=False, session_id=sid, account_shifted=False,
        awaiting_account_choice=False, thinking_dropped=False, entrypoint="cli", parent_session_id=parent,
    )
    base.update(flags)
    return SimpleNamespace(**base)


def _sessions_output(sessions: tuple[Any, ...]) -> str:
    rows = [_row(1, "pat", is_active=True)]
    with tempfile.TemporaryDirectory() as td, _patch_attrs([
        (bswap_cli, "_backup_dir", lambda: Path(td)),
        (bswap_cli, "_print_banner", lambda: None),
        (bswap_cli, "_fable_guard_enabled", lambda: False),
        (accounts_mod, "create_account_source", lambda *a, **kw: _FakeAccountSource(rows)),
        (fleet_mod, "account_identities", lambda bdir: {1: ("pat@example.com", "org-a")}),
        (fleet_mod, "collect", lambda **kw: fleet_mod.FleetSnapshot(sessions=sessions)),
    ]):
        rc, out = _run(bswap_cli._cmd_sessions, [])
    assert rc == 0, out
    return _plain(out)


def test_sessions_prints_a_dash_for_an_unreported_status_and_the_copied_from_name() -> None:
    """A status the session did not report is a dash: "idle" would claim a reading nobody made,
    and a busy session would read as safe to disturb. A copied session says which listed session
    it was copied from; a parent not on the list, or the row itself, names nothing."""
    out = _sessions_output((
        _sess(4101, "sid-orbit-7c", "/work/orbit", name="orbit-7c", status=""),
        _sess(4102, "sid-vega-2", "/work/vega", name="vega-2", status="busy", parent="sid-orbit-7c"),
        _sess(4103, "sid-lyra-5", "/work/lyra", name="", status="idle", parent="sid-gone-1"),
        _sess(4104, "sid-self-9", "/work/self", name="self-9", status="busy", parent="sid-self-9"),
    ))
    lines = out.splitlines()
    orbit = next(ln for ln in lines if "PID 4101" in ln)
    assert "[-      ]" in orbit and "idle" not in orbit, orbit
    lyra = next(ln for ln in lines if "PID 4103" in ln)
    assert "[idle   ]" in lyra, lyra
    vega_at = next(i for i, ln in enumerate(lines) if "PID 4102" in ln)
    assert lines[vega_at + 1].strip() == "copied from orbit-7c", lines[vega_at: vega_at + 2]
    assert out.count("copied from") == 1, out


def test_a_copied_session_whose_parent_has_no_name_is_named_by_its_folder() -> None:
    """The list prints a session by its folder's name; a nameless parent is called the same way."""
    out = _sessions_output((
        _sess(4201, "sid-a", "/work/orbit", name="", status="busy"),
        _sess(4202, "sid-b", "/work/vega", name="vega-2", status="busy", parent="sid-a"),
    ))
    assert "copied from orbit" in out, out


def test_real_session_rows_from_the_fleet_name_their_parent() -> None:
    """The rows lane's own SessionRow, made by the fleet's record reader with the parent id it
    reads from a transcript head (SPEC-CAPACITY 18.1), reaches `bswap sessions` with no stand-in:
    the copied row names its listed parent, and the parent names nothing."""
    def real(pid: int, sid: str, cwd: str, name: str, parent: str | None) -> fleet_mod.SessionRow:
        record = {"pid": pid, "cwd": cwd, "name": name, "status": "busy", "sessionId": sid, "entrypoint": "cli"}
        return fleet_mod._row_from_record(record, slot=1, pinned=True, parent_session_id=parent)

    orbit = real(4301, "sid-orbit-7c", "/work/orbit", "orbit-7c", None)
    vega = real(4302, "sid-vega-2", "/work/vega", "vega-2", "sid-orbit-7c")
    assert type(vega) is fleet_mod.SessionRow and vega.parent_session_id == "sid-orbit-7c", vega
    out = _sessions_output((orbit, vega))
    lines = out.splitlines()
    vega_at = next(i for i, ln in enumerate(lines) if "PID 4302" in ln)
    assert lines[vega_at + 1].strip() == "copied from orbit-7c", lines[vega_at: vega_at + 2]
    assert out.count("copied from") == 1, out


def test_no_launch_record_is_kept_and_a_launch_goes_through_subprocess_run() -> None:
    """Wave 6 wrote ``launches.json`` on every pinned launch, but nothing in the package read it,
    and two launches at once lost one entry (both reviews, C4). A session becomes a row only once
    its registry record exists, and that record names its profile, so the record served no
    reader. It is gone: no writer, no reader, and a launch takes the one path it took before the
    wave, ``subprocess.run`` with the child's environment (and the successor's folder)."""
    for name in ("_record_launch", "_read_launches", "_launches_path", "_launch_and_record", "LAUNCHES_MAX",
                 "LAUNCHES_FILE"):
        assert not hasattr(bswap_cli, name), name
    package = Path(bswap_cli.__file__).resolve().parent
    for source in sorted(package.rglob("*.py")):
        assert "launches.json" not in source.read_text(encoding="utf-8"), source.name
    calls, _switched = _claude_launches([_row(1, "pat", is_active=True, five_hour_pct=88.0),
                                         _row(2, "kim", five_hour_pct=15.0)], [])
    assert len(calls) == 1 and calls[0][0][:3] == ["/fake/cswap", "run", "2"], calls
    assert set(calls[0][1]) <= {"env"}, "a plain launch passes the environment and no folder"
    assert list(calls[0][2]) == [], "the launch wrote a file into the data folder"


class _SwitchingSource(_FakeAccountSource):
    """Records a login switch instead of refusing it; the switch itself changes nothing."""

    def __init__(self, rows: list[AccountRow]) -> None:
        super().__init__(rows)
        self.switched: list[str] = []

    def switch_to(self, target: str) -> bool:
        self.switched.append(str(target))
        return True


def _claude_launches(rows: list[AccountRow], argv: list[str]) -> tuple[list[tuple[Any, ...]], list[str]]:
    """Run `bswap claude` with a recording stand-in for ``subprocess.run``: ``[(cmd, kwargs,
    files in the data folder afterwards)]`` and the login switches made."""
    launched: list[tuple[list[str], dict[str, Any]]] = []
    src = _SwitchingSource(rows)

    def fake_run(cmd: list[str], **kw: Any) -> SimpleNamespace:
        launched.append((list(cmd), dict(kw)))
        return SimpleNamespace(returncode=0)

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "sessions").mkdir()
        data = root / "data"
        data.mkdir()
        store = SettingsStore(path=root / "settings.json")
        store.load()
        with _env({"CC_USAGE_WIDGET_SESSIONS_DIR": str(root / "sessions")}), _patch_attrs([
            (bswap_cli, "_find_cswap", lambda: Path("/fake/cswap")),
            (bswap_cli, "_backup_dir", lambda: root),
            (bswap_cli, "_widget_settings_store", lambda: store),
            (bswap_cli, "_notify_panel_wake", lambda scopes: None),
            (bswap_cli, "_data_home", lambda: data),
            (subprocess, "run", fake_run),
            (accounts_mod, "create_account_source", lambda *a, **kw: src),
            (accounts_mod, "record_cli_switch_marker", lambda *a, **kw: None),
            (fleet_mod, "account_identities", lambda bdir: {r.slot: (r.email, "org-a") for r in rows}),
            (fleet_mod, "detect_workspace_owner_slot", lambda *a, **kw: (None, False)),
        ]):
            rc, out = _run(bswap_cli._cmd_claude_session, argv)
            assert rc == 0, out
        files = sorted(p.name for p in data.iterdir())
    return [(cmd, kw, files) for cmd, kw in launched], src.switched


def test_bswap_claude_still_picks_the_slot_and_moves_the_login_as_before() -> None:
    """The launch path lost its record, not its choices: the default login over admission sends
    the launch to the standby; asking for the default login with a healthy standby moves the
    login first; with no healthy standby the launch follows the default login. No file is left."""
    calls, switched = _claude_launches([_row(1, "pat", is_active=True, five_hour_pct=88.0),
                                        _row(2, "kim", five_hour_pct=15.0)], [])
    assert calls[-1][0][:3] == ["/fake/cswap", "run", "2"] and switched == [], calls
    calls, switched = _claude_launches([_row(1, "pat", is_active=True), _row(2, "kim")], ["1"])
    assert switched == ["2"] and calls[-1][0][:3] == ["/fake/cswap", "run", "1"], calls
    calls, switched = _claude_launches([_row(1, "pat", is_active=True), _row(2, "kim", five_hour_pct=99.0)], ["1"])
    assert switched == [] and calls[-1][0][:3] == ["/fake/cswap", "run", "1"], calls
    assert all(files == [] for _cmd, _kw, files in calls), calls


def test_shim_on_and_off_wake_the_panel() -> None:
    """The panel shows whether the shims are on; it learns of a change at once, as it does from
    every other changing command, instead of at its next refresh."""
    woke: list[tuple[str, ...]] = []
    shims = _tmp() / "shims"
    with _patch_attrs([
        (bswap_cli, "SHIMS_DIR", shims),
        (bswap_cli, "_notify_panel_wake", lambda scopes, **_kw: woke.append(tuple(scopes))),
        (bswap_cli, "_preferred_panel_python", lambda _d: "/usr/bin/python3"),
    ]):
        rc, _out = _run(bswap_cli._cmd_shim, ["on"])
        assert rc == 0 and woke == [("settings",)], woke
        assert (shims / "claude").exists()
        rc, _out = _run(bswap_cli._cmd_shim, ["off"])
        assert rc == 0 and woke == [("settings",), ("settings",)], woke
        rc, _out = _run(bswap_cli._cmd_shim, ["status"])
        assert woke == [("settings",), ("settings",)], "a read-only status woke the panel"


# ---------------------------------------------------------------------------
# 4. bswap handoff
# ---------------------------------------------------------------------------


@contextlib.contextmanager
def _handoff_world(sessions_of: Any):
    """A temporary repository with a git folder, a recording launch stand-in and fake accounts."""
    rows = [_row(1, "pat", is_active=True, five_hour_pct=88.0), _row(2, "kim", five_hour_pct=15.0)]
    with tempfile.TemporaryDirectory() as td:
        root = Path(td).resolve()
        repo = root / "orbit"
        (repo / ".git").mkdir(parents=True)
        (root / "sessions").mkdir()
        handoffs = root / "handoffs"
        handoffs.mkdir()
        store = SettingsStore(path=root / "settings.json")
        store.load()
        launched: list[tuple[list[str], dict[str, Any]]] = []

        def fake_run(cmd: list[str], **kw: Any) -> SimpleNamespace:
            launched.append((list(cmd), dict(kw)))
            return SimpleNamespace(returncode=0)

        sessions = sessions_of(repo)
        with _env({"CC_USAGE_WIDGET_SESSIONS_DIR": str(root / "sessions")}), _patch_attrs([
            (bswap_cli, "_find_cswap", lambda: Path("/fake/cswap")),
            (bswap_cli, "_backup_dir", lambda: root),
            (bswap_cli, "_widget_settings_store", lambda: store),
            (bswap_cli, "_notify_panel_wake", lambda scopes: None),
            (bswap_cli, "_handoff_notes_dir", lambda: handoffs),
            (accounts_mod, "create_account_source", lambda *a, **kw: _FakeAccountSource(rows)),
            (accounts_mod, "record_cli_switch_marker", lambda *a, **kw: None),
            (fleet_mod, "account_identities", lambda bdir: {r.slot: (r.email, "org-a") for r in rows}),
            (fleet_mod, "collect", lambda **kw: fleet_mod.FleetSnapshot(sessions=tuple(sessions))),
            (fleet_mod, "detect_workspace_owner_slot", lambda *a, **kw: (None, False)),
            (subprocess, "run", fake_run),
        ]):
            yield SimpleNamespace(root=root, repo=repo, handoffs=handoffs, launched=launched)


def _two(repo: Path) -> list[Any]:
    return [
        _sess(4301, "sid-orbit-7c", str(repo), name="orbit-7c", status="idle", pinned=False),
        _sess(4302, "sid-orbit-9d", str(repo), name="orbit-9d", status="idle", pinned=False),
    ]


def test_an_ambiguous_prefix_or_name_launches_nothing_and_names_the_candidates() -> None:
    """Two sessions answer to `sid-orbit`: launching either one could hand the other's work on.
    The command refuses with both names, and an exact id still picks its session."""
    with _handoff_world(_two) as w:
        note = w.repo / ".git" / "belkins-handoff-20261205-0900.md"
        note.write_text("## Next Step\nShip it.\n", encoding="utf-8")
        rc, out = _run(bswap_cli._cmd_handoff, ["sid-orbit"], confirm=lambda _q: True)
        out = _plain(out)
        assert rc == 2 and w.launched == [], (rc, w.launched)
        assert "matches 2 sessions" in out and "orbit-7c  sid-orbit-7c" in out and "orbit-9d  sid-orbit-9d" in out, out
        rc, out = _run(bswap_cli._cmd_handoff, ["orbit"], confirm=lambda _q: True)
        assert rc == 2 and w.launched == [], (rc, out)
        rc, out = _run(bswap_cli._cmd_handoff, ["sid-orbit-9d"], confirm=lambda _q: True)
        assert rc == 0 and len(w.launched) == 1, (rc, out)


def test_a_shared_session_name_or_a_name_that_is_another_sessions_folder_is_ambiguous() -> None:
    """Two more ways one word names two sessions (first review): the same session name in two
    folders, and a session's name that is another session's folder name. Either could hand the
    wrong session's work on, so both are refused with the candidates and nothing starts."""
    def same_name(repo: Path) -> list[Any]:
        other = repo.parent / "vega"
        other.mkdir()
        return [_sess(4501, "sid-a1", str(repo), name="lyra-5", status="idle", pinned=False),
                _sess(4502, "sid-b2", str(other), name="lyra-5", status="idle", pinned=False)]

    with _handoff_world(same_name) as w:
        note = w.root / "plan.md"
        note.write_text("## Next Step\nGo.\n", encoding="utf-8")
        rc, out = _run(bswap_cli._cmd_handoff, ["lyra-5", "--note", str(note)], confirm=lambda _q: True)
        out = _plain(out)
        assert rc == 2 and w.launched == [], (rc, out)
        assert "lyra-5  sid-a1" in out and "lyra-5  sid-b2" in out, out

    def name_is_a_folder(repo: Path) -> list[Any]:
        other = repo.parent / "vega"
        other.mkdir()
        return [_sess(4601, "sid-c3", str(repo), name="vega", status="idle", pinned=False),
                _sess(4602, "sid-d4", str(other), name="nova-1", status="idle", pinned=False)]

    with _handoff_world(name_is_a_folder) as w:
        note = w.root / "plan.md"
        note.write_text("## Next Step\nGo.\n", encoding="utf-8")
        rc, out = _run(bswap_cli._cmd_handoff, ["vega", "--note", str(note)], confirm=lambda _q: True)
        out = _plain(out)
        assert rc == 2 and w.launched == [], (rc, out)
        assert "vega  sid-c3" in out and "nova-1  sid-d4" in out, out


def test_the_sessions_own_note_wins_and_another_sessions_note_is_never_taken() -> None:
    """Two sessions in one repository each write a note. A successor must follow its own plan:
    its id-named note in the git folder, else its id-named note in ~/.claude/handoffs/, else a
    note named by time alone (the older skill's), and never a note whose name carries another
    session's id, however new (second reader C1: B's git note was handed to A while A's own
    note sat in the home folder)."""
    with _handoff_world(_two) as w:
        git = w.repo / ".git"
        own = git / "belkins-handoff-sid-orbit-7c-20261205-0900.md"
        own.write_text("## Next Step\nOur plan.\n", encoding="utf-8")
        other = git / "belkins-handoff-sid-orbit-9d-20261205-1000.md"
        other.write_text("## Next Step\nTheir plan.\n", encoding="utf-8")
        os.utime(own, (1_000, 1_000))
        assert bswap_cli._discover_handoff_note(w.repo, "sid-orbit-7c", notes_dir=w.handoffs) == own
        rc, out = _run(bswap_cli._cmd_handoff, ["sid-orbit-7c"], confirm=lambda _q: True)
        assert rc == 0, out
        assert w.launched[-1][0][-1] == f"Read {own}. Continue from Next step.", w.launched
        # The reader's case: A's own note only in the home folder, B's in git. A gets its own.
        own.unlink()
        home_own = w.handoffs / "belkins-handoff-sid-orbit-7c-20261205-0800.md"
        home_own.write_text("## Next Step\nOur plan, from home.\n", encoding="utf-8")
        os.utime(home_own, (500, 500))
        assert bswap_cli._discover_handoff_note(w.repo, "sid-orbit-7c", notes_dir=w.handoffs) == home_own
        # A note named by time alone serves only after both of the session's own places.
        stamped = git / "belkins-handoff-20261205-1100.md"
        stamped.write_text("## Next Step\nSomeone's plan.\n", encoding="utf-8")
        assert bswap_cli._discover_handoff_note(w.repo, "sid-orbit-7c", notes_dir=w.handoffs) == home_own
        home_own.unlink()
        assert bswap_cli._discover_handoff_note(w.repo, "sid-orbit-7c", notes_dir=w.handoffs) == stamped
        # Another session's id-named note is never taken, not even with nothing else there.
        stamped.unlink()
        assert bswap_cli._discover_handoff_note(w.repo, "sid-orbit-7c", notes_dir=w.handoffs) is None
        assert bswap_cli._discover_handoff_note(w.repo, "sid-lyra-1", notes_dir=w.handoffs) is None
        rc, out = _run(bswap_cli._cmd_handoff, ["sid-orbit-7c"], confirm=lambda _q: True)
        assert len(w.launched) == 1 and "Their plan" not in out, (w.launched, out)


def _handoff_asked(argv: list[str]) -> tuple[int, str, list[str]]:
    """Run handoff, recording what was printed by the time the question was asked."""
    buf = io.StringIO()
    asked: list[str] = []

    def confirm(_q: str) -> bool:
        asked.append(_plain(buf.getvalue()))
        return True

    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        rc = bswap_cli._cmd_handoff(argv, confirm=confirm)
    return rc, _plain(buf.getvalue()), asked


def test_a_note_named_by_time_alone_is_flagged_when_two_sessions_share_the_checkout() -> None:
    """The older skill names a git-folder note by time alone, so two sessions in one checkout
    write notes nobody can tell apart. When such a note is taken and more than one live session
    works in that checkout, the person is told before the question that the note is not tied to
    a session; with one session there, the note can only be its own and nothing is said."""
    flag = "not tied to a session"
    with _handoff_world(_two) as w:
        (w.repo / ".git" / "belkins-handoff-20261205-0900.md").write_text("## Next Step\nGo.\n", encoding="utf-8")
        rc, out, asked = _handoff_asked(["sid-orbit-7c"])
        assert rc == 0 and len(asked) == 1, (rc, out)
        assert asked[0].count(flag) == 1, asked[0]
        assert asked[0].index(flag) > asked[0].index("Handoff note"), asked[0]

    def one(repo: Path) -> list[Any]:
        return [_sess(4401, "sid-orbit-7c", str(repo), name="orbit-7c", status="idle", pinned=False),
                _sess(4402, "sid-vega-2", str(repo.parent), name="vega-2", status="idle", pinned=False)]

    with _handoff_world(one) as w:
        (w.repo / ".git" / "belkins-handoff-20261205-0900.md").write_text("## Next Step\nGo.\n", encoding="utf-8")
        rc, out, asked = _handoff_asked(["sid-orbit-7c"])
        assert rc == 0 and asked and flag not in asked[0], asked
    with _handoff_world(_two) as w:
        (w.repo / ".git" / "belkins-handoff-sid-orbit-7c-20261205-0900.md").write_text("## Next Step\nGo.\n",
                                                                                     encoding="utf-8")
        rc, out, asked = _handoff_asked(["sid-orbit-7c"])
        assert rc == 0 and asked and flag not in asked[0], "an id-named note was flagged"


def test_a_relative_note_is_the_callers_file_in_the_preview_and_the_prompt() -> None:
    """`--note notes.md` typed in checkout A for a session in checkout B: the preview showed A's
    file while the successor, started in B, read B's (second reader C2). The note is made
    absolute from the caller's folder once, so the file shown is the file followed."""
    with _handoff_world(lambda repo: [_sess(4701, "sid-orbit-7c", str(repo), name="orbit-7c", status="idle",
                                            pinned=False)]) as w:
        caller = w.root / "caller"
        caller.mkdir()
        (caller / "notes.md").write_text("## Next Step\nThe caller's plan.\n", encoding="utf-8")
        (w.repo / "notes.md").write_text("## Next Step\nThe session folder's plan.\n", encoding="utf-8")
        here = os.getcwd()
        os.chdir(caller)
        try:
            rc, out, asked = _handoff_asked(["sid-orbit-7c", "--note", "notes.md"])
        finally:
            os.chdir(here)
        assert rc == 0, out
        assert "The caller's plan." in asked[0] and "session folder's plan" not in asked[0], asked
        expected = (caller / "notes.md").resolve()
        assert w.launched[-1][0][-1] == f"Read {expected}. Continue from Next step.", w.launched
        assert w.launched[-1][1].get("cwd") == str(w.repo), w.launched


def test_a_session_whose_folder_is_not_there_starts_nothing() -> None:
    """A matched session with no folder, a folder that is gone (an unmounted volume) or a file
    where the folder was: the successor used to start in the caller's folder, on another
    project's files (both reviews, C3). It is refused in one sentence and nothing starts."""
    for folder in ("", "gone", "file"):
        def sessions(repo: Path, folder: str = folder) -> list[Any]:
            if folder == "file":
                (repo.parent / "file").write_text("x", encoding="utf-8")
            cwd = "" if not folder else str(repo.parent / folder)
            return [_sess(4801, "sid-orbit-7c", cwd, name="orbit-7c", status="idle", pinned=False)]

        with _handoff_world(sessions) as w:
            note = w.root / "plan.md"
            note.write_text("## Next Step\nGo.\n", encoding="utf-8")
            rc, out, asked = _handoff_asked(["sid-orbit-7c", "--note", str(note), "--yes"])
            assert rc == 1 and w.launched == [] and asked == [], (folder, rc, w.launched)
            assert "folder is not there" in out and "nothing was started" in out, (folder, out)
            assert str(w.root) not in out, (folder, out)


def test_the_successor_starts_in_the_matched_sessions_folder() -> None:
    """The successor works on the handed-off session's files: it starts in that session's folder,
    while bswap itself (and the caller's shell) stays where it was."""
    def one(repo: Path) -> list[Any]:
        return [_sess(4401, "sid-orbit-7c", str(repo), name="orbit-7c", status="idle", pinned=False)]

    with _handoff_world(one) as w:
        (w.repo / ".git" / "belkins-handoff-20261205-0900.md").write_text("## Next Step\nGo.\n", encoding="utf-8")
        here = os.getcwd()
        rc, out = _run(bswap_cli._cmd_handoff, ["sid-orbit-7c"], confirm=lambda _q: True)
        assert rc == 0, out
        assert w.launched and w.launched[-1][1].get("cwd") == str(w.repo), w.launched
        assert os.getcwd() == here, "the caller's folder moved"


# ---------------------------------------------------------------------------
# 5. bswap doctor: the SwiftBar plugin line and the ownership issues
# ---------------------------------------------------------------------------


def test_the_swiftbar_plugin_is_found_where_its_installer_put_it_and_no_path_is_shown() -> None:
    """The plugin's installer uses SwiftBar's PluginDirectory, else ~/.swiftbar. The view names
    the plugin's own file and never a folder: a PluginDirectory such as ~/Clients/<project> names
    a person's client (second reader D1), and the doctor's line and JSON both carry the view."""
    home = _tmp()
    assert bswap_cli._swiftbar_plugin_view(home) == {"installed": False, "file": None}
    (home / ".swiftbar").mkdir()
    (home / ".swiftbar" / "claude-capacity.10s.sh").write_text("#!/bin/bash\n", encoding="utf-8")
    found = {"installed": True, "file": "claude-capacity.10s.sh"}
    assert bswap_cli._swiftbar_plugin_view(home) == found
    (home / ".swiftbar" / "claude-capacity.10s.sh").unlink()
    prefs = home / "Library" / "Preferences"
    prefs.mkdir(parents=True)
    chosen = home / "Clients" / "orbit-private"
    chosen.mkdir(parents=True)
    (chosen / "claude-capacity.10s.sh").write_text("#!/bin/bash\n", encoding="utf-8")
    with open(prefs / "com.ameba.SwiftBar.plist", "wb") as fh:
        plistlib.dump({"PluginDirectory": str(chosen)}, fh)
    view = bswap_cli._swiftbar_plugin_view(home)
    assert view == found, view
    elsewhere = _tmp()
    (elsewhere / "claude-capacity.10s.sh").write_text("#!/bin/bash\n", encoding="utf-8")
    with open(prefs / "com.ameba.SwiftBar.plist", "wb") as fh:
        plistlib.dump({"PluginDirectory": str(elsewhere)}, fh)
    assert bswap_cli._swiftbar_plugin_view(home) == found
    line = bswap_cli._swiftbar_plugin_line(view)
    assert line == ("The earlier SwiftBar capacity plugin is still installed; the panel's Capacity replaces it. "
                    "Remove claude-capacity.10s.sh from SwiftBar's plugin folder (SwiftBar's menu opens it)."), line
    for secret in ("Clients", "orbit-private", str(home), str(elsewhere), "~/", "rm "):
        assert secret not in line and secret not in json.dumps(view), (secret, line, view)


def test_ownership_kinds_count_with_slot_numbers_only() -> None:
    """Sessions that moved account, ask which account to use, or run without their thinking each
    need the person; each kind is one line and one issue, with counts and slot numbers only."""
    rows = [
        _sess(1, "a", "/work/orbit", name="orbit-7c", slot=3, account_shifted=True),
        _sess(2, "b", "/work/vega", name="vega-2", slot=2, account_shifted=True),
        _sess(3, "c", "/work/lyra", name="lyra-5", slot=2, account_shifted=True, thinking_dropped=True),
        _sess(4, "d", "/work/nova", name="nova-1", slot=None, awaiting_account_choice=True),
    ]
    kinds = bswap_cli._doctor_ownership_kinds(rows)
    assert kinds == {
        "account_shifted": {"count": 3, "slots": [2, 3]},
        "asking": {"count": 1, "slots": []},
        "thinking_dropped": {"count": 1, "slots": [2]},
    }, kinds
    assert bswap_cli._doctor_ownership_lines(kinds) == [
        "3 sessions moved to another account (slots #2, #3)",
        "1 session is asking which account to use",
        "1 session is running without their thinking (slot #2)",
    ]
    calm = bswap_cli._doctor_ownership_kinds([_sess(5, "e", "/work/orbit")])
    assert bswap_cli._doctor_ownership_lines(calm) == [], calm
    text = json.dumps(kinds) + " ".join(bswap_cli._doctor_ownership_lines(kinds))
    for secret in ("orbit", "vega", "/work", "lyra", "nova"):
        assert secret not in text, (secret, text)


# ---------------------------------------------------------------------------
# 6. bswap capacity: the quota half from room.json, the headline from the shared view
# ---------------------------------------------------------------------------


def _calm_snapshot() -> CapacitySnapshot:
    machine = Machine(ram_total=48 * GIB, wanted=20 * GIB, available=30 * GIB, pressure="normal", ncpu=18,
                      thermal="nominal", wall_used=10, wall_limit=100)
    return CapacitySnapshot(sampled_at=NOW, ok=True, machine=machine, headroom=6, state="calm")


def test_capacity_reads_the_quota_half_from_a_fresh_room_file_only() -> None:
    """Without the accounts' half the verdict could never be yes; the running panel already knows
    it and writes it to room.json. Fresh (room.read_room's own minute), its yes, tight or no is
    taken (second reader R2: a fresh tight was dropped and the accounts called unread); stale or
    missing stays unknown, never a guessed yes."""
    folder = _tmp()
    path = str(folder / "room.json")
    settings = {"capacity_enabled": True}

    def built(gate: Any, snap: Any = None) -> Any:
        return bswap_cli._capacity_control_room(snap or _calm_snapshot(), (), settings, now=NOW, spend=None,
                                                quota=gate).start

    assert bswap_cli._capacity_room_quota(path=path, now=NOW) is None
    assert built(None).verdict == "unknown"
    Path(path).write_text(json.dumps(_doc(quota="yes", written_at=NOW - 10)), encoding="utf-8")
    gate = bswap_cli._capacity_room_quota(path=path, now=NOW)
    assert gate == control.QuotaGate(default_has_room=True) and built(gate).verdict == "yes", gate
    Path(path).write_text(json.dumps(_doc(quota="no", written_at=NOW - 10)), encoding="utf-8")
    gate = bswap_cli._capacity_room_quota(path=path, now=NOW)
    assert gate == control.QuotaGate(default_has_room=False) and built(gate).verdict == "no", gate
    Path(path).write_text(json.dumps(_doc(quota="yes", written_at=NOW - 61)), encoding="utf-8")
    assert bswap_cli._capacity_room_quota(path=path, now=NOW) is None
    Path(path).write_text(json.dumps(_doc(quota="tight", written_at=NOW - 10)), encoding="utf-8")
    gate = bswap_cli._capacity_room_quota(path=path, now=NOW)
    assert gate is not None, "a fresh tight was dropped"
    start = built(gate)
    assert (start.verdict, start.quota) == ("tight", "tight"), start
    # The file holds no counts, so the words claim none ("N of M have room" would be invented).
    assert "accounts not read" not in start.sentence, start.sentence
    assert not re.search(r"\d+ of \d+", start.sentence), start.sentence
    assert start.sentence == ("Start another: tight, room for 6 · the default login is full, switch first "
                              "(another account has room)"), start.sentence
    # SPEC 13.4's join with the machine's half: a machine no wins, an unread machine is unknown.
    swapping = _calm_snapshot()
    swapping = CapacitySnapshot(sampled_at=NOW, ok=True, machine=swapping.machine, headroom=0, state="swapping")
    assert built(gate, swapping).verdict == "no", built(gate, swapping)
    off = bswap_cli._capacity_control_room(_calm_snapshot(), (), {"capacity_enabled": False}, now=NOW, spend=None,
                                           quota=gate).start
    assert off.verdict == "unknown" and not re.search(r"\d+ of \d+", off.sentence), off.sentence
    assert "another account has room" in off.sentence, off.sentence


def test_bswap_capacity_says_yes_with_a_fresh_answer_and_unknown_with_a_stale_one() -> None:
    """The whole command: the opening sentence is yes while the panel's answer is fresh, and back
    to the accounts-unknown sentence when that answer is two minutes old."""
    home = _tmp()
    snap = _calm_snapshot()

    def run() -> str:
        with _patch_attrs([
            (bswap_cli, "_data_home", lambda: home),
            (bswap_cli, "_capacity_settings", lambda: {"capacity_enabled": True}),
            (bswap_cli, "_capacity_live_fleet_rows", lambda: ()),
            (bswap_cli, "_capacity_sample", lambda rows, settings: (snap, None)),
            (bswap_cli, "_capacity_spend_index", lambda cfg, at: None),
        ]):
            rc, out = _run(bswap_cli._cmd_capacity, [])
        assert rc == 0, out
        return _plain(out)

    (home / "room.json").write_text(json.dumps(_doc(quota="yes", written_at=time.time())), encoding="utf-8")
    fresh = run()
    assert re.search(r"^  Start another: yes, room for \d+", fresh, re.MULTILINE), fresh
    (home / "room.json").write_text(json.dumps(_doc(quota="yes", written_at=time.time() - 120)), encoding="utf-8")
    stale = run()
    assert "Start another: yes" not in stale and "accounts not read" in stale, stale


def test_the_capacity_headline_is_the_shared_views() -> None:
    """One reading, one text: the command line's headline is themes.capacity_view's, so it cannot
    word the same reading another way than the panel's layouts."""
    from cc_usage_widget import themes

    snap = _calm_snapshot()
    assert bswap_cli._capacity_headline(snap) == themes.capacity_view(snap).headline
    assert bswap_cli._capacity_headline(snap) == "+6 · calm", bswap_cli._capacity_headline(snap)
    assert bswap_cli._capacity_headline(None) == "not measured"
    assert bswap_cli._capacity_headline(SimpleNamespace(ok=False, notes=())) == "not measured"


def test_capacity_help_says_what_needs_and_vendors_hold() -> None:
    _rc, out = _run(bswap_cli._capacity_help)
    out = _plain(out)
    assert re.search(r'"needs" is the needs-you answer', out), out
    assert re.search(r'"vendors" is one line each for Codex and Antigravity', out), out


# ---------------------------------------------------------------------------
# 7. The TUI's Capacity menu refreshes while it is open
# ---------------------------------------------------------------------------


class _Timer:
    def __init__(self) -> None:
        self.stopped = 0

    def stop(self) -> None:
        self.stopped += 1


def test_the_tui_capacity_menu_refreshes_on_a_timer_only_while_open() -> None:
    """A Capacity menu left open must not show a reading from when it opened; and a timer left
    running after it closed would walk the process table every 10 s for nothing."""
    try:
        import claude_swap.tui.dashboard as cswap_dash
        from claude_swap.tui.app import CswapApp
    except Exception as exc:
        raise _Skip(f"claude_swap's TUI is not importable ({type(exc).__name__})")

    app = bswap_cli._build_belkins_tui_app(SimpleNamespace(), start="dashboard", detected="dark")
    pushed: list[Any] = []
    orig_push = CswapApp.push_screen
    try:
        CswapApp.push_screen = lambda self, scr, *a, **kw: pushed.append(scr)  # type: ignore[method-assign]
        app.push_screen(cswap_dash.DashboardScreen())
    finally:
        CswapApp.push_screen = orig_push  # type: ignore[method-assign]
    screen = pushed[0]

    timers: list[tuple[float, Any, _Timer]] = []
    refreshed: list[Any] = []

    def set_interval(seconds: float, callback: Any) -> _Timer:
        timer = _Timer()
        timers.append((seconds, callback, timer))
        return timer

    class _Menu:
        index = 0

        def update(self, _text: str) -> None:
            pass

        async def clear(self) -> None:
            pass

        async def extend(self, _items: Any) -> None:
            pass

    menu = _Menu()
    screen.set_interval = set_interval
    screen.query_one = lambda *_a, **_kw: menu
    screen._refresh_hud = lambda: None
    screen._capacity_entries = lambda: [("Headroom: +6 · calm", "capacity-refresh")]

    async def refresh(entries: Any) -> None:
        refreshed.append(entries)

    screen._refresh_current_menu = refresh
    screen._menu_stack = [("main", [("x", "y")])]

    async def scenario() -> None:
        await screen._push_menu("capacity", [("old", "capacity-refresh")])
        assert len(timers) == 1 and timers[0][0] == 10.0, timers
        await screen._render_menu()  # a second render while open starts no second timer
        assert len(timers) == 1, timers
        with _patch_attrs([(type(screen), "app", property(lambda self: SimpleNamespace(screen=self)))]):
            await timers[0][1]()
        assert refreshed == [[("Headroom: +6 · calm", "capacity-refresh")]], refreshed
        await screen._pop_menu()
        assert timers[0][2].stopped == 1, "the timer outlived the menu"
        await screen._push_menu("capacity", [("old", "capacity-refresh")])
        assert len(timers) == 2 and timers[1][2].stopped == 0, timers
        screen.on_unmount()
        assert timers[1][2].stopped == 1, "the timer outlived the screen"

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


def _tests() -> list[tuple[str, Any]]:
    return [(name, obj) for name, obj in globals().items() if name.startswith("test_") and callable(obj)]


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
    skipped: list[str] = []
    tests = _tests()
    for name, func in tests:
        try:
            func()
        except _Skip as why:
            skipped.append(name)
            print(f"skip  {name}  ({why})")
        except Exception:
            failures.append(name)
            print(f"FAIL  {name}")
            print(traceback.format_exc().rstrip())
        else:
            print(f"pass  {name}")
    total = len(tests)
    passed = total - len(failures) - len(skipped)
    print(f"\n{passed} passed, {len(failures)} failed, {len(skipped)} skipped, out of {total}")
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
