"""The answer for agents: ``room.json``, its writer on the worker and ``bswap room``.

``SPEC-CAPACITY.md`` section 16.1 is the contract. What each test defends:

===  ====================================================================  ==============================================================
 1   the file holds the schema's fields and no name, folder, id or account  :func:`test_the_file_holds_only_the_schemas_fields_and_no_name`
 2   a stale reading's figures are not written as figures about now        :func:`test_an_unread_machine_writes_no_figures`
 3   a reader never sees half a file, even when a write fails midway       :func:`test_a_write_that_fails_midway_leaves_the_old_file_whole`
 4   readers racing the writer always parse a whole answer                 :func:`test_readers_racing_the_writer_always_read_a_whole_answer`
 5   the file is 0600 whatever the umask and the old file's mode           :func:`test_the_file_is_private_whatever_the_umask`
 6   old, future, broken or foreign files read as unknown, never yes       :func:`test_an_old_or_broken_file_reads_as_unknown`
 7   the worker writes after every pass that read, published or not       :func:`test_the_worker_writes_after_every_pass_that_read`
 8   a failed write is one log line by type and the pass goes on           :func:`test_a_failed_write_is_one_log_line_and_the_pass_goes_on`
 8b  one pass builds one room, for the menu and the file alike             :func:`test_one_pass_builds_one_room_for_the_menu_and_the_file`
 9   a worker a test builds writes nowhere                                 :func:`test_a_worker_without_a_room_path_writes_nowhere`
10   bswap room: exit 0 yes, 2 tight, 3 no, 4 unknown                       :func:`test_bswap_room_exit_status_follows_the_machine_half`
11   bswap room --wait re-reads every 5 s and stops at its bound           :func:`test_bswap_room_wait_rereads_and_stops_when_room_frees`
12   bswap room --wait never passes its bound                              :func:`test_bswap_room_wait_never_passes_its_bound`
13   bswap room --max-age, --json and usage errors                         :func:`test_bswap_room_max_age_json_and_usage`
14   bswap room never runs a Capacity pass                                 :func:`test_bswap_room_never_runs_a_capacity_pass`
===  ====================================================================  ==============================================================

Nothing here reads a live process or signals one. Fixtures use synthetic names (``orbit-7c``,
``/work/orbit``, ``pat``) and every file is in a temporary folder.

Run with pytest if it is available, or directly::

    PY=~/.local/share/uv/tools/claude-swap/bin/python
    CC_USAGE_WIDGET_NO_REVEAL=1 $PY tests/test_room.py
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import stat
import sys
import tempfile
import threading
import traceback
from pathlib import Path
from types import SimpleNamespace
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")
os.environ.setdefault("CC_USAGE_WIDGET_HOME", tempfile.mkdtemp(prefix="room-test-"))

from cc_usage_widget import room  # noqa: E402
from cc_usage_widget.capacity import CapacitySnapshot, Machine  # noqa: E402
from cc_usage_widget.control import ControlRoom, SessionLine, StartAnother  # noqa: E402
from cc_usage_widget.heavy_queue import QueueLane, QueueState  # noqa: E402

GIB = 1024**3
CANARY_NAME = "ROOM_CANARY_NAME_orbit"
CANARY_PLACE = "ROOM_CANARY_PLACE"
CANARY_SID = "c0ffee00-1111-2222-3333-444455556666"
CANARY_ACCOUNT = "ROOM_CANARY_pat"
CANARY_QUEUE_SID = "deadbeef-1111-2222-3333-444455556666"


def _tmp() -> Path:
    return Path(tempfile.mkdtemp(prefix="room-case-"))


def _machine(**over: Any) -> Machine:
    base: dict[str, Any] = dict(ram_total=48 * GIB, wanted=40 * GIB, available=7 * GIB, pressure="normal",
                                ncpu=18, thermal="nominal", wall_used=90, wall_limit=100)
    base.update(over)
    return Machine(**base)


def _cap(**over: Any) -> CapacitySnapshot:
    base: dict[str, Any] = dict(sampled_at=1000.0, ok=True, machine=_machine(), headroom=3, state="calm")
    base.update(over)
    return CapacitySnapshot(**base)


def _line(pid: int, *, helper: bool = False) -> SessionLine:
    return SessionLine(pid=pid, start_us=pid * 10, session_id=CANARY_SID, name=CANARY_NAME, place=CANARY_PLACE,
                       slot=2, account=CANARY_ACCOUNT, next_account=CANARY_ACCOUNT, status="busy",
                       state="working", helper=helper, footprint=GIB)


def _room(machine: str = "no", verdict: str = "no", quota: str = "yes", number: int | None = 0,
          reasons: tuple[str, ...] = ("swapping",)) -> ControlRoom:
    sentence = f"Start another: no, {CANARY_ACCOUNT} is full, /work/orbit {CANARY_NAME}"
    return ControlRoom(
        built_at=1000.0,
        sessions=(_line(101), _line(102), _line(103)),
        helpers=(_line(201, helper=True),),
        start=StartAnother(verdict=verdict, number=number, reasons=reasons, sentence=sentence,
                           machine=machine, quota=quota),
        spend_day="2026-12-05",
        notes=(f"note about {CANARY_PLACE}",),
    )


def _queue(**over: Any) -> QueueState:
    base: dict[str, Any] = dict(installed=True, off=False, unavailable="",
                                lanes=(QueueLane("mem", None, 1, 2, (CANARY_QUEUE_SID,)), QueueLane("cpu", None, 0, 1)),
                                read_at=1000.0)
    base.update(over)
    return QueueState(**base)


# ---------------------------------------------------------------------------
# 1-6: the file
# ---------------------------------------------------------------------------


def test_the_file_holds_only_the_schemas_fields_and_no_name() -> None:
    """SPEC 16.1: "counts and words of the answer only". The file sits beside the panel's state
    where any agent may print it: a session's name, folder, id or the account it runs on would
    put a person's projects in front of every agent on the Mac. The room handed in carries a
    canary in each of those, in its sentence and its notes; none may reach the bytes."""
    folder = _tmp()
    target = folder / "room.json"
    written = room.write_room(_room(), _cap(), _queue(), path=str(target), now=1005.0)
    assert written == str(target)
    raw = target.read_text(encoding="utf-8")
    for canary in (CANARY_NAME, CANARY_PLACE, CANARY_SID, CANARY_ACCOUNT, CANARY_QUEUE_SID, "/work/orbit", "c0ffee"):
        assert canary not in raw, (canary, raw)
    doc = json.loads(raw)
    assert list(doc) == ["schema", "written_at", "read_at", "verdict", "machine", "quota", "reasons", "headroom",
                         "wall_pct", "sessions", "helpers", "queue"], list(doc)
    assert doc["schema"] == "bswap.room/1"
    assert doc["written_at"] == 1005.0 and doc["read_at"] == 1000.0
    assert (doc["verdict"], doc["machine"], doc["quota"]) == ("no", "no", "yes")
    assert doc["reasons"] == ["swapping"]
    assert doc["headroom"] == 0 and doc["wall_pct"] == 90
    assert (doc["sessions"], doc["helpers"]) == (3, 1)
    # hq's folders do not say how many checks a lane runs at once: free slots unknown, never 0.
    assert doc["queue"] == {"running": 1, "waiting": 3, "free": None}
    # A queue that is off or not installed is no queue: null, and `--for heavy` takes the
    # session's answer. One that is installed and on but could not be read may be full: its
    # object stays, every count null, so `--for heavy` says unknown (SPEC 18.3, review R1).
    for state in (_queue(off=True), _queue(off=True, unavailable="x", lanes=()), _queue(installed=False, lanes=())):
        room.write_room(_room(), _cap(), state, path=str(target), now=1005.0)
        assert json.loads(target.read_text())["queue"] is None, state
    # No reading at all (before the first, or dropped as old) is not "no queue" either.
    for state in (_queue(unavailable="x", lanes=()), None):
        room.write_room(_room(), _cap(), state, path=str(target), now=1005.0)
        assert json.loads(target.read_text())["queue"] == {"running": None, "waiting": None, "free": None}, state
    # Lanes whose size is read: free is the slots left over the lanes, an over-limit run counts 0.
    sized = _queue(lanes=(QueueLane("mem", 2, 1, 0), QueueLane("cpu", 1, 0, 0), QueueLane("x", 1, 3, 0)))
    room.write_room(_room(), _cap(), sized, path=str(target), now=1005.0)
    assert json.loads(target.read_text())["queue"] == {"running": 4, "waiting": 0, "free": 2}
    half = _queue(lanes=(QueueLane("mem", 2, 0, 0), QueueLane("cpu", None, 1, 0)))
    room.write_room(_room(), _cap(), half, path=str(target), now=1005.0)
    assert json.loads(target.read_text())["queue"]["free"] is None, "one lane's size unread is free unknown"
    # The reader keeps the object as written, an unread one included.
    read = room.read_room(str(target), now=1005.0)
    assert read is not None and read["queue"] == {"running": 1, "waiting": 0, "free": None}, read
    room.write_room(_room(), _cap(), _queue(unavailable="x", lanes=()), path=str(target), now=1005.0)
    read = room.read_room(str(target), now=1005.0)
    assert read is not None and read["queue"] == {"running": None, "waiting": None, "free": None}, read
    assert room.room_path().endswith(os.sep + "room.json")
    assert room.ROOM_SCHEMA == "bswap.room/1"


def test_an_unread_machine_writes_no_figures() -> None:
    """Honesty: a reading that is old or failed has a headroom and a wall share, but they are not
    figures about now. Written as numbers, an agent would read "room for 3" off a reading the
    panel itself calls unknown. And a word that is not a verdict is written as unknown."""
    target = _tmp() / "room.json"
    stale = _room(machine="unknown", verdict="unknown", quota="yes", number=3, reasons=("machine_stale",))
    room.write_room(stale, _cap(), None, path=str(target), now=1005.0)
    doc = json.loads(target.read_text())
    assert doc["headroom"] is None and doc["wall_pct"] is None, doc
    assert doc["machine"] == "unknown"
    odd = _room(machine="maybe", verdict="sure", quota="", reasons=("swapping", "/work/orbit"))
    room.write_room(odd, _cap(machine=_machine(wall_used=None)), None, path=str(target), now=1005.0)
    doc = json.loads(target.read_text())
    assert (doc["machine"], doc["verdict"], doc["quota"]) == ("unknown", "unknown", "unknown"), doc
    assert doc["reasons"] == ["swapping"], doc
    assert doc["wall_pct"] is None


def test_a_write_that_fails_midway_leaves_the_old_file_whole() -> None:
    """SPEC 16.1: "never half-written". A disk that fills or a write cut off midway must leave the
    answer that was there, whole, and no temporary file behind: a half file read by the gate
    would be malformed, which it reads as unknown, and the panel's last real answer would be lost."""
    folder = _tmp()
    target = folder / "room.json"
    room.write_room(_room(machine="yes", verdict="yes", reasons=()), _cap(), None, path=str(target), now=1005.0)
    before = target.read_bytes()
    real_write = room.os.write
    calls = {"n": 0}

    def half_then_fail(fd: int, data: Any) -> int:
        calls["n"] += 1
        if calls["n"] == 1:
            return real_write(fd, bytes(data)[:10])
        raise OSError(28, "No space left on device")

    room.os.write = half_then_fail  # type: ignore[assignment]
    try:
        try:
            room.write_room(_room(), _cap(), None, path=str(target), now=1006.0)
        except OSError:
            pass
        else:
            raise AssertionError("a failed write must raise for the worker to log it")
    finally:
        room.os.write = real_write  # type: ignore[assignment]
    assert calls["n"] >= 2, "the write was not cut off midway"
    assert target.read_bytes() == before, "a write that failed midway changed the answer on disk"
    assert sorted(p.name for p in folder.iterdir()) == ["room.json"], list(folder.iterdir())


