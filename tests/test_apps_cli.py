"""``bswap apps`` and ``bswap apps quit|restart <name>`` (SPEC-CAPACITY 16.3).

What each test holds, and why it matters:

* the list names each heavy app with its memory, its process count, and whether Quit and
  Restart are offered or why not, with no path, in text and in ``--json``;
* under the test switch with no seam the command reads nothing at all;
* quit and restart take an app's name as the list prints it (a name of two words too), refuse
  a name that is unknown, shared or not offered and say which apps can be;
* they print the sheet's words and ask ``[y/N]`` on a terminal; with no terminal, or on any
  answer but yes, nothing is sent; there is no ``--yes``;
* the running apps are listed again at the moment of acting: an app that restarted since the
  list is refused;
* a restart waits for the exit before it opens anything;
* the command is wired into the dispatcher, the help and the completions.

Nothing here touches a real app or reads this Mac: every read is a literal, the terminator,
the opener and the waiter are recorders.

Run standalone:
    CC_USAGE_WIDGET_NO_REVEAL=1 ~/.local/share/uv/tools/claude-swap/bin/python tests/test_apps_cli.py
"""

from __future__ import annotations

import io
import json
import os
import re
import sys
import traceback
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from typing import Any

os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cc_usage_widget import apps, bswap_cli  # noqa: E402
from cc_usage_widget.capacity import KIND_VM, CapacitySnapshot, ToolGroup  # noqa: E402
from cc_usage_widget.procs import StaticTable  # noqa: E402

GIB = 1024**3
CANARY = "APPS_CLI_CANARY_3T1_do_not_leak"
LAUNCHED = 1_764_900_000.75
ATLAS = apps.RunningApp("com.example.atlas", 700, LAUNCHED, "Atlas", f"/home/pat/{CANARY}/Atlas.app")
DOCKER = apps.RunningApp("com.example.dockerdesktop", 720, LAUNCHED, "Docker Desktop", f"/home/pat/{CANARY}/Docker Desktop.app")
QUILL = apps.RunningApp("com.example.quill", 730, LAUNCHED, "Quill", f"/home/pat/{CANARY}/Quill.app")
LISTED = (ATLAS, DOCKER, QUILL)


def _snap() -> CapacitySnapshot:
    return CapacitySnapshot(
        sampled_at=LAUNCHED,
        tools=(ToolGroup(key="container_vm", label="Container VM", kind=KIND_VM, procs=11, footprint=4_831_838_208),),
        other_apps=(ToolGroup(key="app:Atlas", label="Atlas", procs=82, footprint=38_010_380_288),
                    ToolGroup(key="app:Quill", label="Quill", procs=4, footprint=2 * GIB)),
    )


class _Recorder:
    def __init__(self, answer: Any = True) -> None:
        self.calls: list[Any] = []
        self.answer = answer

    def __call__(self, *args: Any) -> Any:
        self.calls.append(args)
        return self.answer


def _run(args: list[str], *, listed: Any = LISTED, fresh: Any = None, terminal: bool = True, answer: str = "y",
         **seams: Any) -> tuple[int, str, str, dict[str, Any]]:
    seen: dict[str, Any] = {"term": _Recorder(True), "opener": _Recorder(True), "waiter": _Recorder(True),
                            "asked": [], "woke": []}
    hosts = frozenset({730})  # Quill hosts a session

    def ask(prompt: str) -> str:
        seen["asked"].append(prompt)
        return answer

    kwargs: dict[str, Any] = dict(
        reads=lambda: (_snap(), listed, (hosts, None)),
        running=lambda: fresh if fresh is not None else listed,
        hosts=lambda: hosts,
        terminator=seen["term"], opener=seen["opener"], waiter=seen["waiter"],
        ask=ask, is_terminal=lambda: terminal, waker=lambda: seen["woke"].append(1),
    )
    kwargs.update(seams)
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = bswap_cli._cmd_apps(args, **kwargs)
    return code, out.getvalue(), err.getvalue(), seen


def _plain(text: str) -> str:
    return re.sub(r"\x1b\[[0-9;]*m", "", text)


