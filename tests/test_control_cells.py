"""The words of a session row (SPEC-CAPACITY 13.2: no surface computes its own).

The tab, the native menus, the CLI and the TUI all draw a session from
``control.py``'s cell functions. These tests pin the words as literals, so a
surface that words a session differently has to change this file to do it.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from typing import Any

os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cc_usage_widget import control  # noqa: E402

AT = 1_796_400_000.0
MIB = 1024 * 1024


def line(**fields: Any) -> control.SessionLine:
    base: dict[str, Any] = {"pid": 4242, "name": "orbit-7c", "place": "orbit", "slot": 2, "account": "main"}
    base.update(fields)
    return control.SessionLine(**base)


def test_the_account_cell_is_the_slot_or_a_dash() -> None:
    assert control.account_cell(line(slot=2)) == "#2"
    assert control.account_cell(line(slot=11)) == "#11"
    assert control.account_cell(line(slot=None)) == "—"
    assert control.account_cell(line(slot=True)) == "—", "a bool is not a slot number"


def test_the_spend_cell_never_draws_a_missing_row_as_zero() -> None:
    """A dash is the only honest cell for "no row": ``$0.00`` would say the session
    cost nothing, which nobody measured. Money is a float here, as ``contracts.Usd`` is."""
    assert control.spend_cell(line(usd=None)) == "—"
    assert control.spend_cell(line(usd=None, spend_note="none_yet")) == "—"
    assert control.spend_cell(line(usd=12.4)) == "$12.40"
    assert control.spend_cell(line(usd=0.07)) == "$0.07"
    assert control.spend_cell(line(usd=99.99)) == "$99.99"
    assert control.spend_cell(line(usd=100.0)) == "$100"
    assert control.spend_cell(line(usd=1234.56)) == "$1,235"
    assert control.spend_cell(line(usd=12.4, unpriced_tokens=900)) == "$12.40+"
    # Every token unpriced: the cost is not known, and "not known" is not "$0.00+".
    assert control.spend_cell(line(usd=0.0, unpriced_tokens=900)) == "—"
    assert control.spend_cell(line(usd=0.0)) == "$0.00", "a row that really cost nothing says so"
    assert control.spend_cell(line(usd=float("nan"))) == "—"
    assert control.spend_cell(line(usd=-1.0)) == "—"


def test_the_memory_cell_is_the_footprint_or_a_dash_never_zero() -> None:
    assert control.memory_cell(line(footprint=None)) == "—"
    assert control.memory_cell(line(footprint=477 * MIB)) == "477 MB"
    assert control.memory_cell(line(footprint=int(1.4 * 1024 * MIB))) == "1.4 GB"


def test_the_state_cell_says_the_state_and_its_step() -> None:
    def cell(state: str, age: float | None, status: str = "") -> str:
        since = None if age is None else AT - age
        return control.state_cell(line(state=state, status=status or state, state_since=since), at=AT)

    assert cell("waiting", 20 * 60) == "waiting 15m+"
    assert cell("waiting", 2 * 60) == "waiting <5m"
    assert cell("waiting", None) == "waiting", "no stamp, no duration: never 0 min"
    assert cell("idle", 3 * 3600 + 60) == "idle 3h"
    assert cell("idle", 5 * 86400) == "idle 5d"
    assert cell("background", 40 * 60, "busy") == "background 30m+"
    assert cell("shell", 7 * 60) == "shell 5m+"
    # Working carries no duration: it is under five minutes by its definition.
    assert cell("working", 2 * 60, "busy") == "working"
    # A stop carries the step since the stop record's own time (SPEC-CAPACITY 13.10),
    # and the bare words when that record had no time.
    assert cell("limit", 40 * 60, "busy") == "at a limit 30m+"
    assert cell("credits", 61 * 60, "busy") == "out of credits 1h"
    assert cell("limit", 2 * 60, "idle") == "at a limit <5m"
    assert cell("limit", None, "busy") == "at a limit"
    assert cell("credits", None, "busy") == "out of credits"
    # A word that is none of ours is the registry's own, with its step; no word is a dash.
    assert cell("", 20 * 60, "compacting") == "compacting 15m+"
    assert control.state_cell(line(state="", status="", state_since=AT - 60), at=AT) == "—"


def test_the_cells_read_no_clock() -> None:
    """A surface is built on the UI thread, which reads no clock: the duration is
    taken at the room's own build time, so what is drawn is what was published."""
    real = time.time
    time.time = lambda: (_ for _ in ()).throw(AssertionError("a cell read the clock"))  # type: ignore[assignment]
    try:
        row = line(state="waiting", status="waiting", state_since=AT - 1200, footprint=477 * MIB, usd=3.0)
        assert control.row_cells(row, at=AT) == ("orbit-7c", "#2", "$3.00", "477 MB", "waiting 15m+")
        assert "waiting 15m+" in control.row_tip(row, at=AT)
    finally:
        time.time = real