def test_readers_racing_the_writer_always_read_a_whole_answer() -> None:
    """The gate and ``bswap room`` read whenever they like, the worker writes every ten seconds:
    a reader that ever met a part of a file would read unknown at random. Two answers of
    different lengths are written in turn while a reader reads; every read must parse whole."""
    target = _tmp() / "room.json"
    long_room = _room(reasons=("swapping", "quota_full", "memory_critical"))
    short_room = _room(machine="yes", verdict="yes", reasons=())
    room.write_room(short_room, _cap(), None, path=str(target), now=1000.0)
    stop = threading.Event()
    bad: list[str] = []
    reads = {"n": 0}

    def reader() -> None:
        while not stop.is_set():
            try:
                raw = target.read_bytes()
            except FileNotFoundError:
                bad.append("missing")
                continue
            reads["n"] += 1
            try:
                json.loads(raw)
            except ValueError:
                bad.append(raw[:40].decode("utf-8", "replace"))

    thread = threading.Thread(target=reader, daemon=True)
    thread.start()
    try:
        for i in range(400):
            room.write_room(long_room if i % 2 else short_room, _cap(), _queue(), path=str(target), now=1000.0 + i)
    finally:
        stop.set()
        thread.join(5)
    assert reads["n"] > 0
    assert not bad, f"{len(bad)} of {reads['n']} reads met a part of a file or none: {bad[:3]}"