def test_the_list_names_memory_processes_and_why_not_with_no_path() -> None:
    code, out, err, seen = _run([])
    text = _plain(out)
    assert code == 0 and not err, (code, err)
    lines = [line for line in text.splitlines() if line.startswith("  ")]
    assert lines[0].split()[:4] == ["Atlas", "35.4", "GB", "82"] and lines[0].endswith("Quit, Restart"), lines
    assert "Docker Desktop" in lines[1] and "4.5 GB" in lines[1] and "11 processes" in lines[1], lines
    assert "Quill" in lines[2] and "not offered: A Claude Code or Codex session runs inside it." in lines[2], lines
    assert CANARY not in out and seen["term"].calls == [], out
    code, out, _err, _seen = _run(["--json"])
    data = json.loads(out)
    assert data["schema"] == "bswap.apps/1" and [row["name"] for row in data["apps"]] == ["Atlas", "Docker Desktop", "Quill"]
    assert data["apps"][2] == {"key": "app:Quill", "name": "Quill", "footprint": 2 * GIB, "procs": 4, "can_quit": False,
                               "can_restart": False, "note": "A Claude Code or Codex session runs inside it.",
                               "figure_note": ""}, data
    assert CANARY not in out and "/" not in json.dumps([row["name"] for row in data["apps"]])


def test_under_the_test_switch_with_no_seam_nothing_is_read() -> None:
    called: list[int] = []
    saved = bswap_cli._apps_live_reads
    bswap_cli._apps_live_reads = lambda: called.append(1) or (_ for _ in ()).throw(AssertionError("read"))  # type: ignore[assignment]
    try:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = bswap_cli._cmd_apps(["quit", "Atlas"], ask=lambda _p: "y", is_terminal=lambda: True)
    finally:
        bswap_cli._apps_live_reads = saved  # type: ignore[assignment]
    assert code == 1 and called == [] and "CC_USAGE_WIDGET_NO_REVEAL" in err.getvalue(), (code, err.getvalue())


def test_quit_asks_on_a_terminal_and_sends_only_on_yes() -> None:
    code, out, err, seen = _run(["quit", "Atlas"], terminal=False)
    assert code == 1 and seen["term"].calls == [] and seen["asked"] == [] and "no terminal" in err, (code, err)
    assert "Quit Atlas?" in _plain(out) and "may ask to save" in out, out
    for no in ("", "n", "no", "N", "yes please"):
        code, _out, _err, seen = _run(["quit", "Atlas"], answer=no)
        assert code == 1 and seen["term"].calls == [] and seen["asked"] == ["Quit it? [y/N] "], (no, seen)
    code, out, err, seen = _run(["quit", "Atlas"], answer="y")
    assert code == 0 and seen["term"].calls == [(ATLAS,)] and seen["woke"] == [1], (code, err, seen)
    assert "✓ Atlas: Asked to quit." in _plain(out), out
    code, _out, err, seen = _run(["quit", "Atlas", "--yes"])
    assert code == 2 and "no --yes" in err and seen["term"].calls == [] and seen["asked"] == [], err


def test_a_name_that_is_unknown_shared_or_not_offered_is_refused() -> None:
    code, _out, err, seen = _run(["quit", "Nimbus"])
    assert code == 1 and "No listed app is named 'Nimbus'" in err and "Atlas, Docker Desktop" in err, err
    code, _out, err, seen = _run(["restart", "Quill"])
    assert code == 1 and "not offered: A Claude Code or Codex session runs inside it." in _plain(err), err
    assert seen["asked"] == [] and seen["term"].calls == []
    # Two apps both offered under one name: which one the person meant cannot be told.
    snap = CapacitySnapshot(sampled_at=LAUNCHED, other_apps=(
        ToolGroup(key="app:Atlas", label="Atlas", footprint=3 * GIB), ToolGroup(key="app:atlas", label="atlas", footprint=2 * GIB)))
    lower = apps.RunningApp("com.example.atlas2", 702, LAUNCHED, "Atlas", "/x/atlas.app")
    code, _out, err, seen = _run(["quit", "Atlas"], reads=lambda: (snap, (ATLAS, lower), (frozenset(), None)))
    assert code == 1 and "2 apps are named 'Atlas'" in err and seen["term"].calls == [], err