def test_the_tip_says_what_the_row_leaves_out_and_what_is_unknown() -> None:
    full = line(pinned=False, next_account="pat", footprint=int(1.4 * 1024 * MIB), cpu_pct=12.4, procs=21,
                usd=12.4, unpriced_tokens=5, workflow_runs=7, state="idle", status="idle",
                state_since=AT - 3 * 3600)
    assert control.row_tip(full, at=AT).split("\n") == [
        "orbit-7c",
        "account: main, the default login (it follows every switch)",
        "next launch in this folder: pat",
        "folder: orbit",
        "memory 1.4 GB · CPU 12% · 21 processes",
        "today: $12.40+ (some tokens have no price yet) · 7 workflow runs, with its agents",
        "state: idle 3h",
    ]
    bare = line(slot=None, account="", pinned=False, place="orbit-7c", footprint=None, usd=None, spend_note="helper",
                state="", status="", hit_rate_limit=True, latched_credits=True, org_shifted=True)
    assert control.row_tip(bare, at=AT).split("\n") == [
        "orbit-7c",
        "account: not known",
        "memory not read",
        "spend: a helper session: its spend is not recorded",
        "state: —",
        "it stopped at a usage limit",
        # SPEC-CAPACITY 18.1: a row stopped at a limit says how it goes on, where it is read.
        "type continue in it to resume it once its account has room",
        "it ran out of usage credits",
        "its transcript belongs to another organisation than its login",
    ]
    pinned = line(pinned=True, footprint=200 * MIB, procs=1, usd=None, spend_note="none_yet", state="working", status="busy")
    tip = control.row_tip(pinned, at=AT).split("\n")
    assert tip[1] == "account: main (pinned)" and "memory 200 MB · 1 process" in tip, tip
    assert "spend: no spend recorded for it today yet" in tip, tip
    assert "spend: spend not counted" in control.row_tip(line(usd=None, spend_note="off"), at=AT)


def test_helpers_are_one_line_and_the_fold_says_what_it_hides() -> None:
    helpers = tuple(line(pid=9000 + i, helper=True, footprint=146 * MIB) for i in range(4))
    room = control.ControlRoom(built_at=AT, sessions=(line(),), helpers=helpers)
    assert control.sessions_heading(room) == "Sessions · 1", "helpers are not sessions"
    assert control.sessions_heading(None) == "Sessions"
    assert control.helpers_line(room) == "4 helper sessions · 584 MB · spend not recorded"
    one = control.ControlRoom(built_at=AT, helpers=(line(helper=True, footprint=None),))
    assert control.helpers_line(one) == "1 helper session · memory not read · spend not recorded"
    assert control.helpers_line(control.ControlRoom(built_at=AT)) == "" and control.helpers_line(None) == ""

    hidden = (line(footprint=1024 * MIB), line(footprint=512 * MIB))
    assert control.more_line(hidden) == "+2 more · 1.5 GB"
    assert control.more_line((*hidden, line(footprint=None))) == "+3 more · at least 1.5 GB"
    assert control.more_line((line(footprint=None),)) == "+1 more"
    assert control.more_line(()) == ""


def test_the_row_is_five_cells_in_one_order() -> None:
    row = line(name="", place="orbit", slot=5, usd=None, footprint=None, state="shell", status="shell", state_since=None)
    assert control.row_cells(row, at=AT) == ("orbit", "#5", "—", "—", "shell")
    assert control.row_cells(line(name="", place=""), at=AT)[0] == "—"