def test_the_file_is_private_whatever_the_umask() -> None:
    """SPEC 16.1: mode 0600. The answer is small, but it says how many sessions a person runs and
    when; on a shared Mac another user must not read it. A permissive umask (0) and an old file
    left at 0644 must both end at 0600."""
    target = _tmp() / "room.json"
    target.write_text("{}")
    os.chmod(target, 0o644)
    old = os.umask(0)
    try:
        room.write_room(_room(), _cap(), None, path=str(target), now=1005.0)
    finally:
        os.umask(old)
    mode = stat.S_IMODE(os.stat(target).st_mode)
    assert mode == 0o600, oct(mode)


def test_an_old_or_broken_file_reads_as_unknown() -> None:
    """Unknown is never yes (SPEC 16.1): a panel that quit, hung or had Capacity switched off
    leaves its last file behind, and a "yes" read off it a quarter of an hour later would let a
    swarm start on a Mac that has since filled. Older than 60 s, written ahead of the clock,
    not JSON, another schema, no time, a machine word that is not a verdict: all ``None``."""
    target = _tmp() / "room.json"
    room.write_room(_room(machine="yes", verdict="yes", reasons=()), _cap(), None, path=str(target), now=1000.0)
    assert room.read_room(str(target), now=1000.0)["machine"] == "yes"
    assert room.read_room(str(target), now=1059.0) is not None, "an answer 59 s old is still an answer"
    assert room.read_room(str(target), now=1061.0) is None, "an answer 61 s old read as an answer"
    assert room.read_room(str(target), now=1061.0, max_age=120.0) is not None, "max_age was not honoured"
    assert room.read_room(str(target), now=990.0) is None, "a file 10 s in the future read as fresh"
    assert room.read_room(str(target.parent / "missing.json"), now=1000.0) is None
    for text in ("{\"schema\": \"bswap.room/1\", \"written_at\": 10", "[]", "null",
                 json.dumps({"schema": "bswap.room/2", "written_at": 1000.0, "machine": "yes"}),
                 json.dumps({"schema": "bswap.room/1", "machine": "yes"}),
                 json.dumps({"schema": "bswap.room/1", "written_at": "1000", "machine": "yes"}),
                 json.dumps({"schema": "bswap.room/1", "written_at": 1000.0, "machine": "plenty"}),
                 "x" * (64 * 1024 + 10)):
        target.write_text(text)
        assert room.read_room(str(target), now=1000.0) is None, text[:60]
    target.write_bytes(b"\xff\xfe{")
    assert room.read_room(str(target), now=1000.0) is None
    # A file the reader may keep holds only the schema's fields, whatever else was in it.
    doc = {"schema": "bswap.room/1", "written_at": 1000.0, "machine": "no", "verdict": "no", "quota": "yes",
           "reasons": ["swapping", CANARY_PLACE], "headroom": 0, "wall_pct": 90, "sessions": 3, "helpers": 1,
           "queue": {"running": 1, "waiting": 2, "who": CANARY_NAME}, "names": [CANARY_NAME]}
    target.write_text(json.dumps(doc))
    read = room.read_room(str(target), now=1000.0)
    assert read is not None and list(read) == list(room.FIELDS), read
    assert CANARY_NAME not in json.dumps(read) and CANARY_PLACE not in json.dumps(read), read


