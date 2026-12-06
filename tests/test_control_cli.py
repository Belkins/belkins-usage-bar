"""The control room in `bswap capacity`, its JSON, the TUI and the doctor's JSON (SPEC-CAPACITY 13.7, 13.8).

What each test holds, and why it matters:

* `bswap capacity` opens with the start-another sentence, the model's own words;
  a half this process cannot read (the accounts' quota) is unknown, never yes:
  a "yes" the CLI cannot back would send a person into a full account;
* `bswap capacity sessions` prints the joined rows in columns from
  ``control.row_cells`` (name, account, spend today, memory, state), a dash for
  a figure that was not read, helpers folded into one line;
* `bswap capacity --json` gains one key, ``control``, and no existing key moves
  or changes name: scripts and the SwiftBar plugin read these keys;
* a canary in a session's folder, argv and environment reaches neither stdout,
  stderr nor the JSON, while the folder's short name does print (the control);
* the TUI's capacity menu lists the very rows the command prints;
* `bswap doctor --json` writes an empty status for a session that reported
  none, never "idle" (SPEC 13.8);
* a default-login session is on the active account (the live login's slot in
  claude-swap's ``sequence.json``) and shows its alias, as the panel does; a
  pinned one shows its own; with no active account known, a dash, never a guess
  from the recorded ``activeAccountNumber``.

No live process is read and nothing is signalled: the process table is a
StaticTable with synthetic names, the fleet and the spend index are literals.

Run standalone:
    CC_USAGE_WIDGET_NO_REVEAL=1 ~/.local/share/uv/tools/claude-swap/bin/python tests/test_control_cli.py
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import os
import re
import sys
import traceback
from pathlib import Path
from typing import Any, Iterator

os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")  # never open Finder, never signal from a test
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_capacity_cli as base  # noqa: E402
from cc_usage_widget import bswap_cli, control  # noqa: E402
from cc_usage_widget import fleet as fleet_mod  # noqa: E402
from cc_usage_widget.contracts import local_day_key  # noqa: E402
from cc_usage_widget.procs import StaticTable  # noqa: E402

MIB = 1024**2
CANARY = "CONTROL_CLI_CANARY_7Q2_do_not_leak"
ORBIT_SID = "0b5e6c1a-2d3f-4a5b-8c7d-9e0f1a2b3c4d"
LUMEN_SID = "1c6f7d2b-3e4a-4b5c-9d8e-0f1a2b3c4d5e"
HELPER_SID = "2d7a8e3c-4f5b-4c6d-8e9f-1a2b3c4d5e6f"

ROWS = (
    fleet_mod.SessionRow(pid=100, cwd=f"/clients/{CANARY}/placemark-9z", name="", status="waiting",
                         session_id=ORBIT_SID, entrypoint="cli"),
    fleet_mod.SessionRow(pid=200, cwd="/work/lumen", name="lumen", status="", session_id=LUMEN_SID,
                         entrypoint="cli"),
    fleet_mod.SessionRow(pid=777, cwd="/work/helper-tool", name="helper-tool", status="busy",
                         session_id=HELPER_SID, entrypoint="sdk-cli"),
)

TOP_KEYS = [
    "ok", "stale", "sampled_at", "token", "machine", "headroom", "headroom_now", "per_session_bytes", "state",
    "states", "reason", "sessions", "tools", "other_apps", "top_cpu", "runaways", "leftovers",
    "self_footprint_bytes", "arithmetic", "notes", "control", "needs", "vendors", "mcp", "system_big",
]
"""Every key `bswap capacity --json` printed before this wave, in order, then ``control`` (literals), then
``system_big`` (SPEC 15.7, wave 3): appended, so no reader of an older key moves."""


def _canary_table() -> StaticTable:
    """Two seats whose argv, folder and environment carry the canary."""
    procs = base._procs()
    procs[100] = base._proc(50, 500, ("claude", "--api-key", CANARY), base.CLAUDE, comm="9.9.9",
                            cwd=f"/clients/{CANARY}/placemark-9z", env={"TOKEN": CANARY})
    procs[101] = base._proc(100, 100, ("node", "/srv/app/server.js", f"--token={CANARY}"), "/opt/node/bin/node",
                            cwd=f"/clients/{CANARY}/placemark-9z", env={"KEY": CANARY})
    return StaticTable(procs, base._host())


@contextlib.contextmanager
def _world(spend_usd: float | None = 12.40, table: Any = None) -> Iterator[None]:
    """`base._isolated` with the three fleet rows, and the spend index replaced by a literal:
    $12.40 for the placemark session, nothing for the others."""
    saved = bswap_cli._capacity_spend_index

    def spend(_settings: Any, now: float) -> Any:
        if spend_usd is None:
            return None
        return control.SpendToday(day=local_day_key(now), by_session={
            ORBIT_SID: control.SessionSpend(usd=spend_usd, tokens=40_000)})

    with base._isolated(table=table if table is not None else _canary_table(), fleet_rows=ROWS):
        bswap_cli._capacity_spend_index = spend  # type: ignore[assignment]
        try:
            yield
        finally:
            bswap_cli._capacity_spend_index = saved  # type: ignore[assignment]


def _lines(text: str) -> list[str]:
    return [line.strip() for line in base._plain(text).splitlines() if line.strip()]


def test_a_reading_over_a_fixture_table_never_runs_ps() -> None:
    """The CLI lists other users' heavy processes through one ``ps`` call, but only beside
    the real process table. Over a fixture it must not reach the machine: the first join of
    the lanes ran the real ``ps`` inside a test and a real 2.9 GB process of another user
    turned up among the fixture's apps."""
    called: list[Any] = []
    saved = base.capacity.run_ps

    def recorder(argv: Any, timeout: float) -> str:
        called.append(tuple(argv))
        return ""

    base.capacity.run_ps = recorder  # type: ignore[assignment]
    try:
        with _world():
            rc, js, _err = base._run(["capacity", "--json"])
    finally:
        base.capacity.run_ps = saved  # type: ignore[assignment]
    assert rc == 0 and called == [], called
    assert all(app.get("kind") != "resident" for app in json.loads(js)["other_apps"])