def test_one_tone_for_the_sentence_and_one_for_the_figure_on_every_surface() -> None:
    """The CLI, the native menu, the tab and the title each worked the tone out for
    themselves and disagreed ("by memory alone, tight" was gold in the terminal and
    plain in the menu). The tone is the model's, like the words."""
    def start(verdict: str, machine: str = "", quota: str = "") -> control.StartAnother:
        return control.StartAnother(verdict=verdict, machine=machine, quota=quota)

    # A yes is quiet: green in this menu is kept for a reset credit that can be used now.
    assert control.sentence_tone(start("yes", "yes", "yes")) == ""
    assert control.sentence_tone(start("tight", "tight", "yes")) == "warn"
    assert control.sentence_tone(start("tight", "yes", "tight")) == "warn"
    assert control.sentence_tone(start("no", "yes", "no")) == "crit"
    assert control.sentence_tone(start("no", "no", "unknown")) == "crit"
    # Only the accounts unread: tight by memory can at best be tight; yes by memory is not a yes.
    assert control.sentence_tone(start("unknown", "tight", "unknown")) == "warn"
    assert control.sentence_tone(start("unknown", "yes", "unknown")) == ""
    assert control.sentence_tone(start("unknown", "unknown", "yes")) == ""
    assert control.sentence_tone(None) == ""
    # The figure is the machine's: every account full does not paint "+4".
    assert control.figure_tone(start("no", "yes", "no")) == ""
    assert control.figure_tone(start("no", "tight", "no")) == "warn"
    assert control.figure_tone(start("no", "no", "yes")) == "crit"
    assert control.figure_tone(start("unknown", "yes", "unknown")) == ""
    # A start built without its halves (older fixtures) falls back to the verdict.
    assert control.figure_tone(start("tight")) == "warn" and control.figure_tone(start("no")) == "crit"
    assert control.figure_tone(None) == ""


def test_the_log_line_says_the_answer_and_names_nobody() -> None:
    """When the answer changes the panel writes one line, so "why did it say no at six"
    can be read back. It holds the module's own words and two counts, nothing of a session."""
    helpers = (line(pid=9001, helper=True), line(pid=9002, helper=True))
    start = control.StartAnother("no", 0, ("swapping", "quota_switch"), "Start another: no, the Mac is swapping",
                                 machine="no", quota="yes")
    room = control.ControlRoom(built_at=AT, start=start, helpers=helpers,
                               sessions=(line(name="CANARY-name", place="CANARY-place", session_id="CANARY-id"),))
    assert control.log_line(room) == (
        "control: start another no (swapping, quota_switch) · machine no · quota yes · 1 session, 2 helpers")
    assert control.log_line(control.ControlRoom(built_at=AT)) == (
        "control: start another unknown · machine ? · quota ? · 0 sessions, 0 helpers")
    # A word that is not one of the module's own never reaches the log.
    odd = control.StartAnother("CANARY", None, ("CANARY", "few_left"), "x", machine="CANARY", quota="CANARY")
    assert control.log_line(control.ControlRoom(built_at=AT, start=odd)) == (
        "control: start another ? (few_left) · machine ? · quota ? · 0 sessions, 0 helpers")
    assert control.log_line(None) == "control: no room"