# ---------------------------------------------------------------------------
# 7-9: the worker
# ---------------------------------------------------------------------------


class _Monitor:
    def __init__(self, *snaps: Any) -> None:
        self.snaps = list(snaps)

    def refresh(self, sessions: Any = (), *, force: bool = False) -> Any:
        if len(self.snaps) > 1:
            return self.snaps.pop(0)
        return self.snaps[0] if self.snaps else None


def _worker(monitor: Any) -> tuple[Any, list[Any]]:
    from cc_usage_widget import app as app_mod
    from cc_usage_widget.contracts import SETTINGS_DEFAULTS, normalize_settings

    published: list[Any] = []
    worker = app_mod.BackgroundWorker(
        publish=published.append,
        snapshot=app_mod.UiSnapshot(settings=normalize_settings(dict(SETTINGS_DEFAULTS))),
        sources=(),
        capacity=monitor,
    )
    worker._queue_reader = lambda: None  # the real queue folder is never read here
    return worker, published


def _capture_log() -> tuple[list[str], Any]:
    from cc_usage_widget import app as app_mod

    lines: list[str] = []
    saved = app_mod._log
    app_mod._log = lambda message: lines.append(str(message))  # type: ignore[assignment]
    return lines, saved


def test_the_worker_writes_after_every_pass_that_read() -> None:
    """SPEC 16.1: after every Capacity pass that built a room. A pass that changed only figures
    publishes nothing (trap 2.8), yet the file must stay young: written only on a publish, a calm
    minute would age past 60 s and every agent would read unknown on a Mac with room."""
    import time as time_mod

    now = time_mod.time()
    roomy = _machine(wall_used=50)
    calm = _cap(sampled_at=now, headroom=6, machine=roomy)
    figures = _cap(sampled_at=now, headroom=5, machine=roomy)
    worker, published = _worker(_Monitor(calm, figures, figures))
    target = _tmp() / "room.json"
    worker._room_path = str(target)
    worker._run_capacity_job()
    first = json.loads(target.read_text())
    assert first["schema"] == "bswap.room/1" and first["machine"] == "yes", first
    assert first["headroom"] == 6
    publishes = len(published)
    worker._run_capacity_job()
    assert len(published) == publishes, "a figures-only pass published (the premise of this test broke)"
    second = json.loads(target.read_text())
    assert second["headroom"] == 5, "a pass that published nothing did not write its answer"
    assert second["written_at"] >= first["written_at"]
    assert stat.S_IMODE(os.stat(target).st_mode) == 0o600


