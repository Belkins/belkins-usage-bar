"""The facts of a session row (SPEC-CAPACITY 18.1): the model, the join, the words, the JSON.

What each test holds, and why it matters:

* the spend index already built from the attribution store names the model that took most of
  a session's tokens and prices its workflow runs, with no new reader: a run with no price is
  not ``$0``, and a session with no run has no workflow figure;
* a row's seven new fields come from what the worker already holds (the Capacity session
  matched to the row, the fleet row, the spend index), and its ``facts`` are the whole list a
  surface prints, in the order of 18.1, written with the row cells' own formatters;
* a fact that was not read is left out: never a zero (which reads as "nothing") and never a
  dash pair (which a surface would print as a fact);
* no path, argv or branch can reach a fact, the tooltip or the JSON, whatever the row carries;
* the parent of a copied session is named only from the rows of the same room: a name kept
  from an earlier room could be a session that has since ended;
* the heading's average and largest are drawn only when every row's memory was read, since an
  average of the rows that were read would be drawn as the whole room's;
* ``bswap.control/1`` gains six keys per session, from its allow-list;
* a row stopped at a limit says in its tooltip that typing ``continue`` resumes it;
* the fleet reads the fork field Claude Code really writes (``forkedFrom.sessionId``, counted
  on this Mac on 5 December 2026) from the transcript's bounded head, and nothing else.

Every figure here is a literal; no real transcript, registry or process is read.

Run standalone:
    CC_USAGE_WIDGET_NO_REVEAL=1 ~/.local/share/uv/tools/claude-swap/bin/python tests/test_session_facts.py
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import traceback
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cc_usage_widget import control, fleet  # noqa: E402
from cc_usage_widget.attribution import Attribution, AttributionStore  # noqa: E402
from cc_usage_widget.capacity import ProcLine, SessionLoad, label_for  # noqa: E402
from cc_usage_widget.contracts import VENDOR_CLAUDE, DayRollup, ModelUsage, local_day_key  # noqa: E402
from cc_usage_widget.pricing import DEFAULT_PRICING  # noqa: E402

MIB = 1024**2
GIB = 1024**3
NOW = 1_795_000_000.0
PID, PARENT_PID = 4242, 4300
PROC_START = NOW - 3 * 3600 - 100
START_US = int(PROC_START * 1_000_000) + 250_000
SID = "0f0e0d0c-1111-4000-8000-000000004242"
PARENT_SID = "0f0e0d0c-1111-4000-8000-000000004300"
FABLE = "claude-fable-5-20260514"
OPUS = "claude-opus-5-5"
CANARY_PATH = "FACTS_PATH_CANARY_7q"
CANARY_ARGV = "FACTS_ARGV_CANARY_3x"
CANARY_BRANCH = "FACTS_BRANCH_CANARY_9k"


def _row(**over: Any) -> fleet.SessionRow:
    base: dict[str, Any] = dict(
        pid=PID, cwd="/work/orbit", name="orbit-7c", status="idle", status_since=NOW - 1200,
        entrypoint="cli", proc_start=PROC_START, session_id=SID, context_tokens=184_000,
        parent_session_id=PARENT_SID,
    )
    base.update(over)
    return fleet.SessionRow(**base)


def _parent_row() -> fleet.SessionRow:
    return fleet.SessionRow(pid=PARENT_PID, cwd="/work/atlas", name="atlas-2b", status="busy",
                            status_since=NOW - 30, entrypoint="cli", session_id=PARENT_SID)


def _load(**over: Any) -> SessionLoad:
    base: dict[str, Any] = dict(
        pid=PID, start_us=START_US, name="orbit-7c", footprint=600 * MIB, growth_mb_min=8.0,
        children=(
            ProcLine(pid=5001, start_us=1, label="node vitest", footprint=412 * MIB),
            ProcLine(pid=5002, start_us=1, label="python3", footprint=120 * MIB),
            ProcLine(pid=5003, start_us=1, label="?", footprint=900 * MIB),  # not read: left out
            ProcLine(pid=5004, start_us=1, label="uv", footprint=30 * MIB),
            ProcLine(pid=5005, start_us=1, label="rg", footprint=50 * MIB),
        ),
    )
    base.update(over)
    return SessionLoad(**base)


def _spend(**over: Any) -> control.SpendToday:
    entry = dict(usd=12.4, tokens=3_200_000, unpriced_tokens=0, workflow_runs=2, top_model="Opus 5.5",
                 workflow_usd=3.75)
    entry.update(over)
    return control.SpendToday(day=local_day_key(NOW), by_session={SID: control.SessionSpend(**entry)})


def _join(rows: Any, loads: Any = None, spend: Any = None, previous: Any = None) -> tuple[control.SessionLine, ...]:
    reading = SimpleNamespace(ok=True, sessions=tuple(loads or ()))
    return control.join_sessions(tuple(rows), reading, spend, account_of=lambda _s: "", now=NOW, previous=previous)


def _line(lines: Any, pid: int = PID) -> control.SessionLine:
    return next(line for line in lines if line.pid == pid)


# ---------------------------------------------------------------------------
# the spend index
# ---------------------------------------------------------------------------


_DAY = "2026-12-04"


def _store() -> AttributionStore:
    store = AttributionStore(path=None)
    a, b = SID, PARENT_SID
    store.merge([
        (Attribution(vendor=VENDOR_CLAUDE, project="alpha", session=a),
         DayRollup(day=_DAY, models={FABLE: ModelUsage(input=1_000_000)})),
        (Attribution(vendor=VENDOR_CLAUDE, project="beta", session=a),
         DayRollup(day=_DAY, models={OPUS: ModelUsage(input=2_000_000)})),
        (Attribution(vendor=VENDOR_CLAUDE, project="alpha", session=a, workflow="wf_1", agent="a1"),
         DayRollup(day=_DAY, models={FABLE: ModelUsage(input=100_000)})),
        (Attribution(vendor=VENDOR_CLAUDE, project="gamma", session=b),
         DayRollup(day=_DAY, models={FABLE: ModelUsage(input=5_000)})),
    ])
    return store


def test_the_spend_index_names_the_top_model_and_prices_the_workflow_runs() -> None:
    """The model a row names is the one that took most of its tokens today, in the menu's own
    name for it; the workflow figure is the same dollars the Cost section gives its runs, from
    the same stored cells (no second reader); a session with no run has none, never ``$0``."""
    store = _store()
    index = store.session_index(_DAY, DEFAULT_PRICING)
    a, b = index.by_session[SID], index.by_session[PARENT_SID]
    assert a.top_model == "Opus 5.5", a  # 2,000,000 Opus against 1,100,000 Fable
    assert b.top_model == "Fable 5" and b.workflow_usd is None and b.workflow_runs == 0, b
    runs = [run for run in store.top_workflows(_DAY, DEFAULT_PRICING, limit=50) if run.session == SID]
    assert len(runs) == 1 and runs[0].usd > 0, runs
    assert a.workflow_runs == 1 and a.workflow_usd == runs[0].usd, (a, runs)
    # Without a price table no token has a price: the runs exist, their dollars are unknown.
    bare = store.session_index(_DAY, None).by_session[SID]
    assert bare.workflow_runs == 1 and bare.workflow_usd is None, bare
    assert bare.top_model == OPUS, "with no table the model's own key, never a guess at a name"


def test_a_workflow_figure_with_unpriced_tokens_is_marked_a_lower_bound() -> None:
    """``workflow_usd`` adds up only the priced part of the runs (review O6). With some run
    tokens on a model that has no price, the figure is a lower bound, and the fact marks it
    with a plus as the row's own spend does (``$X+``); the unpriced tokens are counted in
    ``workflow_unpriced``. All priced: no plus. No table: every run token unpriced, and no
    dollar figure at all."""
    store = _store()
    store.merge([(Attribution(vendor=VENDOR_CLAUDE, project="alpha", session=SID, workflow="wf_2", agent="a2"),
                  DayRollup(day=_DAY, models={"claude-nameless-0": ModelUsage(input=70_000)}))])
    entry = store.session_index(_DAY, DEFAULT_PRICING).by_session[SID]
    assert entry.workflow_runs == 2 and entry.workflow_usd is not None and entry.workflow_usd > 0, entry
    assert entry.workflow_unpriced == 70_000, entry
    line = _line(_join((_row(),), (_load(),), control.SpendToday(day=local_day_key(NOW), by_session={SID: entry})))
    assert line.workflow_unpriced == 70_000, line
    assert dict(line.facts)["Workflow runs"] == f"2 · ${float(entry.workflow_usd):.2f}+", line.facts
    marked = control.ControlRoom(built_at=NOW, sessions=(line,))
    unmarked = control.ControlRoom(built_at=NOW, sessions=(replace(line, workflow_unpriced=0),))
    assert control.display_key(marked) != control.display_key(unmarked), "the plus coming or going is a redraw"
    whole = _store().session_index(_DAY, DEFAULT_PRICING).by_session[SID]
    assert whole.workflow_unpriced == 0, whole
    priced = _line(_join((_row(),), (_load(),), control.SpendToday(day=local_day_key(NOW), by_session={SID: whole})))
    assert not dict(priced.facts)["Workflow runs"].endswith("+"), priced.facts
    bare = store.session_index(_DAY, None).by_session[SID]
    assert bare.workflow_usd is None and bare.workflow_unpriced == 170_000, bare


# ---------------------------------------------------------------------------
# the join and the facts
# ---------------------------------------------------------------------------


def test_the_join_fills_the_seven_new_fields_and_the_facts_in_order() -> None:
    lines = _join((_row(), _parent_row()), (_load(),), _spend())
    line = _line(lines)
    assert line.model == "Opus 5.5" and line.context_tokens == 184_000, line
    assert line.growth == 8_388_608, line.growth  # 8 MB a minute, the rate as measured
    assert line.children == (("node vitest", 412 * MIB), ("python3", 120 * MIB), ("rg", 50 * MIB)), line.children
    assert line.workflow_usd == 3.75 and line.parent == "atlas-2b", line
    assert line.facts == (
        ("Process ID", "4242"),
        ("Running for", "3h"),
        ("Model", "Opus 5.5"),
        ("Context", "184.0K tokens"),
        ("Memory", "600 MB, +8 MB a minute"),
        ("Largest children", "node vitest 412 MB · python3 120 MB · rg 50 MB"),
        ("Tokens today", "3.2M"),
        ("Spend today", "$12.40"),
        ("Workflow runs", "2 · $3.75"),
        ("Copied from", "atlas-2b"),
    ), line.facts
    shrinking = _line(_join((_row(),), (_load(growth_mb_min=-2.0),), _spend()))
    assert dict(shrinking.facts)["Memory"] == "600 MB, −2 MB a minute", shrinking.facts


def test_growth_is_told_as_the_measured_rate_never_a_projection() -> None:
    """Three samples rising from 256 to 266 MB over sixty seconds are 10 MB of growth that
    Capacity saw (review O3). Told as "+50 MB in 5 min" the fact would report bytes nobody
    measured; it is told as the engine's own rate, unprojected, in the fact and in the JSON
    (``growth_per_min``, bytes a minute). A rate not read is no growth text and a JSON null."""
    from collections import deque

    from cc_usage_widget.capacity import CapacityEngine

    ring = deque([(NOW - 60.0, 256 * MIB), (NOW - 30.0, 261 * MIB), (NOW, 266 * MIB)])
    rate = CapacityEngine._ring_rate(ring, NOW)
    assert rate == 10.0, rate
    line = _line(_join((_row(),), (_load(growth_mb_min=rate),), _spend()))
    assert line.growth == 10 * MIB, line.growth
    assert dict(line.facts)["Memory"] == "600 MB, +10 MB a minute", line.facts
    falling = _line(_join((_row(),), (_load(growth_mb_min=-2.0),), _spend()))
    assert falling.growth == -2 * MIB and dict(falling.facts)["Memory"] == "600 MB, −2 MB a minute", falling.facts
    unrated = _line(_join((_row(),), (_load(growth_mb_min=None),), _spend()))
    assert unrated.growth is None and dict(unrated.facts)["Memory"] == "600 MB", unrated.facts
    out = control.to_json(control.ControlRoom(built_at=NOW, sessions=(line, unrated)))["sessions"]
    assert [s.get("growth_per_min", "absent") for s in out] == [10 * MIB, None], out
    assert "growth" not in out[0], "the projected key is gone, so no reader takes the new figure for the old"
    # The row is drawn again when the printed rate moves by a whole MB a minute.
    room = control.ControlRoom(built_at=NOW, sessions=(line,))
    moved = control.ControlRoom(built_at=NOW, sessions=(replace(line, growth=11 * MIB),))
    assert control.display_key(room) != control.display_key(moved), "a new rate is a redraw"


def test_the_facts_print_the_memory_the_row_draws() -> None:
    """The row's memory is held (MEMORY_HOLD): its facts print that drawn figure, never a
    fresh one beside a column that says another."""
    first = _join((_row(),), (_load(),), _spend())
    second = _join((_row(),), (_load(footprint=620 * MIB),), _spend(), previous=first)
    line = _line(second)
    assert line.footprint == 600 * MIB, line.footprint
    assert dict(line.facts)["Memory"].startswith("600 MB"), line.facts


def test_an_unread_fact_is_left_out_never_drawn_as_zero_or_a_dash() -> None:
    """A row the panel could read nothing about lists only what it knows: its process id and
    how long it has run. No zero (memory 0 MB would read as "nothing in it"), no dash pair."""
    bare_row = _row(context_tokens=None, parent_session_id="")
    line = _line(_join((bare_row,), (), None))
    assert (line.model, line.context_tokens, line.growth, line.children, line.workflow_usd, line.parent) == (
        "", None, None, (), None, ""), line
    assert line.facts == (("Process ID", "4242"), ("Running for", "3h")), line.facts
    # Memory read, growth not rated yet: memory alone, no "+0 MB".
    young = _line(_join((bare_row,), (_load(growth_mb_min=None, children=()),), None))
    assert dict(young.facts)["Memory"] == "600 MB", young.facts
    assert "Largest children" not in dict(young.facts), young.facts
    # A spend row with no model, no run and no price: no Model, no Workflow runs, no Spend today.
    spend = _spend(usd=0.0, unpriced_tokens=3_200_000, workflow_runs=0, top_model="", workflow_usd=None)
    unpriced = _line(_join((bare_row,), (), spend))
    labels = [label for label, _value in unpriced.facts]
    assert labels == ["Process ID", "Running for", "Tokens today"], unpriced.facts
    # Runs whose dollars are unknown: the count alone.
    counted = _line(_join((bare_row,), (), _spend(workflow_usd=None)))
    assert dict(counted.facts)["Workflow runs"] == "2", counted.facts
    for line in (line, young, unpriced, counted):
        for _label, value in line.facts:
            assert value not in ("0", "0 MB", "$0.00", control.DASH, "") and control.DASH not in value, line.facts


def test_no_path_argv_or_branch_reaches_a_fact_the_tooltip_or_the_json() -> None:
    """A child's label is a program name; a folder is a short name. Whatever the row carries
    (a folder under a client's name, an argv with a token, a branch), none of it is printed."""
    child = ProcLine(pid=5001, start_us=1, footprint=300 * MIB, label=label_for(
        ["node", f"/work/{CANARY_PATH}/run.js", f"--token={CANARY_ARGV}"], "/usr/local/bin/node"))
    as_path = ProcLine(pid=5002, start_us=1, footprint=200 * MIB, label=f"/work/{CANARY_PATH}/bin/helper")
    row = SimpleNamespace(**{**_row(cwd=f"/work/{CANARY_PATH}/orbit", name="").__dict__,
                             "git_branch": CANARY_BRANCH, "argv": ["claude", f"--token={CANARY_ARGV}"]})
    line = _line(_join((row,), (_load(children=(child, as_path)),), _spend()))
    room = control.ControlRoom(built_at=NOW, sessions=(line,))
    text = "\n".join([repr(line.facts), control.row_tip(line, at=NOW), json.dumps(control.to_json(room))])
    for canary in (CANARY_PATH, CANARY_ARGV, CANARY_BRANCH, "/work/"):
        assert canary not in text, (canary, text)
    assert ("helper", 200 * MIB) in line.children, line.children


def test_the_parent_is_named_only_from_the_rows_of_the_same_room() -> None:
    """A parent that ended is in no row now: its name, even one kept from the room drawn
    before, is not shown, since nothing says that session is still the one it names."""
    before = _join((_row(), _parent_row()), (_load(),), _spend())
    assert _line(before).parent == "atlas-2b"
    after = _join((_row(),), (_load(),), _spend(), previous=before)
    assert _line(after).parent == "" and "Copied from" not in dict(_line(after).facts), _line(after)
    selfish = _line(_join((_row(parent_session_id=SID),), (_load(),), _spend()))
    assert selfish.parent == "", "a session is not its own parent"
    # The tooltip names the parent where one is known.
    assert "copied from atlas-2b" in control.row_tip(_line(before), at=NOW)


def test_the_heading_draws_the_average_and_largest_only_when_every_row_was_read() -> None:
    lines = tuple(control.SessionLine(pid=pid, footprint=size) for pid, size in (
        (1, 512 * MIB), (2, 640 * MIB), (3, GIB)))
    room = control.ControlRoom(built_at=NOW, sessions=lines)
    assert control.sessions_heading(room) == "Sessions · 3 · average 725 MB · largest 1.0 GB"
    unread = replace(room, sessions=lines[:2] + (replace(lines[2], footprint=None),))
    assert control.sessions_heading(unread) == "Sessions · 3", "an average of the rows read is not the room's"
    assert control.sessions_heading(control.ControlRoom(built_at=NOW)) == "Sessions · 0"
    assert control.sessions_heading(None) == "Sessions"


def test_the_json_gives_six_new_keys_per_session() -> None:
    line = _line(_join((_row(), _parent_row()), (_load(),), _spend()))
    out = control.to_json(control.ControlRoom(built_at=NOW, sessions=(line,)))["sessions"][0]
    assert {key: out[key] for key in ("pid", "model", "tokens", "context_tokens", "growth_per_min", "parent")} == {
        "pid": 4242, "model": "Opus 5.5", "tokens": 3_200_000, "context_tokens": 184_000,
        "growth_per_min": 8_388_608, "parent": "atlas-2b"}, out
    unread = control.to_json(control.ControlRoom(built_at=NOW, sessions=(control.SessionLine(pid=9),)))
    assert {key: unread["sessions"][0][key] for key in ("model", "tokens", "context_tokens", "growth_per_min",
                                                         "parent")} == {
        "model": "", "tokens": None, "context_tokens": None, "growth_per_min": None, "parent": ""}, unread


def test_a_row_stopped_at_a_limit_says_typing_continue_resumes_it() -> None:
    """A session stopped at a usage limit waits for its person; nothing in the panel says how
    to start it again unless the tooltip does."""
    stopped = _line(_join((_row(), _parent_row()), (_load(),), _spend()))
    stopped = replace(stopped, hit_rate_limit=True, state="limit")
    tip = control.row_tip(stopped, at=NOW)
    assert "type continue in it to resume it once its account has room" in tip, tip
    assert "continue" not in control.row_tip(replace(stopped, hit_rate_limit=False, state="idle"), at=NOW)


# ---------------------------------------------------------------------------
# the fleet: the fork field
# ---------------------------------------------------------------------------


def _write(path: Path, records: list[Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(record) + "\n" for record in records), encoding="utf-8")
    return path


def _forked(parent: str = PARENT_SID) -> list[Any]:
    """The head of a copied session as Claude Code writes it: its owner, a queued prompt, then
    the copied records, each with ``forkedFrom`` (counted on this Mac: from the third record)."""
    return [
        {"type": "session-owner", "sessionId": SID},
        {"type": "user", "sessionId": SID, "message": {"role": "user", "content": "what is forkedFrom for"}},
        {"type": "user", "sessionId": SID, "forkedFrom": {"sessionId": parent, "messageUuid": "m-1"},
         "message": {"role": "user", "content": "hello"}},
    ]


def test_the_fork_parent_is_read_from_the_transcript_head() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        assert fleet._head_parent_session(_write(root / "a.jsonl", _forked()), SID) == PARENT_SID
        # The word in a prompt's text is not the field.
        quoted = _forked()[:2]
        assert fleet._head_parent_session(_write(root / "b.jsonl", quoted), SID) == ""
        # A record that names the session itself, or a value that is not a session id, is no parent.
        assert fleet._head_parent_session(_write(root / "c.jsonl", _forked(SID)), SID) == ""
        assert fleet._head_parent_session(_write(root / "d.jsonl", _forked("../../work/x")), SID) == ""
        # Past the 32 KiB head the field is not read: "" rather than a read of the whole file.
        padded = [{"type": "attachment", "pad": "x" * (40 * 1024)}] + _forked()
        assert fleet._head_parent_session(_write(root / "e.jsonl", padded), SID) == ""


def test_a_young_transcript_is_read_again_until_its_head_is_whole() -> None:
    """A copied session's ``forkedFrom`` records can be written after the first fleet pass
    reads its transcript (review O5). An empty answer from a file shorter than the 32 KiB head
    bound is not kept, so the next pass reads it again and finds the parent; an empty answer
    from a whole head (32 KiB read) and a found parent are kept, one read per file as before."""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "young.jsonl"
        _write(path, _forked()[:2])  # the owner and a prompt; the copied records not yet written
        assert fleet._head_parent_session(path, SID) == ""
        with path.open("a", encoding="utf-8") as fh:  # appended: the same file, the same inode
            fh.write(json.dumps(_forked()[2]) + "\n")
        assert fleet._head_parent_session(path, SID) == PARENT_SID, "the parent written later is found"
        # A head that is whole and holds no parent is the answer for good: no read per pass.
        whole = Path(tmp) / "whole.jsonl"
        _write(whole, _forked()[:2] + [{"type": "attachment", "pad": "x" * (33 * 1024)}])
        assert fleet._head_parent_session(whole, SID) == ""
        with whole.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(_forked()[2]) + "\n")
        assert (str(whole), whole.stat().st_ino) in fleet._HEAD_PARENT_CACHE
        assert fleet._head_parent_session(whole, SID) == "", "past the head nothing is read again"