def test_a_shared_title_acts_on_the_one_row_that_allows_the_verb() -> None:
    """The container VM's row and Docker Desktop's own row are both titled "Docker Desktop"
    (SPEC 16.5): the first carries the buttons, the second says "on another row". Refusing the
    name as shared would leave Docker Desktop listed as quittable yet never quittable from the
    command line, so the one row that allows the verb is acted on."""
    snap = CapacitySnapshot(sampled_at=LAUNCHED,
                            tools=(ToolGroup(key="container_vm", label="Container VM", kind=KIND_VM, procs=11,
                                             footprint=5 * GIB),),
                            other_apps=(ToolGroup(key="app:Docker Desktop", label="Docker Desktop", procs=6,
                                                  footprint=2 * GIB),))
    reads = lambda: (snap, LISTED, (frozenset(), None))  # noqa: E731
    for verb in ("quit", "restart"):
        code, _out, err, seen = _run([verb, "Docker Desktop"], reads=reads)
        assert code == 0 and seen["term"].calls == [(DOCKER,)], (verb, code, err)
    # One row, not offered at all: still refused with its reason, nothing sent.
    lone = CapacitySnapshot(sampled_at=LAUNCHED, other_apps=(ToolGroup(key="app:Quill", label="Quill", footprint=2 * GIB),))
    code, _out, err, seen = _run(["quit", "Quill"], reads=lambda: (lone, LISTED, (frozenset({730}), None)))
    assert code == 1 and seen["term"].calls == [] and "not offered" in _plain(err), err


def test_a_name_of_two_words_is_taken_whole() -> None:
    code, out, _err, seen = _run(["restart", "Docker", "Desktop"])
    assert code == 0 and seen["term"].calls == [(DOCKER,)] and seen["opener"].calls == [("com.example.dockerdesktop",)]
    text = _plain(out)
    assert "Restart Docker Desktop?" in text and "containers stop" in text and "restart policy" in text, text
    assert "Waiting up to a minute for Docker Desktop to quit" in text and seen["waiter"].calls[0][1] == 60.0, text


def test_the_apps_are_listed_again_before_anything_is_sent() -> None:
    """The list was read before the question; the person may take a minute to answer. An app
    that restarted meanwhile (same name, new process) must not be sent anything."""
    moved = replace(ATLAS, pid=777)
    code, _out, err, seen = _run(["quit", "Atlas"], fresh=(moved, DOCKER, QUILL))
    assert code == 1 and seen["term"].calls == [] and "restarted since the row was drawn" in err, err


def test_a_restart_opens_nothing_while_the_app_is_still_open() -> None:
    code, _out, err, seen = _run(["restart", "Atlas"], waiter=_Recorder(False))
    assert code == 1 and seen["opener"].calls == [] and "may be asking to save" in err, err


def test_the_command_is_wired_into_the_dispatcher_help_and_completions() -> None:
    assert "apps" in bswap_cli._ALL_KNOWN_COMMANDS
    err = io.StringIO()
    with redirect_stdout(io.StringIO()), redirect_stderr(err):
        assert bswap_cli._dispatch_command(["apps", "--yes"]) == (2, True)
    assert "no --yes" in err.getvalue()
    out = io.StringIO()
    with redirect_stdout(out):
        bswap_cli._cmd_apps(["--help"])
    assert "bswap apps quit <name>" in _plain(out.getvalue()) and "no --yes" in out.getvalue()
    completions = bswap_cli._render_completions("zsh")
    assert "apps" in completions and "restart" in completions


def _atlas_table(*extra: tuple[int, dict[str, Any]]) -> StaticTable:
    rows: dict[int, dict[str, Any]] = {
        700: dict(ppid=1, footprint=2 * GIB, path="/work/orbit/Atlas.app/Contents/MacOS/Atlas"),
        701: dict(ppid=700, footprint=GIB, path="/bin/zsh"),
        790: dict(ppid=1, footprint=30 * GIB, path="/opt/tools/bin/codex"),
    }
    rows.update(dict(extra))
    return StaticTable(rows)