def test_one_pass_builds_one_room_for_the_menu_and_the_file() -> None:
    """Review w4, CONSIDER 8: a pass that published built the control room for the menu, then
    built it again moments later for room.json, from the same inputs. A build reads every
    session, the Capacity reading and the spend index, so each pass now builds once: the
    publish takes that room and the file is written from the same object. A pass that
    publishes nothing still builds exactly one room for the file."""
    import time as time_mod

    now = time_mod.time()
    roomy = _machine(wall_used=50)
    calm = _cap(sampled_at=now, headroom=6, machine=roomy)
    figures = _cap(sampled_at=now, headroom=5, machine=roomy)
    worker, published = _worker(_Monitor(calm, figures, figures))
    worker._room_path = str(_tmp() / "room.json")
    real_build = worker._build_control
    builds: list[Any] = []

    def counting(*a: Any, **k: Any) -> Any:
        out = real_build(*a, **k)
        builds.append(out)
        return out

    worker._build_control = counting  # type: ignore[method-assign]
    written: list[Any] = []
    real_write = room.write_room

    def recording(built: Any, *a: Any, **k: Any) -> Any:
        written.append(built)
        return real_write(built, *a, **k)

    room.write_room = recording  # type: ignore[assignment]
    try:
        worker._run_capacity_job()
        assert len(published) == 1, "the first pass did not publish (the premise of this test broke)"
        assert len(builds) == 1, f"a publishing pass built {len(builds)} rooms"
        assert len(written) == 1 and written[0] is builds[0], "room.json was not written from the published build"
        assert published[-1].control is builds[0], "the publish did not take the pass's build"
        worker._run_capacity_job()
        assert len(published) == 1, "a figures-only pass published (the premise of this test broke)"
        assert len(builds) == 2 and len(written) == 2 and written[1] is builds[1], (len(builds), len(written))
    finally:
        room.write_room = real_write  # type: ignore[assignment]