OTHER_UID = 88 if os.getuid() != 88 else 89
PS_ONE_BIG = f"  4242 {OTHER_UID}  3145728 /usr/libexec/orbitd\n"
"""``ps`` output with one process of another user holding 3 GB (3,145,728 KiB resident)."""


def test_beside_the_real_table_ps_runs_once_and_lists_another_users_process() -> None:
    """The positive side of the same rule. Beside the real process table (the one predicate,
    ``reads_live_processes``, says so) the CLI asks ``ps`` once and a 3 GB process of another
    user is listed as a resident row: without it a person sees the Mac short of memory with
    nothing named that holds it. The predicate is patched to say yes for the fixture table
    alone (not for the recording wrapper the CLI hands to the engine, which is no live table),
    so no real table and no real ps are reached."""
    called: list[Any] = []
    fixture = _canary_table()
    saved = (base.capacity.run_ps, base.capacity.reads_live_processes)

    def recorder(argv: Any, timeout: float) -> str:
        called.append(tuple(argv))
        return PS_ONE_BIG

    base.capacity.run_ps = recorder  # type: ignore[assignment]
    base.capacity.reads_live_processes = lambda table: table is fixture  # type: ignore[assignment]
    try:
        with _world(table=fixture):
            rc, js, _err = base._run(["capacity", "--json"])
    finally:
        base.capacity.run_ps, base.capacity.reads_live_processes = saved  # type: ignore[assignment]
    assert rc == 0, rc
    # ps once for the whole pass, never once per session. Since wave 3 (SPEC 15.7) the same live pass
    # also lists root's big processes with ONE bounded top call; nothing else is run.
    assert [c for c in called if c[0] == "/bin/ps"] == [("/bin/ps", "-axo", "pid=,uid=,rss=,comm=")], called
    assert [c for c in called if c[0] != "/bin/ps"] in ([], [("/usr/bin/top", "-l", "1", "-o", "mem", "-n", "30", "-stats", "pid,mem,cmprs,command")]), called
    resident = [app for app in json.loads(js)["other_apps"] if app.get("kind") == "resident"]
    assert len(resident) == 1 and "orbitd" in json.dumps(resident[0]), resident
    assert "/usr/libexec" not in js, "a resident row names its process, never its path"


# ---------------------------------------------------------------------------
# spend that was not read is not an empty day
# ---------------------------------------------------------------------------