def test_one_session_id_on_two_rows_counts_its_spend_once_on_the_row_started_last() -> None:
    """A session resumed in a second terminal while the first is still open is two live
    processes with one session id: on this Mac's live room both rows read the session's 102.81,
    and anyone adding the rows counted it twice (Y17 of the wave 7 fix round). The session's
    spend, tokens, model and workflow figures stand on the row whose process started last;
    the other row carries none of them and says where they are, by that row's safe name, in its
    tooltip, its facts and its JSON. Memory stays each process's own."""
    from types import SimpleNamespace

    from cc_usage_widget.capacity import CapacitySnapshot, Machine, SessionLoad
    from cc_usage_widget.contracts import local_day_key

    sid = "5909f788-aaaa-4000-8000-000000000001"
    gib = 1024**3

    def row(pid: int, name: str, start: float, **over: Any) -> SimpleNamespace:
        base = dict(pid=pid, cwd="/work/orbit", name=name, status="busy", started_at=start, slot=1, pinned=False,
                    mapped_slot=None, org_shifted=False, session_id=sid, latched_credits=False,
                    hit_rate_limit=False, status_since=AT - 60, entrypoint="cli", proc_start=start)
        base.update(over)
        return SimpleNamespace(**base)

    first, second = row(100, "orbit-7c", AT - 7200), row(200, "orbit-7c-resumed", AT - 600)
    loads = tuple(SessionLoad(pid=r.pid, start_us=int(r.proc_start * 1_000_000), name=r.name,
                              footprint=mb * MIB, cpu_pct=1.0, procs=2)
                  for r, mb in ((first, 700), (second, 300)))
    cap = CapacitySnapshot(sampled_at=AT - 2, machine=Machine(ram_total=48 * gib, wanted=40 * gib,
                                                               available=7 * gib), headroom=4, sessions=loads)
    entry = control.SessionSpend(usd=102.81, tokens=5_000_000, unpriced_tokens=0, workflow_runs=2,
                                 top_model="Opus 5.5", workflow_usd=4.5)
    spend = control.SpendToday(day=local_day_key(AT), by_session={sid: entry})
    for order in ((first, second), (second, first)):
        room = control.build(list(order), cap, spend, None, account_of=lambda _s: "main", now=AT, settings={})
        by_pid = {line.pid: line for line in room.sessions}
        holder, other = by_pid[200], by_pid[100]
        assert (holder.usd, holder.tokens, holder.model, holder.workflow_runs, holder.spend_note) == (
            102.81, 5_000_000, "Opus 5.5", 2, ""), holder
        assert (other.usd, other.tokens, other.model, other.workflow_runs, other.workflow_usd) == (
            None, None, "", 0, None), other
        assert other.spend_note == "shared", other.spend_note
        # Memory is each process's own.
        assert (holder.footprint, other.footprint) == (300 * MIB, 700 * MIB), (holder, other)
        tip = control.row_tip(other, at=AT)
        assert "its spend is counted with orbit-7c-resumed" in tip, tip
        assert "102.81" not in tip and "$102" not in tip, tip
        assert ("Spend", "its spend is counted with orbit-7c-resumed") in other.facts, other.facts
        assert not [f for f in other.facts if f[0] in ("Spend today", "Tokens today", "Model", "Workflow runs")]
        doc = {s["pid"]: s for s in control.to_json(room)["sessions"]}
        assert doc[100]["spend"] is None and doc[100]["spend_note"] == "shared", doc[100]
        assert doc[100]["spend_with"] == "orbit-7c-resumed", doc[100]
        assert doc[200]["spend"] == 102.81 and doc[200]["spend_with"] == "", doc[200]
        spent = sum(s["spend"] or 0 for s in control.to_json(room)["sessions"])
        assert spent == 102.81, f"the session's spend was counted {spent / 102.81:.0f} times"
    # The holder's name is a path: the other row names its place instead, never the path.
    pathy = row(200, "/work/orbit/secret-plan", AT - 600, cwd="/work/orbit-9z")
    room = control.build([first, pathy], cap, spend, None, account_of=lambda _s: "main", now=AT, settings={})
    other = next(line for line in room.sessions if line.pid == 100)
    assert "its spend is counted with orbit-9z" in control.row_tip(other, at=AT), control.row_tip(other, at=AT)
    assert "secret-plan" not in repr(control.to_json(room)), control.to_json(room)
    # Spend not counted at all: "counted with" would claim a count nobody made.
    room = control.build([first, second], cap, None, None, account_of=lambda _s: "main", now=AT, settings={})
    assert [line.spend_note for line in room.sessions] == ["off", "off"], room.sessions
    # A session id on one row only is untouched.
    room = control.build([first], cap, spend, None, account_of=lambda _s: "main", now=AT, settings={})
    assert (room.sessions[0].usd, room.sessions[0].spend_note) == (102.81, ""), room.sessions[0]


def _tests() -> list[tuple[str, Any]]:
    items = [
        (name, obj)
        for name, obj in globals().items()
        if name.startswith("test_") and callable(obj)
    ]
    return sorted(items, key=lambda pair: pair[1].__code__.co_firstlineno)


if __name__ == "__main__":
    failed: list[str] = []
    for name, fn in _tests():
        try:
            fn()
            print(f"ok    {name}")
        except Exception as exc:  # noqa: BLE001 - the runner reports every failure
            failed.append(name)
            print(f"FAIL  {name}: {type(exc).__name__}: {exc}")
    total = len(_tests())
    print(f"{total - len(failed)} passed, {len(failed)} failed, out of {total}")
    sys.exit(1 if failed else 0)