def test_a_failed_write_is_one_log_line_and_the_pass_goes_on() -> None:
    """SPEC 16.1: a failed write is one log line and never stops the pass. The panel's own figures
    and its self check matter more than the file; and the log line names the failure's type only,
    never the path (a log line may not carry a folder)."""
    import time as time_mod

    snap = _cap(sampled_at=time_mod.time())
    worker, published = _worker(_Monitor(snap))
    secret_folder = _tmp() / CANARY_PLACE / "gone"
    worker._room_path = str(secret_folder / "room.json")
    checked: list[Any] = []
    worker._check_self_cap = lambda s: checked.append(s)  # type: ignore[assignment]
    lines, saved = _capture_log()
    from cc_usage_widget import app as app_mod

    try:
        worker._run_capacity_job()
        worker._run_capacity_job()
        worker._run_capacity_job()
    finally:
        app_mod._log = saved  # type: ignore[assignment]
    failures = [line for line in lines if "room.json" in line]
    assert failures == ["room.json write failed: FileNotFoundError"], lines
    assert not any(CANARY_PLACE in line for line in lines), lines
    assert len(checked) == 3, "the pass stopped at the failed write"
    assert published and published[-1].capacity is snap
    secret_folder.mkdir(parents=True)
    lines2, saved = _capture_log()
    try:
        worker._run_capacity_job()
    finally:
        app_mod._log = saved  # type: ignore[assignment]
    assert (secret_folder / "room.json").exists()
    assert lines2 == ["room.json write recovered"], lines2


def test_a_worker_without_a_room_path_writes_nowhere() -> None:
    """A worker a test builds has not wired its sources: it must not write into the install's
    folder (or the checkout's) behind the test's back. Only the wired panel writes by default."""
    import time as time_mod

    home = _tmp()
    worker, _published = _worker(_Monitor(_cap(sampled_at=time_mod.time())))
    real_path = room.room_path
    room.room_path = lambda: str(home / "room.json")  # type: ignore[assignment]
    try:
        worker._run_capacity_job()
        assert not (home / "room.json").exists(), "a worker that was never wired wrote the answer"
        worker._capacity_auto_wire = True
        worker._run_capacity_job()
        assert (home / "room.json").exists(), "the wired worker did not write to room_path()"
    finally:
        room.room_path = real_path  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# 10-14: bswap room
# ---------------------------------------------------------------------------


class _Clock:
    """Wall and monotonic time that move only when the command sleeps."""

    def __init__(self, wall: float = 5000.0) -> None:
        self.wall = wall
        self.mono = 100.0
        self.sleeps: list[float] = []
        self.on_sleep: Any = None

    def sleep(self, seconds: float) -> None:
        assert seconds >= 0, seconds
        self.sleeps.append(seconds)
        if len(self.sleeps) > 2000:
            raise AssertionError("the wait never ended")
        self.wall += seconds
        self.mono += seconds
        if self.on_sleep is not None:
            self.on_sleep(self)

    def time(self) -> float:
        return self.wall

    def monotonic(self) -> float:
        return self.mono


def _write_doc(target: Path, machine: str, *, at: float, verdict: str | None = None) -> None:
    doc = {"schema": "bswap.room/1", "written_at": at, "read_at": at - 1, "verdict": verdict or machine,
           "machine": machine, "quota": "yes", "reasons": ["swapping"] if machine == "no" else [],
           "headroom": 0 if machine == "no" else 4, "wall_pct": 81, "sessions": 9, "helpers": 2,
           "queue": {"running": 1, "waiting": 0}}
    target.write_text(json.dumps(doc))


def _run(args: list[str], target: Path, clock: _Clock) -> tuple[int, str, str]:
    from cc_usage_widget import bswap_cli

    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        status = bswap_cli._cmd_room(args, path=str(target), sleep=clock.sleep, monotonic=clock.monotonic,
                                     clock=clock.time)
    return status, out.getvalue(), err.getvalue()