@contextlib.contextmanager
def _world_with_spend_file(content: str | None) -> Iterator[None]:
    """`base._isolated` with the three fleet rows and the REAL spend index, reading the
    panel's ``attribution.json`` from the temporary folder: *content* is written there
    as it is, or no file at all for ``None``."""
    with base._isolated(table=_canary_table(), fleet_rows=ROWS):
        if content is not None:
            (bswap_cli.WIDGET_DIR / "attribution.json").write_text(content, encoding="utf-8")
        yield


def _spend_notes(js: str) -> dict[str, str]:
    return {row["name"]: row["spend_note"] for row in json.loads(js)["control"]["sessions"]}


def test_a_missing_or_corrupt_spend_file_says_spend_is_not_counted() -> None:
    """When the panel's spend file is missing or cannot be parsed, nothing was read: every
    row says spend is not counted, and the room says so. Reading it as an empty day put
    "no spend recorded for it today yet" on every row, a claim nobody measured."""
    for label, content in (("missing", None), ("corrupt", '{"version": 2, "sessions": {'),
                           ("not a store", "[1, 2, 3]")):
        with _world_with_spend_file(content):
            rc, js, err = base._run(["capacity", "--json"])
            _rc, out, _e = base._run(["capacity"])
        assert rc == 0 and err == "", (label, rc, err)
        assert _spend_notes(js) == {"placemark-9z": "off", "lumen": "off"}, (label, _spend_notes(js))
        text = base._plain(out)
        assert "spend not counted" in text, (label, text)
        assert "no spend recorded" not in text, (label, text)


def test_a_good_spend_file_with_no_row_for_a_session_says_none_yet() -> None:
    """The control: a file that was read and holds nothing for these sessions today is an
    honest empty day, so the rows say none yet and the room has no spend-off note."""
    from cc_usage_widget.attribution import AttributionStore

    with base._isolated(table=_canary_table(), fleet_rows=ROWS):
        AttributionStore(path=bswap_cli.WIDGET_DIR / "attribution.json", projects_dir=None).save(force=True)
        rc, js, err = base._run(["capacity", "--json"])
        _rc, out, _e = base._run(["capacity"])
    assert rc == 0 and err == "", (rc, err)
    assert _spend_notes(js) == {"placemark-9z": "none_yet", "lumen": "none_yet"}, _spend_notes(js)
    assert "spend not counted" not in base._plain(out), base._plain(out)


def test_the_store_says_whether_it_read_its_file() -> None:
    """``AttributionStore.file_read``: false before a load and for a missing, corrupt or
    non-store file; true for a file it parsed. The CLI's spend index rests on it."""
    import tempfile

    from cc_usage_widget.attribution import AttributionStore

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "attribution.json"
        store = AttributionStore(path=path, projects_dir=None)
        assert store.file_read is False
        store.load()
        assert store.file_read is False, "a missing file was read"
        for bad in ("{not json", "[]", '"text"', ""):
            path.write_text(bad, encoding="utf-8")
            store.load()
            assert store.file_read is False, bad
        AttributionStore(path=path, projects_dir=None).save(force=True)
        store.load()
        assert store.file_read is True
        path.unlink()
        store.load()
        assert store.file_read is False, "a later failed load keeps the earlier answer"


# ---------------------------------------------------------------------------
# the sentence's colour is the model's tone
# ---------------------------------------------------------------------------


def test_the_sentence_colour_is_the_models_tone() -> None:
    """Every surface colours the sentence from ``control.sentence_tone``. "By memory alone,
    yes" is plain (the accounts could still say no), where the CLI's own mapping drew it
    green; "by memory alone, tight" warns; no tone is the terminal's own colour, never dim."""
    start = control.StartAnother

    def colour(verdict: str, machine: str, quota: str) -> str:
        room = control.ControlRoom(built_at=0.0, start=start(verdict, machine=machine, quota=quota))
        return bswap_cli._capacity_sentence_colour(room)

    assert colour("yes", "yes", "yes") == ""
    assert colour("tight", "tight", "yes") == "\033[38;2;250;194;46m"
    assert colour("no", "no", "yes") == "\033[38;2;245;84;84m"
    assert colour("unknown", "tight", "unknown") == "\033[38;2;250;194;46m"
    assert colour("unknown", "yes", "unknown") == ""
    assert colour("unknown", "unknown", "yes") == ""
    assert bswap_cli._capacity_sentence_colour(None) == ""

    with _world():
        _rc, out, _err = base._run(["capacity"])
    sentence = "Start another: by memory alone, yes, room for 6 · accounts not read"
    line = next(ln for ln in out.splitlines() if sentence in ln)
    assert line == f"  {bswap_cli.BOLD}{sentence}{bswap_cli.RESET}", repr(line)


