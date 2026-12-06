"""Live Codex sessions that can be proven (``SPEC-CAPACITY.md`` 19.4), and the read they rest on.

A Codex row says which account a process works for and which thread it runs. Wrong, it would put
one person's work under another's name, so a row is drawn only for what the process's own open
files prove. What each test defends, and why it matters:

===  ==========================================================================  ==============================================================
 1   a list of open files that cannot be read is None, never an empty list       :func:`test_open_paths_tells_unreadable_from_empty_in_a_fixture`
 2   the live read: this process's own file, a refusal, a pid that is gone       :func:`test_open_paths_reads_this_process_and_refuses_others`
 2b  a list longer than the bound is None, never its first part                  :func:`test_open_paths_beyond_the_bound_is_none`
 3   one rollout open under its own home proves a session, field by field        :func:`test_one_rollout_under_its_home_proves_a_session`
 4   two rollouts open prove nothing: neither is known to be the one in use      :func:`test_two_rollouts_open_are_no_row`
 5   no rollout under its own home is no row (none, or one under another home)   :func:`test_no_rollout_under_its_own_home_is_no_row`
 6   an unreadable list, home or argv is no row                                  :func:`test_what_cannot_be_read_is_no_row`
 7   each home gets its own alias; a home the registry does not name gets ""     :func:`test_each_home_gets_its_own_alias`
 8   an app's engine is never a row, whatever it holds open                      :func:`test_an_app_engine_is_never_a_row`
 9   a launcher and the binary it runs are one session, with both their memory   :func:`test_a_launcher_and_its_binary_are_one_session`
10   with no current reading, or no Codex running, no file list is read          :func:`test_no_current_reading_reads_no_file_list`
11   no path, title, prompt or full thread id reaches a field or the JSON        :func:`test_no_path_title_prompt_or_full_id_reaches_a_row_or_the_json`
12   the vendor line carries the rows, says how many are proven, keeps its text  :func:`test_the_vendor_line_carries_the_rows_and_counts_them`
13   a row coming or going publishes; its memory and minutes moving do not       :func:`test_a_row_coming_or_going_publishes_and_jitter_does_not`
14   the registry's names reach only the home that proves its own account        :func:`test_home_aliases_name_only_homes_that_prove_their_account`
15   a pid whose occupant changed while it was read is no row (X4 a)             :func:`test_x4_a_pid_whose_occupant_changed_while_it_was_read_is_no_row`
16   a runtime is a session only when it runs Codex's own script (X4 b)          :func:`test_x4_a_runtime_is_a_session_only_when_it_runs_codexs_own_script`
17   an environment that was not read is no row, never the default home (X5)     :func:`test_x5_an_environment_that_was_not_read_is_no_row_never_the_default_home`
18   the live table tells an unread environment from an unset variable (X5)      :func:`test_x5_the_live_table_tells_an_unread_environment_from_an_unset_variable`
19   a tree with a member not read, or past its bound, has no figure (X11)       :func:`test_x11_a_tree_with_a_member_not_read_has_no_known_footprint`
20   under a minute the age reads <1 min (X17)                                   :func:`test_x17_a_session_under_a_minute_old_reads_under_one_minute`
21   capacity is reached by public names only; a failed read names its error     :func:`test_x18_read_checked_says_which_error_ended_the_read`
22   the default home is named only when its login predates the process (X19)    :func:`test_x19_the_default_home_is_named_only_when_its_login_predates_the_process`
===  ==========================================================================  ==============================================================

Fixtures are a :class:`~cc_usage_widget.procs.StaticTable` with synthetic names (``orbit-7c``,
``pat``, ``/work/...``). The live reads are of this process, of pid 1 (to be refused) and of a
child this test starts and reaps itself. No real Codex process, home or registry is read.

Run directly::

    CC_USAGE_WIDGET_NO_REVEAL=1 ~/.local/share/uv/tools/claude-swap/bin/python tests/test_codex_sessions.py
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import traceback
from dataclasses import replace
from pathlib import Path
from typing import Any

os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")  # never open Finder from a test
os.environ.setdefault("CC_USAGE_WIDGET_HOME", tempfile.mkdtemp(prefix="codex-sessions-test-"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cc_usage_widget import codex_sessions, procs, vendors  # noqa: E402
from cc_usage_widget.capacity import CapacitySnapshot, Machine, ToolGroup  # noqa: E402
from cc_usage_widget.procs import StaticTable  # noqa: E402

GIB = 1024**3
MIB = 1024**2
UID = os.getuid()
NOW = 1_795_000_000.0
CANARY = "CODEXROWS_CANARY_4H8_do_not_leak"

DEFAULT_HOME = "/work/home/.codex"
PAT_HOME = "/work/codex-accounts/acct-pat"
SAM_HOME = "/work/codex-accounts/acct-sam"
THREAD = "019aec3b-7d21-7f10-9a4e-5c0b8e2f6a11"
THREAD2 = "019aec4f-1111-7222-8333-944455556666"


def _rollout(home: str, thread: str = THREAD, stamp: str = "2026-12-05T09-41-07") -> str:
    return f"{home}/sessions/2026/12/05/rollout-{stamp}-{thread}.jsonl"


def _cap(procs_count: int = 3) -> CapacitySnapshot:
    return CapacitySnapshot(
        sampled_at=NOW, ok=True, machine=Machine(ram_total=16 * GIB, wanted=8 * GIB, available=4 * GIB), headroom=4,
        tools=(ToolGroup(key="chatgpt_codex", label="ChatGPT / Codex", procs=procs_count, footprint=2 * GIB),))


def _codex(pid: int, *, home: str | None = PAT_HOME, opened: Any = None, cwd: str = "/work/orbit-7c",
           age_s: float = 7500.0, footprint: int = 300 * MIB, ppid: int = 400, **over: Any) -> dict[str, Any]:
    """A Codex CLI process: the native binary, started *age_s* before NOW."""
    row: dict[str, Any] = {
        "ppid": ppid, "uid": UID, "start_us": int((NOW - age_s) * 1_000_000), "comm": "codex",
        "footprint": footprint, "cwd": cwd, "argv": ["codex"], "path": "/opt/tools/bin/codex",
        "env": {} if home is None else {"CODEX_HOME": home},
    }
    if opened is not None:
        row["open"] = list(opened)
    row.update(over)
    return row


def _table(**rows: dict[str, Any]) -> StaticTable:
    base: dict[int, dict[str, Any]] = {
        1: {"ppid": 0, "uid": 0, "comm": "launchd"},
        400: {"ppid": 1, "uid": UID, "comm": "zsh", "tdev": 0x1000005, "footprint": 4 * MIB, "argv": ["-zsh"],
              "path": "/bin/zsh", "open": []},
    }
    for key, row in rows.items():
        base[int(key.lstrip("p"))] = row
    return StaticTable(base)


def _read(table: StaticTable, accounts: Any = None, *, capacity: Any = "default") -> tuple[Any, ...]:
    cap = _cap() if capacity == "default" else capacity
    # The default home's login dated a month before every fixture process: its alias names a
    # session there (X19). The tests of an undated or later login pass their own.
    return codex_sessions.read(table, cap, {PAT_HOME: "pat"} if accounts is None else accounts, now=NOW,
                               home=DEFAULT_HOME, uid=UID, default_login_at=NOW - 30 * 86400)


# --- procs.open_paths ---------------------------------------------------------------------


def test_open_paths_tells_unreadable_from_empty_in_a_fixture() -> None:
    """A fixture says what a live read would: files, none, unreadable, gone. "Unreadable" must
    stay None: read as an empty list it would say "holds no session file" about a process
    nobody looked at."""
    table = StaticTable({
        10: {"open": ["/work/orbit/a.txt", "/dev/null"]},
        11: {"open": []},
        12: {"argv": ["codex"]},
    })
    assert table.open_paths(10) == ("/work/orbit/a.txt", "/dev/null")
    assert table.open_paths(11) == ()
    assert table.open_paths(12) is None, "no list read is None, never ()"
    assert table.open_paths(13) is None, "a pid that is gone is None"


def test_open_paths_reads_this_process_and_refuses_others() -> None:
    """The live read through libproc: this process's own temporary file is listed while open
    and gone once closed; launchd (root's) is refused as None, never (); a pid that has ended
    is None. Each read is of a process this test owns or is refused."""
    if sys.platform != "darwin":
        return
    with tempfile.NamedTemporaryFile(prefix="orbit-7c-") as handle:
        real = os.path.realpath(handle.name)
        got = procs.open_paths(os.getpid())
        assert isinstance(got, tuple) and real in got, "an open file of this process is listed"
        table = procs.LibprocTable()
        via_table = table.open_paths(os.getpid())
        assert isinstance(via_table, tuple) and real in via_table
    after = procs.open_paths(os.getpid())
    assert isinstance(after, tuple) and real not in after, "a closed file is not listed"
    assert procs.open_paths(1) is None, "another user's process is unreadable: None, never ()"
    child = subprocess.Popen(["/usr/bin/true"])
    child.wait()
    assert procs.open_paths(child.pid) is None, "a pid that has ended is None"


def test_open_paths_beyond_the_bound_is_none() -> None:
    """A list longer than the bound is not read whole: a second rollout past the cut would go
    unseen and one rollout would "prove" a session. So it is None, never the first part. The
    bound is lowered for this test only, on this process's own descriptors."""
    if sys.platform != "darwin":
        return
    saved = procs.OPEN_PATHS_MAX
    handles = [tempfile.TemporaryFile() for _ in range(6)]
    try:
        procs.OPEN_PATHS_MAX = 4
        assert procs.open_paths(os.getpid()) is None, "more descriptors than the bound"
        procs.OPEN_PATHS_MAX = 4096
        assert isinstance(procs.open_paths(os.getpid()), tuple), "the control: under the bound it reads"
    finally:
        procs.OPEN_PATHS_MAX = saved
        for handle in handles:
            handle.close()


# --- codex_sessions.read ------------------------------------------------------------------


def test_one_rollout_under_its_home_proves_a_session() -> None:
    """The one shape that proves a session: a Codex CLI holding exactly one rollout open under
    its own home's sessions folder. Every field literal, so the alias, the thirteen characters
    of the thread, the memory with its children and the age are each pinned."""
    table = _table(
        p501=_codex(501, opened=[_rollout(PAT_HOME), "/work/orbit-7c/README.md", "/dev/null"]),
        p502={"ppid": 501, "uid": UID, "footprint": 20 * MIB, "argv": ["/bin/zsh", "-c", "make"], "path": "/bin/zsh"},
    )
    rows = _read(table)
    assert len(rows) == 1, rows
    row = rows[0]
    assert (row.pid, row.start_us) == (501, int((NOW - 7500.0) * 1_000_000))
    assert row.place == "orbit-7c"
    assert row.account == "pat"
    assert row.thread == "019aec3b-7d21"
    assert row.footprint == 320 * MIB, "the process and its child"
    assert row.running_for == 7500.0
    assert row.text == "orbit-7c · pat · thread 019aec3b-7d21 · 320 MB · 2 h", row.text
    assert (row.names, row.figure) == ("orbit-7c · pat · thread 019aec3b-7d21", "320 MB · 2 h"), (row.names, row.figure)
    assert row.tip == ("A Codex session in orbit-7c, signed in as pat, on thread 019aec3b-7d21: proven by the one "
                       "session file it holds open; it holds 320 MB with its children, and it has run for 2 h."), row.tip


def test_two_rollouts_open_are_no_row() -> None:
    """The ChatGPT app's engine held 4 and 15 rollouts open at once on 5 December 2026. Two open
    rollouts cannot say which thread the person is in, so they prove nothing; a compressed or
    forked rollout beside the live one spoils the proof the same way."""
    two = _table(p501=_codex(501, opened=[_rollout(PAT_HOME), _rollout(PAT_HOME, THREAD2, "2026-12-05T10-02-11")]))
    assert _read(two) == ()
    zst = _rollout(PAT_HOME, THREAD2, "2026-12-01T08-00-00") + ".zst"
    with_old = _table(p501=_codex(501, opened=[_rollout(PAT_HOME), zst]))
    assert _read(with_old) == ()
    forked = f"{PAT_HOME}/sessions/2026/12/05/rollout-2026-12-05T09-41-07-{THREAD}_{THREAD2}.jsonl"
    assert _read(_table(p501=_codex(501, opened=[forked]))) == (), "a name that does not parse proves nothing"


def test_no_rollout_under_its_own_home_is_no_row() -> None:
    """No rollout open, or one under ANOTHER home's sessions folder, or a file merely named like
    a rollout outside the sessions folder: none of them is this process's session."""
    assert _read(_table(p501=_codex(501, opened=["/work/orbit-7c/README.md"]))) == ()
    assert _read(_table(p501=_codex(501, opened=[]))) == ()
    other = _table(p501=_codex(501, opened=[_rollout(SAM_HOME)]))
    assert _read(other, {PAT_HOME: "pat", SAM_HOME: "sam"}) == (), "a rollout of another home proves nothing"
    stray = _table(p501=_codex(501, opened=[f"{PAT_HOME}/backups/rollout-2026-12-05T09-41-07-{THREAD}.jsonl"]))
    assert _read(stray) == ()


def test_what_cannot_be_read_is_no_row() -> None:
    """A file list, a home or an argv that could not be read is no row: never a guess. A home
    that is empty or relative cannot be placed; another user's process is not this user's."""
    good = [_rollout(PAT_HOME)]
    assert _read(_table(p501=_codex(501, opened=None))) == (), "an unreadable file list"
    assert _read(_table(p501=_codex(501, opened=good, argv=None))) == (), "an unreadable argv"
    assert _read(_table(p501=_codex(501, home="", opened=good))) == (), "an empty CODEX_HOME"
    assert _read(_table(p501=_codex(501, home="acct-pat", opened=good))) == (), "a relative CODEX_HOME"
    # A relative home is relative to the Codex process's folder, which the reader does not
    # stand in: resolved against the reader's own folder it could land on a rollout by chance.
    saved = os.getcwd()
    with tempfile.TemporaryDirectory(prefix="codex-rel-") as here:
        try:
            os.chdir(here)
            by_chance = _rollout(os.path.join(os.path.realpath(here), "acct-pat"))
            assert _read(_table(p501=_codex(501, home="acct-pat", opened=[by_chance]))) == (), \
                "a relative CODEX_HOME is never resolved against the reader's folder"
        finally:
            os.chdir(saved)
    assert _read(_table(p501=_codex(501, opened=good, uid=0))) == (), "not this user's"
    # The control: the same process with everything readable is a row.
    assert len(_read(_table(p501=_codex(501, opened=good)))) == 1


def test_each_home_gets_its_own_alias() -> None:
    """The alias is the one the registry gives the process's own home: a session on pat's home
    is never drawn as sam's, the default home takes the alias the registry gives it, and a home
    the registry does not name is "" with a tip that says so."""
    table = _table(
        p501=_codex(501, home=PAT_HOME, opened=[_rollout(PAT_HOME)], age_s=900.0),
        p511=_codex(511, home=None, opened=[_rollout(DEFAULT_HOME, THREAD2)], age_s=600.0, cwd="/work/vega"),
        p521=_codex(521, home="/work/codex-accounts/acct-new", age_s=300.0, cwd="/work/lyra",
                    opened=[_rollout("/work/codex-accounts/acct-new", "019aed00-aaaa-7bbb-8ccc-9ddd0eee1fff")]),
    )
    rows = _read(table, {PAT_HOME: "pat", DEFAULT_HOME: "sam"})
    assert [(r.pid, r.place, r.account, r.thread) for r in rows] == [
        (501, "orbit-7c", "pat", "019aec3b-7d21"), (511, "vega", "sam", "019aec4f-1111"),
        (521, "lyra", "", "019aed00-aaaa")], rows
    assert rows[2].text == "lyra · — · thread 019aed00-aaaa · 300 MB · 5 min", rows[2].text
    assert "a Codex home the panel's registry does not name" in rows[2].tip, rows[2].tip
    unnamed_default = _read(table, {PAT_HOME: "pat"})
    assert unnamed_default[1].account == ""
    assert "the default Codex home, whose account the panel's registry does not name" in unnamed_default[1].tip
    # CODEX_HOME set to the default home is the default home.
    same = _table(p511=_codex(511, home=DEFAULT_HOME, opened=[_rollout(DEFAULT_HOME)]))
    assert [r.account for r in _read(same, {DEFAULT_HOME: "sam"})] == ["sam"]


def test_an_app_engine_is_never_a_row() -> None:
    """The codex binary inside an app bundle serves the app's threads: one rollout open there is
    one of many over its life, not a session the person started (SPEC 16.5 keeps it apart from
    a CLI the same way). Neither the app's engine nor the app itself is a row."""
    engine = {"ppid": 663, "uid": UID, "start_us": int((NOW - 60) * 1e6), "footprint": 90 * MIB, "cwd": "/",
              "argv": ["/Applications/Codex.app/Contents/Resources/codex", "app-server"],
              "path": "/Applications/Codex.app/Contents/Resources/codex", "env": {},
              "open": [_rollout(DEFAULT_HOME)]}
    app = {"ppid": 1, "uid": UID, "footprint": 400 * MIB, "argv": ["/Applications/Codex.app/Contents/MacOS/Codex"],
           "path": "/Applications/Codex.app/Contents/MacOS/Codex", "env": {}, "open": [_rollout(DEFAULT_HOME)]}
    assert _read(_table(p663=app, p700=engine), {DEFAULT_HOME: "sam"}) == ()


BUNDLED = "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"
HELPER = ("/Applications/ChatGPT.app/Contents/Frameworks/Codex Framework.framework/Versions/1/Helpers/"
          "Codex (Aperitif).app/Contents/MacOS/Codex (Aperitif)")


def test_the_command_line_an_app_ships_in_its_bundle_is_a_session_when_the_app_did_not_start_it() -> None:
    """On the build Mac the ``codex`` command is a script that runs the binary inside the ChatGPT
    app's bundle, the very program the app's engine runs (measured on 5 December 2026 with a real
    ``codex exec``: the first build looked only outside app bundles and proved no session there).
    Who started it tells them apart: a run started by a shell is a session; the same binary
    started by a process of that bundle is the app's engine and no row, even with one rollout
    open; and a parent that cannot be read proves nothing."""
    run = _codex(710, home=None, opened=[_rollout(DEFAULT_HOME)], argv=["codex", "exec"], path=BUNDLED)
    rows = _read(_table(p710=run), {DEFAULT_HOME: "sam"})
    assert [(r.pid, r.account, r.thread) for r in rows] == [(710, "sam", THREAD[:13])], rows
    helper = {"ppid": 1, "uid": UID, "footprint": 200 * MIB, "argv": [HELPER], "path": HELPER, "env": {}, "open": []}
    engine = dict(run, ppid=720, argv=["codex", "app-server"])
    assert _read(_table(p720=helper, p721=engine), {DEFAULT_HOME: "sam"}) == (), "the app's own engine is no session"
    orphan = dict(run, ppid=999)  # no such process in the table: its executable cannot be read
    assert _read(_table(p730=orphan), {DEFAULT_HOME: "sam"}) == (), "an unread parent proves nothing"
    # A run detached from its shell is a child of launchd, which is outside the bundle: a session.
    launchd = {"ppid": 0, "uid": 0, "comm": "launchd", "path": "/sbin/launchd"}
    assert [r.pid for r in _read(_table(p1=launchd, p740=dict(run, ppid=1)), {DEFAULT_HOME: "sam"})] == [740]


def test_a_launcher_and_its_binary_are_one_session() -> None:
    """``node .../bin/codex.js`` starts the native binary, and both are Codex roots. Should both
    hold the rollout, they are one session: the launcher's row, whose memory holds the
    binary's. Should only the binary hold it, the binary's row stands alone."""
    launcher = _codex(601, opened=[_rollout(PAT_HOME)], argv=["node", "/opt/tools/lib/codex/bin/codex.js"],
                      path="/opt/tools/bin/node", footprint=60 * MIB, age_s=1200.0)
    binary = _codex(602, ppid=601, opened=[_rollout(PAT_HOME)], footprint=240 * MIB, age_s=1199.0)
    rows = _read(_table(p601=launcher, p602=binary))
    assert [(r.pid, r.footprint) for r in rows] == [(601, 300 * MIB)], rows
    alone = _read(_table(p601=dict(launcher, open=[]), p602=binary))
    assert [(r.pid, r.footprint) for r in alone] == [(602, 240 * MIB)], alone


class _Counting(StaticTable):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.lists = 0

    def open_paths(self, pid: int) -> tuple[str, ...] | None:
        self.lists += 1
        return super().open_paths(pid)


def test_no_current_reading_reads_no_file_list() -> None:
    """The file lists cost a call per descriptor, so they are read only while a current Capacity
    reading holds a running Codex group. No reading, a failed one, or none of Codex: no list
    is read and nothing is claimed."""
    rows = {501: _codex(501, opened=[_rollout(PAT_HOME)])}
    for capacity in (None, replace(_cap(), ok=False), replace(_cap(), tools=()), _cap(0)):
        table = _Counting(rows)
        assert codex_sessions.read(table, capacity, {PAT_HOME: "pat"}, now=NOW, home=DEFAULT_HOME, uid=UID) == ()
        assert table.lists == 0, capacity
    table = _Counting(rows)
    assert len(codex_sessions.read(table, _cap(), {PAT_HOME: "pat"}, now=NOW, home=DEFAULT_HOME, uid=UID)) == 1
    assert table.lists == 1, "the control: a running group reads the list"


def test_no_path_title_prompt_or_full_id_reaches_a_row_or_the_json() -> None:
    """A row goes to a menu, a tooltip and ``--json``. A canary in the folder's path, the home's
    path, the prompt in the argv, another open file's name and the environment reaches none of
    them, and the thread is its first thirteen characters, never the whole id."""
    home = f"/work/{CANARY}/acct-pat"
    table = _table(p501=_codex(
        501, home=home, cwd=f"/work/{CANARY}/orbit-7c", argv=["codex", f"fix the {CANARY} prompt"],
        opened=[_rollout(home), f"/work/{CANARY}/thread title.md"], env={"CODEX_HOME": home, "SECRET": CANARY}))
    rows = _read(table, {home: "pat"})
    assert len(rows) == 1 and rows[0].account == "pat"
    blob = repr(rows) + json.dumps(vendors.to_json(vendors.build(_cap(), None, now=NOW, codex_rows=rows)))
    assert CANARY not in blob, blob
    assert THREAD not in blob and THREAD[:14] not in blob, "the full thread id never leaves"
    assert "/work" not in blob and "sessions/" not in blob and "rollout" not in blob, blob


def test_two_threads_started_together_are_told_apart() -> None:
    """E6 of the wave 7 join: thread ids are UUIDv7, whose first 8 characters are a clock that
    two threads started within about 65 s share. Two sessions started together must not read
    as one thread: the row shows the first 13 characters (the 8 and the 4 after them, with
    their dash), which the random part tells apart."""
    first = "019aec3b-7d21-7f10-9a4e-5c0b8e2f6a11"
    twin = "019aec3b-9f02-7c33-8d10-0a1b2c3d4e5f"  # same first 8: started within the same ~65 s
    rows = _read(_table(
        p501=_codex(501, opened=[_rollout(PAT_HOME, first)], age_s=120.0, cwd="/work/orbit-7c"),
        p502=_codex(502, opened=[_rollout(PAT_HOME, twin, "2026-12-05T09-41-30")], age_s=97.0, cwd="/work/vega"),
    ))
    assert [r.thread for r in rows] == ["019aec3b-7d21", "019aec3b-9f02"], [r.thread for r in rows]
    assert rows[0].thread != rows[1].thread
    assert "thread 019aec3b-7d21 ·" in rows[0].text and "thread 019aec3b-9f02 ·" in rows[1].text


def test_a_row_gives_its_names_and_its_figure_apart() -> None:
    """E5 of the wave 7 join: a native submenu row is (names, figure), and when it is too wide
    the names are cut and the figure kept whole, so the memory and the age survive a narrow
    menu. text stays exactly names + ' · ' + figure, for every state a row can be in: read,
    memory unread, start unread, both unread, and with no alias."""
    dot = " " + chr(183) + " "
    cases = {
        "read": (dict(), "orbit-7c · pat · thread 019aec3b-7d21", "300 MB · 2 h"),
        "memory unread": (dict(footprint=None), "orbit-7c · pat · thread 019aec3b-7d21", "— · 2 h"),
        "start unread": (dict(start_us=0), "orbit-7c · pat · thread 019aec3b-7d21", "300 MB · —"),
        "both unread": (dict(footprint=None, start_us=0), "orbit-7c · pat · thread 019aec3b-7d21", "— · —"),
    }
    for why, (over, names, figure) in cases.items():
        proc = _codex(501, opened=[_rollout(PAT_HOME)], **over)
        if proc.get("footprint", 0) is None:
            del proc["footprint"]  # a fixture's unread memory is a missing key
        rows = _read(_table(p501=proc))
        assert len(rows) == 1, (why, rows)
        row = rows[0]
        assert (row.names, row.figure) == (names, figure), (why, row.names, row.figure)
        assert row.text == row.names + dot + row.figure, (why, row.text)
    no_alias = _read(_table(p501=_codex(501, opened=[_rollout(PAT_HOME)])), {})
    assert no_alias[0].names == "orbit-7c · — · thread 019aec3b-7d21", no_alias[0].names
    assert no_alias[0].text == no_alias[0].names + dot + no_alias[0].figure
    from dataclasses import fields
    assert [f.name for f in fields(codex_sessions.CodexSession)][-2:] == ["names", "figure"], "two new LAST fields"


# --- vendors -----------------------------------------------------------------------------


def _rows(*threads: str) -> tuple[Any, ...]:
    table = _table(**{f"p{501 + n}": _codex(501 + n, opened=[_rollout(PAT_HOME, t)], age_s=7500.0 - n,
                                            cwd=f"/work/orbit-{n}") for n, t in enumerate(threads)})
    return _read(table)


def test_the_vendor_line_carries_the_rows_and_counts_them() -> None:
    """The Codex line keeps its text (a count of processes is still processes) and gains its
    proven sessions as rows; its tip says how many of its processes they are. With no rows the
    tip says nothing of sessions; the Antigravity line never carries rows."""
    plain = vendors.build(_cap(4), None, now=NOW)
    one = vendors.build(_cap(4), None, now=NOW, codex_rows=_rows(THREAD))
    two = vendors.build(_cap(4), None, now=NOW, codex_rows=_rows(THREAD, THREAD2))
    assert plain[0].rows == () and plain[0].text == one[0].text == two[0].text == "ChatGPT / Codex · 4 processes · 2.0 GB · — today"
    assert [r.thread for r in one[0].rows] == ["019aec3b-7d21"]
    assert [r.thread for r in two[0].rows] == ["019aec3b-7d21", "019aec4f-1111"]
    assert "proven" not in plain[0].tip, plain[0].tip
    assert one[0].tip.endswith(" 1 of its processes is a proven Codex session, listed beneath it."), one[0].tip
    assert two[0].tip.endswith(" 2 of its processes are proven Codex sessions, listed beneath it."), two[0].tip
    assert one[0].tip.startswith(plain[0].tip), "the tip keeps what it said and adds the count"
    # A proven row keeps the line in use even with no current group of processes.
    alone = vendors.build(None, None, now=NOW, codex_rows=_rows(THREAD))
    assert [line.key for line in alone] == ["codex"] and len(alone[0].rows) == 1
    doc = vendors.to_json(two)
    assert doc["lines"][0]["rows"] == [
        {"place": "orbit-0", "account": "pat", "thread": "019aec3b-7d21", "footprint": 300 * MIB, "running_for": 7500},
        {"place": "orbit-1", "account": "pat", "thread": "019aec4f-1111", "footprint": 300 * MIB, "running_for": 7499},
    ], doc["lines"][0]["rows"]


def test_a_row_coming_or_going_publishes_and_jitter_does_not() -> None:
    """A publish rebuilds the menu. A row coming or going, or moving to another thread, is a
    change a person can see; its memory moving a few MB and its minutes ticking are not."""
    rows = _rows(THREAD)
    base = vendors.display_key(vendors.build(_cap(4), None, now=NOW, codex_rows=rows))
    jitter = (replace(rows[0], footprint=rows[0].footprint + 3 * MIB, running_for=rows[0].running_for + 60),)
    assert vendors.display_key(vendors.build(_cap(4), None, now=NOW, codex_rows=jitter)) == base
    assert vendors.display_key(vendors.build(_cap(4), None, now=NOW)) != base, "a row going"
    assert vendors.display_key(vendors.build(_cap(4), None, now=NOW, codex_rows=_rows(THREAD, THREAD2))) != base
    moved = (replace(rows[0], thread="019aec4f-1111"),)
    assert vendors.display_key(vendors.build(_cap(4), None, now=NOW, codex_rows=moved)) != base, "another thread"


# --- codex_accounts.home_aliases ---------------------------------------------------------


def test_home_aliases_name_only_homes_that_prove_their_account() -> None:
    """The registry's alias reaches a home only when the home's own ``auth.json`` claims the
    account its folder is named for (a copied folder would lend one account's name to
    another's session), and the default home takes the alias of the account it is logged in
    as. An account with no alias gives no name. Temporary folders only."""
    from cc_usage_widget import codex_accounts

    with tempfile.TemporaryDirectory(prefix="codex-homes-") as root:
        base = Path(root)
        accounts = base / "codex-accounts"
        for folder, claims in (("acct-pat", "acct-pat"), ("acct-sam", "acct-other"), ("acct-kim", "acct-kim")):
            (accounts / folder).mkdir(parents=True, mode=0o700)
            auth = accounts / folder / "auth.json"
            auth.write_text(json.dumps({"tokens": {"account_id": claims}}), encoding="utf-8")
            os.chmod(auth, 0o600)
        default = base / "dot-codex"
        default.mkdir(mode=0o700)
        (default / "auth.json").write_text(json.dumps({"tokens": {"account_id": "acct-pat"}}), encoding="utf-8")
        os.chmod(default / "auth.json", 0o600)
        registry_path = base / "codex_accounts.json"
        registry_path.write_text(json.dumps({"version": 1, "accounts": [
            {"account_id": "acct-pat", "alias": "pat"}, {"account_id": "acct-sam", "alias": "sam"},
            {"account_id": "acct-kim", "alias": ""}]}), encoding="utf-8")
        got = codex_accounts.home_aliases(
            codex_accounts.Registry(registry_path),
            codex_accounts.CredentialStore(accounts, auth_path=default / "auth.json"))
        assert got == {str(accounts / "acct-pat"): "pat", str(default): "pat"}, got


# --- wave 7 fix round: X4, X5, X11, X17, X18, X19 ----------------------------------------


class _Replaced(StaticTable):
    """A pid whose occupant changes while its open files are read: the process that held the
    rollout ends and another takes its pid, with its own start and its own folder."""

    def __init__(self, procs_: Any, pid: int, after: dict[str, Any]) -> None:
        super().__init__(procs_)
        self._pid, self._after = pid, after

    def open_paths(self, pid: int) -> tuple[str, ...] | None:
        got = super().open_paths(pid)
        if pid == self._pid:
            self._procs[pid] = dict(self._after)
        return got


def test_x4_a_pid_whose_occupant_changed_while_it_was_read_is_no_row() -> None:
    """X4 (a): the argv, home and open files are read one call at a time. Should the process end
    and another take its pid between them, a row would join the first one's start with the
    second one's folder: a row for a process that is not the one that held the rollout. The
    info is read once more after the last read, and the row is made only when the start is the
    one read first (the identity rule Stop uses)."""
    first = _codex(501, opened=[_rollout(PAT_HOME)], age_s=7500.0, cwd="/work/orbit-7c")
    successor = _codex(501, opened=[], age_s=1.0, cwd="/work/lyra")
    base = {1: {"ppid": 0, "uid": 0, "comm": "launchd"},
            400: {"ppid": 1, "uid": UID, "comm": "zsh", "argv": ["-zsh"], "path": "/bin/zsh", "open": []},
            501: first}
    assert _read(_Replaced(base, 501, successor)) == (), "an occupant that changed is no row"
    # The control: the same table without the change proves the session.
    assert [r.place for r in _read(StaticTable(base))] == ["orbit-7c"]
    # And a process that ended outright while it was read is no row either.
    class _Gone(_Replaced):
        def open_paths(self, pid: int) -> tuple[str, ...] | None:
            got = StaticTable.open_paths(self, pid)
            if pid == self._pid:
                del self._procs[pid]
            return got

    assert _read(_Gone(base, 501, successor)) == (), "a process that ended while it was read is no row"


def test_x4_a_runtime_is_a_session_only_when_it_runs_codexs_own_script() -> None:
    """X4 (b): ``node -e codex`` holding a rollout is not the Codex CLI: the word codex in its
    arguments proves nothing. A runtime (node, bun, deno, python) is a session only when the
    first argument that is not an option is a script whose last part is codex, codex.js,
    codex.mjs or codex.cjs."""
    rollout = [_rollout(PAT_HOME)]
    node = "/opt/tools/bin/node"
    refused = {
        "node -e codex": ["node", "-e", "codex"],
        "node --eval codex": ["node", "--eval", "codex"],
        "node -p codex": ["node", "-p", "codex"],
        "python -c codex": ["python3", "-c", "codex"],
        "python -m codex": ["python3", "-m", "codex"],
        "another script, codex as its argument": ["node", "/work/orbit/tool.js", "codex"],
        "a runtime named codex running another script": ["codex", "/work/orbit/tool.js"],
    }
    for why, argv in refused.items():
        path = "/usr/bin/python3" if argv[0].startswith("python") else node
        got = _read(_table(p601=_codex(601, opened=rollout, argv=argv, path=path)))
        assert got == (), (why, got)
    accepted = ("/opt/tools/lib/codex/bin/codex.js", "/opt/tools/lib/codex/bin/codex.mjs",
                "/opt/tools/lib/codex/bin/codex.cjs", "/opt/tools/bin/codex")
    for script in accepted:
        got = _read(_table(p601=_codex(601, opened=rollout, argv=["node", "--no-warnings", script, "exec"],
                                       path=node)))
        assert [r.pid for r in got] == [601], (script, got)
    # A runtime the engine knows but a Codex CLI does not run under is not a session either.
    assert codex_sessions._session_process(["ruby", "/opt/tools/lib/codex/bin/codex.js"], "/opt/tools/bin/ruby",
                                           "/bin/zsh") is False


def test_x5_an_environment_that_was_not_read_is_no_row_never_the_default_home() -> None:
    """X5: libproc answers None both for a variable that is not set and for an environment it
    could not read. Read as "not set", an unread environment put a session on the default home
    and gave it the default home's account. The table now tells the two apart, and an unread
    environment is no row."""
    unread = _codex(511, home=None, opened=[_rollout(DEFAULT_HOME)])
    del unread["env"]  # a fixture's unread environment is a missing key
    assert _read(_table(p511=unread), {DEFAULT_HOME: "sam"}, ) == (), "an unread environment"
    # The control: read and not set is the default home.
    unset = _codex(511, home=None, opened=[_rollout(DEFAULT_HOME)])
    assert [r.account for r in _read(_table(p511=unset), {DEFAULT_HOME: "sam"})] == ["sam"]
    table = StaticTable({10: {"env": None}, 11: {"env": {}}, 12: {"env": {"CODEX_HOME": "/work/h"}}})
    assert table.env_lookup(10, "CODEX_HOME") == (False, None), "not read"
    assert table.env_lookup(11, "CODEX_HOME") == (True, None), "read, not set"
    assert table.env_lookup(12, "CODEX_HOME") == (True, "/work/h")
    assert table.env_lookup(13, "CODEX_HOME") == (False, None), "a pid that is gone"
    assert table.env_value(10, "CODEX_HOME") is None and table.env_value(11, "CODEX_HOME") is None, \
        "env_value keeps its behaviour for its other callers"


def test_x5_the_live_table_tells_an_unread_environment_from_an_unset_variable() -> None:
    """The live read, of this process only: a key it holds, a key it does not hold, and launchd
    (root's), whose environment this user cannot read."""
    if sys.platform != "darwin":
        return
    table = procs.LibprocTable()
    key = "CODEX_SESSIONS_TEST_KEY"
    assert table.env_lookup(os.getpid(), "CODEX_SESSIONS_NOT_SET_9Q") == (True, None)
    assert table.env_lookup(os.getpid(), "CC_USAGE_WIDGET_NO_REVEAL") == (True, "1")
    assert table.env_lookup(1, "PATH") == (False, None), "root's environment is not read"
    import time as _time

    def child_lookup(argv: list[str]) -> tuple[bool, str | None]:
        child = subprocess.Popen(argv, env={key: "orbit-7c"})
        try:
            got: tuple[bool, str | None] = (False, None)
            for _ in range(40):
                got = table.env_lookup(child.pid, key)
                if got[0]:
                    break
                _time.sleep(0.05)
            return got
        finally:
            child.terminate()
            child.wait()

    assert child_lookup([sys.executable, "-c", "import time; time.sleep(5)"]) == (True, "orbit-7c")
    # A platform binary: on the build Mac the kernel gives its argv and none of its environment
    # (measured on 5 December 2026), while GitHub's runner hands the environment over. Either
    # the variable is read or the environment is unread: for a process that holds the variable
    # the answer is never "read, and not set". The rule itself is pinned without a live
    # process in the test after this one.
    assert child_lookup(["/bin/sleep", "5"]) in ((False, None), (True, "orbit-7c"))
    assert table.env_value(os.getpid(), "CODEX_SESSIONS_NOT_SET_9Q") is None


def test_x5_an_answer_with_no_variable_at_all_is_unread_whatever_the_machine() -> None:
    """The rule of ``LibprocTable.env_lookup`` on the kernel's own answer, with no live process:
    whether a kernel withholds a platform binary's environment differs between machines (the
    build Mac does, GitHub's runner does not), so the live test cannot pin it. An answer that
    holds the arguments and not a single ``KEY=value`` is an environment that was not read,
    never one in which the variable is not set; an answer the kernel refused is unread too."""
    if sys.platform != "darwin":
        return
    table = procs.LibprocTable()
    answers: dict[int, Any] = {
        11: (2, [b"/bin/sleep", b"5"]),                                   # the arguments only
        12: (2, [b"python", b"-c", b"CODEX_HOME=/work/acct", b"LANG=C"]),  # read, the key set
        13: (2, [b"python", b"-c", b"LANG=C"]),                            # read, the key not set
        14: None,                                                          # the kernel refused
    }
    table._procargs = lambda pid: answers[pid]  # type: ignore[method-assign]
    assert table.env_lookup(11, "CODEX_HOME") == (False, None), "no variable at all read as not set"
    assert table.env_lookup(12, "CODEX_HOME") == (True, "/work/acct")
    assert table.env_lookup(13, "CODEX_HOME") == (True, None)
    assert table.env_lookup(14, "CODEX_HOME") == (False, None)
    # An argument that holds an equals sign is not the environment.
    answers[15] = (2, [b"env", b"A=B"])
    assert table.env_lookup(15, "A") == (False, None)


def test_x11_a_tree_with_a_member_not_read_has_no_known_footprint() -> None:
    """X11: the figure is "the process with its children". A child that exists and whose memory
    could not be read (or one of another user, which this user cannot read) makes the whole
    figure unknown: drawn as the sum of the rest it would be a partial tree shown as a whole. A
    child that ended between the list and its read is simply not counted."""
    rollout = [_rollout(PAT_HOME)]
    unread_child = {"ppid": 501, "uid": UID, "argv": ["/bin/zsh"], "path": "/bin/zsh"}  # no footprint
    rows = _read(_table(p501=_codex(501, opened=rollout), p502=unread_child))
    assert [r.footprint for r in rows] == [None], rows
    assert rows[0].figure == "— · 2 h", rows[0].figure
    foreign = {"ppid": 501, "uid": 0, "ruid": 0, "footprint": 50 * MIB, "path": "/usr/bin/sudo"}
    rows = _read(_table(p501=_codex(501, opened=rollout), p502=foreign))
    assert [r.footprint for r in rows] == [None], "another user's child is not read: unknown, never left out"

    class _Ends(StaticTable):
        def usage(self, pid: int) -> Any:
            if pid == 502:
                self._procs.pop(502, None)  # it ends between the list and its read
            return super().usage(pid)

    ended = _Ends({**_table()._procs, 501: _codex(501, opened=rollout),
                   502: {"ppid": 501, "uid": UID, "footprint": 20 * MIB}})
    assert [r.footprint for r in _read(ended)] == [300 * MIB], "an ended child is not counted"
    # The control: a child read is counted.
    both = _table(p501=_codex(501, opened=rollout), p502={"ppid": 501, "uid": UID, "footprint": 20 * MIB})
    assert [r.footprint for r in _read(both)] == [320 * MIB]


def test_x11_a_walk_that_stops_at_its_bound_gives_no_figure() -> None:
    """X11: the walk of a tree stops at 4,096 members. A tree larger than that is not summed:
    the sum so far would be a known figure for a tree only partly read."""
    rollout = [_rollout(PAT_HOME)]
    big = {f"p{1000 + n}": {"ppid": 501, "uid": UID, "footprint": 1} for n in range(4096)}
    rows = _read(_table(p501=_codex(501, opened=rollout, footprint=1), **big))
    assert [r.footprint for r in rows] == [None], [r.footprint for r in rows]
    under = {f"p{1000 + n}": {"ppid": 501, "uid": UID, "footprint": 1} for n in range(4095)}
    rows = _read(_table(p501=_codex(501, opened=rollout, footprint=1), **under))
    assert [r.footprint for r in rows] == [4096], "the control: 4,096 members are read whole"


def test_x17_a_session_under_a_minute_old_reads_under_one_minute() -> None:
    """X17: a session four seconds old drew '439 MB · 0 min' on a live run. Zero minutes reads
    as nothing running; under a minute the age is '<1 min', in the figure and in the tip."""
    rows = _read(_table(p501=_codex(501, opened=[_rollout(PAT_HOME)], age_s=4.0, footprint=439 * MIB)))
    assert rows[0].figure == "439 MB · <1 min", rows[0].figure
    assert "it has run for <1 min." in rows[0].tip, rows[0].tip
    rows = _read(_table(p501=_codex(501, opened=[_rollout(PAT_HOME)], age_s=60.0)))
    assert rows[0].figure == "300 MB · 1 min", "the control: a minute is a minute"


def test_x18_codex_sessions_uses_only_capacitys_public_names() -> None:
    """X18: a second copy of the engine's rule drifts and fails silently. The module reaches
    capacity only by public names, and those names say what the engine says."""
    from cc_usage_widget import capacity

    source = Path(codex_sessions.__file__).read_text(encoding="utf-8")
    private = re.findall(r"capacity\.(?:[A-Za-z]\w*\.)*_\w+", source)
    assert not private, private
    imported = re.findall(r"from \.capacity import ([^\n]+)", source)
    assert not [name for line in imported for name in line.split(",") if name.strip().startswith("_")], imported
    assert capacity.codex_work(["codex", "exec"], "/opt/tools/bin/codex") == "cli"
    assert capacity.codex_work(["node", "/opt/tools/lib/codex/bin/codex.js"], "/opt/tools/bin/node") == "cli"
    assert capacity.codex_work([BUNDLED, "app-server"], BUNDLED) == "engine"
    assert capacity.codex_work(["gemini"], "/opt/tools/bin/gemini") == "", "Gemini is not Codex"
    assert capacity.codex_work(["zsh"], "/bin/zsh") == ""
    assert [capacity.age_words(s) for s in (59, 600, 7500, 400_000)] == ["0 min", "10 min", "2 h", "4 d"]


def test_x18_read_checked_says_which_error_ended_the_read() -> None:
    """X18: the catch-all stays (a reader of the room never breaks the pass) but a failure in it
    is no longer silent: read_checked gives the rows and the error's type name, '' when none,
    so the worker can log one line per failing streak. The name is a type name, never its
    message, which can hold a path."""

    class _Broken(StaticTable):
        def pids(self) -> Any:
            raise RuntimeError(f"/work/{CANARY}")

    rows, error = codex_sessions.read_checked(_Broken({}), _cap(), {}, now=NOW, home=DEFAULT_HOME, uid=UID)
    assert (rows, error) == ((), "RuntimeError"), (rows, error)
    good = _table(p501=_codex(501, opened=[_rollout(PAT_HOME)]))
    rows, error = codex_sessions.read_checked(good, _cap(), {PAT_HOME: "pat"}, now=NOW, home=DEFAULT_HOME, uid=UID)
    assert error == "" and [r.pid for r in rows] == [501]
    assert codex_sessions.read(_Broken({}), _cap(), {}, now=NOW, home=DEFAULT_HOME, uid=UID) == ()


def test_x19_the_default_home_is_named_only_when_its_login_predates_the_process() -> None:
    """X19: a Codex switch rewrites ~/.codex/auth.json, so the alias it names today may not be
    the login a CLI started under. A session on the default home is named only when the file's
    change is known and is not after the process's start; otherwise its account is '' and its
    tip says why. A home of its own (CODEX_HOME) keeps its alias: that login is the home's."""
    start = NOW - 7500.0
    table = _table(
        p501=_codex(501, home=PAT_HOME, opened=[_rollout(PAT_HOME)]),
        p511=_codex(511, home=None, opened=[_rollout(DEFAULT_HOME, THREAD2)], cwd="/work/vega"),
    )
    aliases = {PAT_HOME: "pat", DEFAULT_HOME: "sam"}

    def accounts(login_at: Any) -> list[tuple[int, str]]:
        rows = codex_sessions.read(table, _cap(), aliases, now=NOW, home=DEFAULT_HOME, uid=UID,
                                   default_login_at=login_at)
        return [(r.pid, r.account) for r in rows]

    assert accounts(start - 60.0) == [(501, "pat"), (511, "sam")], "a login older than the process"
    assert accounts(start) == [(501, "pat"), (511, "sam")], "at its start is not after it"
    assert accounts(start + 1.0) == [(501, "pat"), (511, "")], "changed after it started"
    assert accounts(None) == [(501, "pat"), (511, "")], "not dated"
    rows = codex_sessions.read(table, _cap(), aliases, now=NOW, home=DEFAULT_HOME, uid=UID,
                               default_login_at=start + 1.0)
    assert rows[1].names == "vega · — · thread 019aec4f-1111", rows[1].names
    assert "default Codex login changed after it started" in rows[1].tip, rows[1].tip
    rows = codex_sessions.read(table, _cap(), aliases, now=NOW, home=DEFAULT_HOME, uid=UID)
    assert "default Codex login could not be dated" in rows[1].tip, rows[1].tip
    assert "signed in as sam" not in rows[1].tip


def test_x19_default_login_changed_at_is_the_auth_files_change_or_none() -> None:
    """The time is the default home's auth.json modification time; a missing file is None,
    never 0 (which would date every login before every process). Temporary folders only."""
    from cc_usage_widget import codex_accounts

    with tempfile.TemporaryDirectory(prefix="codex-login-") as root:
        auth = Path(root) / "auth.json"
        store = codex_accounts.CredentialStore(Path(root) / "accounts", auth_path=auth)
        assert codex_accounts.default_login_changed_at(store) is None, "no file"
        auth.write_text("{}", encoding="utf-8")
        os.utime(auth, (1_790_000_000, 1_790_000_123))
        assert codex_accounts.default_login_changed_at(store) == 1_790_000_123.0


# --- runner -------------------------------------------------------------------------------


def _tests() -> list[tuple[str, Any]]:
    return [(name, func) for name, func in globals().items() if name.startswith("test_") and callable(func)]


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