def test_bswap_room_exit_status_follows_the_machine_half() -> None:
    """SPEC 16.1: exit 0 yes, 2 tight, 3 no, 4 unknown. A script branches on the status alone, so
    each word has its own number, and a missing or stale file is 4, never 0. The status follows
    the machine half: an agent shares its parent's account, so the accounts half is not its
    question (a full account still prints in the words)."""
    target = _tmp() / "room.json"
    clock = _Clock()
    for machine, expected in (("yes", 0), ("tight", 2), ("no", 3), ("unknown", 4)):
        _write_doc(target, machine, at=clock.wall)
        status, out, _err = _run([], target, clock)
        assert status == expected, (machine, status, out)
        assert f"Room on this Mac: {machine}" in out, out
    _write_doc(target, "yes", at=clock.wall, verdict="no")
    assert _run([], target, clock)[0] == 0, "a full account turned the machine's yes into a no"
    _write_doc(target, "yes", at=clock.wall - 61)
    status, out, _err = _run([], target, clock)
    assert status == 4 and "unknown" in out, (status, out)
    target.unlink()
    assert _run([], target, clock)[0] == 4


def test_bswap_room_wait_rereads_and_stops_when_room_frees() -> None:
    """SPEC 16.1: ``--wait`` re-reads every 5 s until the machine half is not ``no``. An agent
    that waits should start as soon as memory frees, not at the end of its bound."""
    target = _tmp() / "room.json"
    clock = _Clock()
    _write_doc(target, "no", at=clock.wall)

    def frees_on_third(c: _Clock) -> None:
        _write_doc(target, "yes" if len(c.sleeps) >= 3 else "no", at=c.wall)

    clock.on_sleep = frees_on_third
    status, out, _err = _run(["--wait", "90"], target, clock)
    assert status == 0, (status, out)
    assert clock.sleeps == [5.0, 5.0, 5.0], clock.sleeps
    # Without --wait a no is answered at once.
    clock2 = _Clock()
    _write_doc(target, "no", at=clock2.wall)
    assert _run([], target, clock2)[0] == 3 and clock2.sleeps == []
    # A tight or unknown answer is not waited on.
    _write_doc(target, "tight", at=clock2.wall)
    assert _run(["--wait", "90"], target, clock2)[0] == 2 and clock2.sleeps == []


def test_bswap_room_wait_never_passes_its_bound() -> None:
    """A wait that outlived its bound would hold an agent (and a swarm behind it) past what the
    person asked for. A machine that stays ``no`` for the whole bound: the command sleeps 12 s in
    all for ``--wait 12`` (5, 5, 2), and answers 3."""
    target = _tmp() / "room.json"
    clock = _Clock()
    _write_doc(target, "no", at=clock.wall)
    clock.on_sleep = lambda c: _write_doc(target, "no", at=c.wall)
    status, _out, _err = _run(["--wait=12"], target, clock)
    assert status == 3
    assert clock.sleeps == [5.0, 5.0, 2.0], clock.sleeps
    assert sum(clock.sleeps) <= 12.0


def test_bswap_room_max_age_json_and_usage() -> None:
    """``--max-age`` moves the line between an answer and unknown; ``--json`` prints the file's
    fields for a program; a bad option is status 1, never 2, which a script would read as tight."""
    target = _tmp() / "room.json"
    clock = _Clock()
    _write_doc(target, "tight", at=clock.wall - 100)
    assert _run([], target, clock)[0] == 4
    assert _run(["--max-age", "120"], target, clock)[0] == 2
    status, out, _err = _run(["--json", "--max-age=120"], target, clock)
    doc = json.loads(out)
    assert status == 2 and doc["machine"] == "tight" and list(doc) == list(room.FIELDS), doc
    status, out, _err = _run(["--json"], target, clock)
    assert status == 4 and json.loads(out)["machine"] == "unknown", out
    for bad in (["--wait"], ["--wait", "-1"], ["--wait", "nan"], ["--max-age", "0"], ["--bogus"], ["now"]):
        status, _out, err = _run(bad, target, clock)
        assert status == 1, (bad, status, err)
        assert "Usage: bswap room" in err, err