def test_the_list_shows_what_each_quit_reaches() -> None:
    """The command line reads with one process table and hands it to the offers, so the
    figure it prints beside Quit is the app's own tree, as the panel's is."""
    reads = lambda: (_snap(), LISTED, (frozenset({730}), None), _atlas_table())  # noqa: E731
    code, out, _err, _seen = _run(["--json"], reads=reads)
    rows = {row["name"]: row for row in json.loads(out)["apps"]}
    assert code == 0 and (rows["Atlas"]["footprint"], rows["Atlas"]["procs"]) == (3 * GIB, 2), rows["Atlas"]
    # SPEC-CAPACITY 17.7: the container VM's figure is what Docker owns, never the group's 4.5 GB;
    # this table holds no Docker process, so Docker has no figure and is no big app to list.
    assert "Docker Desktop" not in rows, rows.get("Docker Desktop")


def test_the_fresh_hosts_are_read_from_the_table_and_the_rows_alone() -> None:
    """Between the person's yes and the send only the session hosts are read again: the fleet
    rows and the process table, no Capacity sample and no second app listing (each would widen
    the gap the identity check guards). A session that started inside Atlas while the question
    was open is seen, by its process or by the registry's row alone, and nothing is sent."""
    saved = (bswap_cli._apps_live_reads, bswap_cli._capacity_sample, bswap_cli._capacity_live_fleet_rows)
    rows: list[Any] = []

    def no_sample(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("a Capacity sample ran between yes and the send")

    bswap_cli._apps_live_reads = no_sample  # type: ignore[assignment]
    bswap_cli._capacity_sample = no_sample  # type: ignore[assignment]
    bswap_cli._capacity_live_fleet_rows = lambda: tuple(rows)  # type: ignore[assignment]
    try:
        cli = _atlas_table((702, dict(ppid=701, path="/home/pat/.local/share/claude/versions/2.1.300")))
        code, _out, err, seen = _run(["quit", "Atlas"], hosts=None,
                                     reads=lambda: (_snap(), LISTED, (frozenset(), None), cli))
        assert code == 1 and seen["term"].calls == [] and "session runs inside it now" in err, (code, err)
        rows.append(704)  # a session the registry knows; its process path is not readable
        quiet = _atlas_table((703, dict(ppid=701)), (704, dict(ppid=703)))
        code, _out, err, seen = _run(["restart", "Atlas"], hosts=None,
                                     reads=lambda: (_snap(), LISTED, (frozenset(), None), quiet))
        assert code == 1 and seen["term"].calls == [] and seen["opener"].calls == [], (code, err)
        assert "session runs inside it now" in err, err
    finally:
        bswap_cli._apps_live_reads, bswap_cli._capacity_sample, bswap_cli._capacity_live_fleet_rows = saved  # type: ignore[assignment]


def _tests() -> list[tuple[str, Any]]:
    items = [(name, obj) for name, obj in globals().items() if name.startswith("test_") and callable(obj)]
    return sorted(items, key=lambda pair: pair[1].__code__.co_firstlineno)


def test_the_list_says_when_a_figure_leaves_a_vm_out() -> None:
    """SPEC-CAPACITY 17.7: a figure that leaves out a VM the panel could not tie to the app says
    so in the list and in the JSON, so the number beside Quit is never read as the whole."""
    real = apps.offers
    seen: list[str] = []

    def with_note(*args: Any, **kw: Any) -> Any:
        got = tuple(real(*args, **kw))
        seen[:] = [got[0].title]
        return (replace(got[0], figure_note=apps.FIGURE_NOTE_VM_UNTOLD),) + got[1:]

    apps.offers = with_note  # type: ignore[assignment]
    try:
        code, out, _err, _seen = _run([])
        lines = _plain(out).splitlines()
        at = next(i for i, line in enumerate(lines) if line.strip().startswith(seen[0]))
        assert code == 0 and lines[at + 1].strip() == apps.FIGURE_NOTE_VM_UNTOLD, lines
        assert _plain(out).count(apps.FIGURE_NOTE_VM_UNTOLD) == 1, "only the row it belongs to says it"
        code, out, _err, _seen = _run(["--json"])
        rows = {row["name"]: row for row in json.loads(out)["apps"]}
        assert code == 0 and rows[seen[0]]["figure_note"] == apps.FIGURE_NOTE_VM_UNTOLD, rows[seen[0]]
        assert all(row["figure_note"] == "" for name, row in rows.items() if name != seen[0]), rows
    finally:
        apps.offers = real  # type: ignore[assignment]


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