# ---------------------------------------------------------------------------
# the sentence, and an unread half
# ---------------------------------------------------------------------------


def test_capacity_opens_with_the_sentence_and_an_unread_half_is_never_yes() -> None:
    """The first line under the banner is the model's sentence. The machine was read
    (room for 6) but the accounts were not: the verdict is unknown, with the reason
    ``quota_unknown``, never yes. A pass that could not read the machine is unknown
    too, and still opens with its sentence."""
    with _world():
        rc, out, err = base._run(["capacity"])
        _rc, js, _e = base._run(["capacity", "--json"])
    assert rc == 0 and err == "", (rc, err)
    lines = _lines(out)
    assert lines[0].startswith("━━━ CAPACITY"), lines[:2]
    assert lines[1] == "Start another: by memory alone, yes, room for 6 · accounts not read", lines[1]
    start = json.loads(js)["control"]["start_another"]
    assert start["verdict"] == "unknown" and start["verdict"] != "yes", start
    assert start["reasons"] == ["quota_unknown"] and start["number"] == 6, start
    assert start["sentence"] == lines[1], (start["sentence"], lines[1])

    with _world(table=None):
        base.capacity.default_table = lambda: None  # type: ignore[assignment]
        base.procs.default_table = lambda: None  # type: ignore[assignment]
        rc, out, _err = base._run(["capacity"])
        _rc, js, _e = base._run(["capacity", "--json"])
    lines = _lines(out)
    start = json.loads(js)["control"]["start_another"]
    assert start["verdict"] == "unknown" and start["number"] is None, start
    assert start["reasons"][0] == "machine_unknown", start
    assert lines[1] == start["sentence"] == "Start another: unknown, machine not read · accounts not read", lines[1]


# ---------------------------------------------------------------------------
# the joined rows
# ---------------------------------------------------------------------------


def test_sessions_prints_the_joined_rows_in_columns() -> None:
    """One row per session, the five cells of ``control.row_cells`` in columns: the
    waiting one first, its spend, its memory; lumen reported no status, so its state
    is a dash, and it has no spend row, so its spend is a dash, never $0.00. The
    helper session is no row: it is the helpers line."""
    with _world():
        rc, out, err = base._run(["capacity", "sessions"])
    assert rc == 0 and err == "", (rc, err)
    text = base._plain(out)
    assert "Sessions · 2" in text, text
    assert re.search(r"^\s*session\s+account\s+today\s+memory\s+state\s*$", text, re.M), text
    orbit = re.search(r"^\s*placemark-9z\s+—\s+\$12\.40\s+600 MB\s+waiting\s*$", text, re.M)
    lumen = re.search(r"^\s*lumen\s+—\s+—\s+400 MB\s+—\s*$", text, re.M)
    assert orbit and lumen, text
    assert orbit.start() < lumen.start(), "a waiting session sorts above a larger idle one"
    assert "$0.00" not in text and "idle" not in text, text
    assert "1 helper session · memory not read · spend not recorded" in text, text
    assert not re.search(r"^\s*helper-tool\s", text, re.M), "a helper session must not be a row"