def test_bswap_room_never_runs_a_capacity_pass() -> None:
    """SPEC 16.1: it never starts a Capacity pass of its own. Agents may ask every few seconds; a
    pass walks the process table and holds half a second of CPU each time."""
    from cc_usage_widget import bswap_cli

    target = _tmp() / "room.json"
    clock = _Clock()
    _write_doc(target, "yes", at=clock.wall)
    saved = (bswap_cli._capacity_sample, bswap_cli._capacity_live_fleet_rows)

    def boom(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("bswap room ran a Capacity pass")

    bswap_cli._capacity_sample = boom  # type: ignore[assignment]
    bswap_cli._capacity_live_fleet_rows = boom  # type: ignore[assignment]
    try:
        assert _run([], target, clock)[0] == 0
        assert _run(["--json"], target, clock)[0] == 0
    finally:
        bswap_cli._capacity_sample, bswap_cli._capacity_live_fleet_rows = saved  # type: ignore[assignment]
    assert "room" in bswap_cli._ALL_KNOWN_COMMANDS
    rc, notice = bswap_cli._dispatch_command(["room", "--help"])
    assert rc == 0 and notice is False, "agents poll bswap room: no update notice (it may reach the network)"
    # The grouped `bswap help` and every shell's completions name --for (SPEC-CAPACITY 18.3).
    help_out = io.StringIO()
    with contextlib.redirect_stdout(help_out):
        bswap_cli._cmd_help()
    grouped = re.sub(r"\x1b\[[0-9;]*m", "", help_out.getvalue())
    assert "bswap room [--json] [--wait SECONDS] [--max-age SECONDS] [--for session|heavy|fanout:N]" in grouped, grouped
    for shell in ("zsh", "bash", "fish"):
        script = bswap_cli._render_completions(shell)
        for word in ("--json", "--wait", "--max-age", "--for"):
            assert re.search(rf"room\b.*(?<![\w-]){re.escape(word)}(?![\w-])", script), (shell, word)


def test_rooms_join_is_controls_join_for_all_sixteen_pairs() -> None:
    """``room._combined`` re-states SPEC 13.4's join that ``control.start_another`` writes inline
    (review P1). Two copies may drift, and then ``bswap room --for`` and the panel would answer the
    same halves differently. Every pair of machine and quota halves goes through both: control's
    own join is driven through ``start_another`` with its two halves stood in."""
    from cc_usage_widget import control

    machine_reason = {"yes": "", "tight": "few_left", "no": "no_headroom", "unknown": "machine_unknown"}
    quota_reason = {"yes": "", "tight": "quota_switch", "no": "quota_full", "unknown": "quota_unknown"}
    words = ("yes", "tight", "no", "unknown")
    expected = {  # SPEC 13.4 as a table, written out: no, then unknown, then tight, then yes.
        ("yes", "yes"): "yes", ("yes", "tight"): "tight", ("yes", "no"): "no", ("yes", "unknown"): "unknown",
        ("tight", "yes"): "tight", ("tight", "tight"): "tight", ("tight", "no"): "no",
        ("tight", "unknown"): "unknown",
        ("no", "yes"): "no", ("no", "tight"): "no", ("no", "no"): "no", ("no", "unknown"): "no",
        ("unknown", "yes"): "unknown", ("unknown", "tight"): "unknown", ("unknown", "no"): "no",
        ("unknown", "unknown"): "unknown",
    }
    saved = (control._machine_half, control._quota_half)
    seen = 0
    try:
        for m in words:
            for q in words:
                control._machine_half = lambda *_a, _m=m, **_k: (_m, machine_reason[_m], 2)  # type: ignore[assignment]
                control._quota_half = lambda *_a, _q=q, **_k: (_q, quota_reason[_q])  # type: ignore[assignment]
                theirs = control.start_another(None, None, now=1000.0, settings={}).verdict
                ours = room._combined(m, q)
                assert ours == theirs == expected[(m, q)], (m, q, ours, theirs)
                seen += 1
    finally:
        control._machine_half, control._quota_half = saved  # type: ignore[assignment]
    assert seen == 16


def _tests() -> list[tuple[str, Any]]:
    items = [(name, obj) for name, obj in globals().items() if name.startswith("test_") and callable(obj)]
    return sorted(items, key=lambda pair: pair[1].__code__.co_firstlineno)


def _uncollected_tests(collected: list[tuple[str, Any]]) -> list[str]:
    try:
        source = Path(__file__).read_text(encoding="utf-8")
    except OSError:  # pragma: no cover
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
        print(f"ERROR: {len(orphans)} test(s) never collected: " + ", ".join(orphans))
    return 1 if (failures or orphans) else 0


if __name__ == "__main__":
    raise SystemExit(main())