def test_the_fleet_row_carries_the_parent_from_the_interruption_pass() -> None:
    """The parent rides the transcript pass the fleet already makes for each live session, and
    a session copied from nothing carries ``""``."""
    cwd = "/work/orbit"
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "projects"
        _write(root / re.sub(r"[^a-zA-Z0-9-]", "-", cwd) / f"{SID}.jsonl", _forked())
        parents: dict[int, str] = {}
        record = {"pid": PID, "sessionId": SID, "cwd": cwd, "kind": "interactive"}
        fleet.detect_session_interruptions(Path(tmp) / "sessions", [root], records=[record], parents=parents,
                                           max_age_s=-1.0, now=NOW)
        assert parents == {PID: PARENT_SID}, parents
    # End to end through fleet.collect: the registry record, its transcript, the row. No real
    # pid is probed (liveness is answered here) and nothing under the real home is read.
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        sess = root / "sessions"
        sess.mkdir()
        _write(root / "projects" / re.sub(r"[^a-zA-Z0-9-]", "-", cwd) / f"{SID}.jsonl", _forked())
        (sess / f"{PID}.json").write_text(json.dumps(record), encoding="utf-8")
        plain = {"pid": PARENT_PID, "sessionId": PARENT_SID, "cwd": cwd, "kind": "interactive"}
        (sess / f"{PARENT_PID}.json").write_text(json.dumps(plain), encoding="utf-8")
        _write(root / "projects" / re.sub(r"[^a-zA-Z0-9-]", "-", cwd) / f"{PARENT_SID}.jsonl", _forked()[:2])
        prev_env = os.environ.get(fleet.SESSIONS_DIR_ENV)
        prev_alive, prev_match = fleet._pid_alive, fleet._pid_matches_proc_start
        os.environ[fleet.SESSIONS_DIR_ENV] = str(sess)
        fleet._pid_alive = lambda pid: int(pid) in (PID, PARENT_PID)  # type: ignore[assignment]
        fleet._pid_matches_proc_start = lambda pid, start: True  # type: ignore[assignment]
        try:
            snap = fleet.collect(backup_dir=None, active_slot=1, latch=fleet.LimitLatch())
        finally:
            fleet._pid_alive, fleet._pid_matches_proc_start = prev_alive, prev_match  # type: ignore[assignment]
            if prev_env is None:
                os.environ.pop(fleet.SESSIONS_DIR_ENV, None)
            else:
                os.environ[fleet.SESSIONS_DIR_ENV] = prev_env
    by_pid = {row.pid: row for row in snap.sessions}
    assert by_pid[PID].parent_session_id == PARENT_SID and by_pid[PARENT_PID].parent_session_id == "", by_pid
    row = fleet._row_from_record(record, slot=None, pinned=False, parent_session_id=parents.get(PID))
    assert row.parent_session_id == PARENT_SID, row
    assert fleet._row_from_record(record, slot=None, pinned=False).parent_session_id == ""
    assert fleet._row_from_record(record, slot=None, pinned=False, parent_session_id=SID).parent_session_id == ""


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