def test_the_json_gains_one_key_and_keeps_every_existing_one() -> None:
    """The keys a script reads, in order, are the old twenty and then ``control``,
    which is the model's ``bswap.control/1`` document: the session id in full
    there, the folder's short name, no path."""
    with _world():
        rc, out, err = base._run(["capacity", "--json"])
    assert rc == 0 and err == "", (rc, err)
    doc = json.loads(out)
    assert list(doc) == TOP_KEYS, list(doc)
    assert doc["token"] == "+6" and doc["headroom"] == 6, (doc["token"], doc["headroom"])
    ctl = doc["control"]
    # Wave 3 appends "savers" (SPEC 15.7) after the four keys wave 1 published, which keep their places.
    assert list(ctl) == ["schema", "start_another", "sessions", "helpers", "savers"], list(ctl)
    assert ctl["schema"] == "bswap.control/1" and ctl["start_another"]["schema"] == "bswap.start/1", ctl
    by_name = {row["name"]: row for row in ctl["sessions"]}
    assert set(by_name) == {"placemark-9z", "lumen"}, by_name
    orbit = by_name["placemark-9z"]
    assert (orbit["session_id"], orbit["spend"], orbit["footprint"], orbit["state"]) == (
        ORBIT_SID, 12.4, 600 * MIB, "waiting"), orbit
    assert (by_name["lumen"]["spend"], by_name["lumen"]["spend_note"], by_name["lumen"]["status"]) == (
        None, "none_yet", ""), by_name["lumen"]
    assert ctl["helpers"] == {"count": 1, "footprint": None}, ctl["helpers"]


def test_a_canary_in_a_folder_an_argv_or_an_environment_never_prints() -> None:
    """The canary sits in a session's folder, its argv and its environment. It reaches no
    stream of any capacity view and no JSON. The control: the folder's own short name
    does print, so the scan reads the stream where a leak would land."""
    with _world():
        runs = {tuple(argv): base._run(argv) for argv in (
            ["capacity"], ["capacity", "sessions"], ["capacity", "--json"], ["capacity", "sessions", "--json"])}
    for argv, (rc, out, err) in runs.items():
        assert rc == 0, (argv, rc, err)
        assert CANARY not in out and CANARY not in err, f"{argv}: a secret was printed"
        assert "/clients/" not in out and "/work/" not in out, f"{argv}: a path was printed"
    assert "placemark-9z" in base._plain(runs[("capacity", "sessions")][1]), "control: the short name must print"
    assert "placemark-9z" in runs[("capacity", "--json")][1], "control: the JSON names the folder's short name"


def test_the_tui_lists_the_same_rows_as_the_command() -> None:
    """The TUI's Capacity submenu is built from the same reading: its SESSIONS section
    holds the sentence and exactly the row lines `bswap capacity sessions` prints."""
    with _world():
        view = bswap_cli._capacity_machine_view(quick=True, with_room=True)
        _rc, out, _err = base._run(["capacity", "sessions"])
    room = view["room"]
    assert [line.name for line in room.sessions] == ["placemark-9z", "lumen"], room.sessions
    entries = bswap_cli._capacity_menu_entries(view)
    labels = [label for label, _aid in entries]
    assert room.start.sentence in labels, labels
    at = labels.index("SESSIONS")
    printed = [line.rstrip() for line in base._plain(out).splitlines()]
    rows = [label for label in labels[at + 1:] if "placemark-9z" in label or label.strip().startswith("lumen")]
    assert len(rows) == 2, labels
    for label in rows:
        assert any(line.strip() == label.strip() for line in printed), (label, printed)
    assert CANARY not in "\n".join(labels)


def test_the_doctor_json_writes_an_empty_status_for_a_session_that_reported_none() -> None:
    """SPEC 13.8: a session with no status in the registry is not idle. The busy one
    keeps its word: only the empty case changed."""
    with _world():
        rc, out, _err = base._run(["doctor", "--json"])
    doc = json.loads(out)
    statuses = {rec["pid"]: rec["status"] for rec in doc["sessions"]}
    assert statuses.get(200) == "", statuses
    assert statuses.get(100) == "waiting", statuses
    assert "idle" not in statuses.values(), statuses


# ---------------------------------------------------------------------------
# the account a session is on
# ---------------------------------------------------------------------------

SEQUENCE = {
    "activeAccountNumber": 3,  # deliberately stale: the live login decides, never this field
    "accounts": {
        "2": {"email": "pat@example.com", "organizationUuid": "org-a", "alias": "pat-main"},
        "3": {"email": "sam@example.com", "organizationUuid": "org-b", "alias": "sam-side"},
    },
}
ACCOUNT_ROWS = (
    fleet_mod.SessionRow(pid=200, cwd="/work/lumen", name="lumen", status="waiting", session_id=LUMEN_SID,
                         entrypoint="cli"),
    fleet_mod.SessionRow(pid=300, cwd="/work/orbit", name="orbit-7c", status="busy", session_id=ORBIT_SID,
                         entrypoint="cli", slot=3, pinned=True),
)
"""A default-login session (lumen) and one pinned to slot 3 (orbit-7c)."""


def _accounts_run(login: dict[str, Any] | None) -> tuple[list[Any], dict[str, dict[str, Any]], str]:
    """`bswap capacity --json` and `bswap capacity sessions` over :data:`ACCOUNT_ROWS`, with
    claude-swap's ``sequence.json`` and a live login (``None``: no config file) in the
    temporary folder. The fleet stand-in attributes slots the way ``fleet.collect`` does: a
    default-login row is on ``active_slot``, a pinned row keeps its own. Returns the
    ``active_slot`` values the command passed, the JSON rows by name and the plain text."""
    passed: list[Any] = []

    def collect(**kw: Any) -> Any:
        passed.append(kw.get("active_slot", "missing"))
        rows = tuple(row if row.pinned else dataclasses.replace(row, slot=kw.get("active_slot"))
                     for row in ACCOUNT_ROWS)
        return fleet_mod.FleetSnapshot(sessions=rows)

    with base._isolated(table=_canary_table(), fleet_rows=ACCOUNT_ROWS) as ns:
        (ns.root / "backup" / "sequence.json").write_text(json.dumps(SEQUENCE), encoding="utf-8")
        if login is not None:
            (ns.root / ".claude.json").write_text(json.dumps({"oauthAccount": login}), encoding="utf-8")
        fleet_mod.collect = collect  # type: ignore[assignment]  # _isolated puts its own back
        rc, js, err = base._run(["capacity", "--json"])
        assert rc == 0 and err == "", (rc, err)
        rc, out, err = base._run(["capacity", "sessions"])
        assert rc == 0 and err == "", (rc, err)
    rows = {row["name"]: row for row in json.loads(js)["control"]["sessions"]}
    return passed, rows, base._plain(out)


def test_a_default_login_session_shows_the_active_accounts_alias() -> None:
    """Seen live: every row of `bswap capacity sessions` had a dash for its account while
    the panel named it, because a default-login session follows the active account and the
    command never said which one that is. The live login (pat in org-a) is slot 2, whose
    alias is pat-main: the default-login row is on #2 and named pat-main, read from files
    and passed to the fleet. The pinned row keeps its own slot and alias (#3, sam-side),
    never the active one: a pinned session does not follow a switch."""
    passed, rows, text = _accounts_run({"emailAddress": "pat@example.com", "organizationUuid": "org-a"})
    assert passed and set(passed) == {2}, passed
    assert (rows["lumen"]["account"], rows["lumen"]["pinned"]) == ("pat-main", False), rows["lumen"]
    assert (rows["orbit-7c"]["account"], rows["orbit-7c"]["pinned"]) == ("sam-side", True), rows["orbit-7c"]
    assert re.search(r"^\s*lumen\s+#2\s", text, re.M), text
    assert re.search(r"^\s*orbit-7c\s+#3\s", text, re.M), text
    assert "example.com" not in text and "example.com" not in json.dumps(rows), "an email reached the output"


def test_with_no_active_account_known_the_row_keeps_its_dash() -> None:
    """A dash is a figure that was not read, never a guess. With no config file, with a
    login that is in no slot (an unmanaged login), and with the right email in another
    organisation, no account is active: the default-login row has a dash and no alias,
    whatever ``activeAccountNumber`` says. The pinned row still names its own account."""
    for login in (None,
                  {"emailAddress": "kit@example.com", "organizationUuid": "org-a"},
                  {"emailAddress": "pat@example.com", "organizationUuid": "org-z"}):
        passed, rows, text = _accounts_run(login)
        assert passed and set(passed) == {None}, (login, passed)
        assert rows["lumen"]["account"] == "", (login, rows["lumen"])
        assert re.search(r"^\s*lumen\s+—\s", text, re.M), (login, text)
        assert rows["orbit-7c"]["account"] == "sam-side", (login, rows["orbit-7c"])
        assert re.search(r"^\s*orbit-7c\s+#3\s", text, re.M), (login, text)


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


def _tests() -> list[tuple[str, Any]]:
    items = [(name, obj) for name, obj in globals().items() if name.startswith("test_") and callable(obj)]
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
