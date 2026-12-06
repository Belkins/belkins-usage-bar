"""Wave 7, lane "cli": the command line of SPEC-CAPACITY 19.7 and the doctor's two new lines.

What each test holds, and why it matters:

* ``bswap capacity mcp`` prints the model's sentence, one line per kind and the doctor's
  finding, built from one reading and the calls since yesterday; a pass that did not read, or a build that
  failed, says so and exits 1: an unread count drawn as "no MCP server" would be a reading
  nobody took.
* ``bswap capacity --json`` carries ``mcp`` right after ``vendors`` (the contract other readers
  code against), ``null`` when it was not built.
* The calls since yesterday come from the panel's own ``attribution.json`` through the store's
  own two-day reader (``mcp_calls_recent``), read and never written, and are unknown (``None``)
  whenever the store was not read or the two days were not both counted whole: a missing file
  is not a day of no calls (Z8 of the wave 7 fix round).
* The doctor prints the MCP finding as a line and counts it nowhere: the panel never edits
  Claude Code's configuration, so a finding offered as an issue would be one nobody can fix
  from here. The panel's footprint is compared with ``capacity_self_budget_mb`` (150 MB by
  default); over the budget is an issue, as over the cap is, and one footprint is one issue.
* ``bswap capacity`` and the doctor print the 15-minute load and the kinds of core, under the
  Mac's own names, only when they were read: an unread figure is left out, never printed as
  zero, and the command hands the engine the live table, the only one it asks for the kinds.
* ``bswap capacity mcp`` says how many of the sessions that run servers called none since
  yesterday, or that the calls are not counted over two whole days yet, and leaves that line
  out when the model's finding says the same figure; the doctor's sentence is
  ``mcp.doctor_finding``'s.
* ``capacity_self_budget_mb`` reads as the panel's normalizer reads it.
* ``bswap capacity tuning`` counts the days with a measured pass, as the module does, and says
  how many there are until three; ``--compare`` gives the module's own verdicts, judging the
  queue by the days it was on; nothing is observed or written, and no file is left behind.
  Counters that are there and could not be read exit 1, never zero days; ``--compare`` takes
  1 to 35 days, refused before any read; its spans are calendar days from each record's own
  day (Z13, Z14 of the wave 7 fix round).
* ``bswap capacity containers`` prints the rows, the total and the advice; a failed read says
  why in the read's own note and exits 1; a container's name reaches no log line. No container
  is read while memory is critical (Z1), and the VM figure is one container product's, from
  ``containers.vm_bytes_for`` alone (Z9).
* A session whose name is a path is shown under its place by every command that prints session
  names, and the busiest list cuts a name to the rows' width (Z6).
* The three commands are in the help, the grouped help, the completions and the did-you-mean.

Since the wave 7 join the other lanes' engines are the real modules wherever a test needs only
their types: ``mcp.build`` over the fixture's ``StaticTable`` pass, ``tuning.load``,
``tuning.report`` and ``tuning.compare`` over real ``TuningDay`` rows that ``tuning.save`` wrote
into the test's own data folder, and ``containers.read`` behind a runner stand-in (no container
tool is ever started). Stand-in modules remain only where a test needs a failure the real
module cannot be made to give (a build that raises, a module that is missing, a build that must
not happen). No live process is read and nothing is signalled: the process tables and
snapshots are the synthetic ones of ``test_capacity_cli``.

Run standalone:
    CC_USAGE_WIDGET_NO_REVEAL=1 ~/.local/share/uv/tools/claude-swap/bin/python tests/test_capacity_cli_wave7.py
"""

from __future__ import annotations

import contextlib
import dataclasses
import datetime as dt
import json
import logging
import os
import re
import sys
import traceback
import types
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")

import cc_usage_widget as pkg  # noqa: E402
import test_capacity_cli as base  # noqa: E402
from cc_usage_widget import attribution, bswap_cli, capacity, procs  # noqa: E402
from cc_usage_widget.contracts import local_day_key  # noqa: E402

GIB = base.GIB
MIB = base.MIB
CANARY = "w7-canary-q3z-box"
"""A container name short enough to print whole (the column is 32 wide)."""
_MISSING: Any = object()


class _Skip(Exception):
    """Raised by a test whose optional dependency is missing: counted as a skip, never a pass."""


@contextlib.contextmanager
def _module(name: str, module: Any) -> Iterator[Any]:
    """Install *module* as ``cc_usage_widget.<name>`` (``None`` makes the import fail)."""
    full = f"cc_usage_widget.{name}"
    saved_mod = sys.modules.get(full, _MISSING)
    saved_attr = getattr(pkg, name, _MISSING)
    sys.modules[full] = module
    if module is None:
        if saved_attr is not _MISSING:
            delattr(pkg, name)
    else:
        setattr(pkg, name, module)
    try:
        yield module
    finally:
        if saved_mod is _MISSING:
            sys.modules.pop(full, None)
        else:
            sys.modules[full] = saved_mod
        if saved_attr is _MISSING:
            if hasattr(pkg, name):
                delattr(pkg, name)
        else:
            setattr(pkg, name, saved_attr)


@contextlib.contextmanager
def _patched(obj: Any, name: str, value: Any) -> Iterator[None]:
    saved = getattr(obj, name)
    setattr(obj, name, value)
    try:
        yield
    finally:
        setattr(obj, name, saved)


def _lines(text: str) -> list[str]:
    return [line.strip() for line in base._plain(text).splitlines() if line.strip()]


# ---------------------------------------------------------------------------
# Stand-ins with exactly the contract's names
# ---------------------------------------------------------------------------


def _kind(label: str, text: str, tip: str) -> SimpleNamespace:
    """``McpKind(label, sessions, procs, footprint, called_sessions, calls, text, tip)``."""
    return SimpleNamespace(label=label, sessions=4, procs=4, footprint=300 * MIB, called_sessions=1,
                           calls=2, text=text, tip=tip)


def _cost(sentence: str = "MCP servers: 5 in 4 sessions hold 453 MB") -> SimpleNamespace:
    """``McpCost(built_at, kinds, footprint, sessions, sentence, schema)``."""
    kinds = (
        _kind("server.py", "server.py · 4 sessions · 300 MB · called in 1 since yesterday", "tip one"),
        _kind("orbit-mcp", "orbit-mcp · 1 session · 153 MB · not tied to a tool name", "tip two"),
    ) if sentence else ()
    return SimpleNamespace(built_at=base.FIXED_NOW, kinds=kinds, footprint=453 * MIB if sentence else 0,
                           sessions=4 if sentence else 0, sentence=sentence, schema="bswap.mcp/1")


FINDING = "server.py runs in 4 sessions and was called in 1 of them since yesterday: it holds 300 MB"


def _mcp(cost: Any, finding: str = FINDING, raises: Exception | None = None) -> types.ModuleType:
    """``mcp.build(capacity, sessions, calls, *, now)``, ``mcp.to_json(cost)``,
    ``mcp.doctor_finding(cost)``; ``built`` records each build."""
    mod = types.ModuleType("cc_usage_widget.mcp")
    mod.MCP_SCHEMA = "bswap.mcp/1"
    mod.built = []

    def build(capacity_snap: Any, sessions: Any, calls: Any, *, now: float) -> Any:
        mod.built.append(SimpleNamespace(capacity=capacity_snap, sessions=tuple(sessions), calls=calls, now=now))
        if raises is not None:
            raise raises
        return cost

    def to_json(c: Any) -> Any:
        return {"schema": c.schema, "sentence": c.sentence,
                "kinds": [{"label": k.label, "text": k.text, "calls": k.calls} for k in c.kinds]}

    mod.build = build
    mod.to_json = to_json
    mod.doctor_finding = lambda c: finding
    return mod


def _day(key: str, workers: int, *, passes: int = 10, queue_passes: int = 0, bypass: int = 0) -> Any:
    """A real ``tuning.TuningDay``: its local day, how many passes counted it, the most test
    workers seen at once (1 GB each) and, when the queue was on, how many passes ran around it."""
    from cc_usage_widget import tuning

    return tuning.TuningDay(day=key, passes=passes, workers_most=workers, workers_bytes=workers * GIB,
                            queue_passes=queue_passes, bypass_passes=bypass, bypass_most=2 if bypass else 0)


def _save_days(widget: Path, days: list[Any]) -> Path:
    """The days written by the real ``tuning.save`` into the test's own data folder."""
    from cc_usage_widget import tuning

    return Path(tuning.save(days, path=str(widget / "tuning.json")))


DOCKER_OUTPUT = f'"{CANARY}"\t1GiB / 2GiB\n"orbit-db"\t512MiB / 7.6GiB\n'
"""What ``docker stats --no-stream`` prints for two containers, in the module's own format."""
ADVICE = "The VM holds 4.5 GB and its containers use 1.5 GB: its memory limit can be lowered in the app's own settings"


def _containers(output: Any = DOCKER_OUTPUT, raises: BaseException | None = None) -> types.ModuleType:
    """The real ``containers.read`` behind a runner stand-in: the command's call reaches the real
    parser, totals and advice, while no container tool is ever started. ``asked`` records each
    call's keyword arguments, ``argv`` each command line the runner was handed."""
    from cc_usage_widget import containers as real

    mod = types.ModuleType("cc_usage_widget.containers")
    mod.asked = []
    mod.argv = []

    def runner(argv: Any, timeout: float) -> str:
        mod.argv.append((tuple(argv), timeout))
        if raises is not None:
            raise raises
        return output

    def read(runner_arg: Any = None, *, vm_bytes: Any = None, timeout: float = 4.0, now: Any = None) -> Any:
        mod.asked.append({"runner": runner_arg, "vm_bytes": vm_bytes, "timeout": timeout, "now": now})
        return real.read(runner, vm_bytes=vm_bytes, timeout=timeout, now=now, docker="/opt/example/bin/docker")

    mod.read = read
    mod.vm_bytes_for = real.vm_bytes_for
    mod.CONTAINER_PRODUCTS = real.CONTAINER_PRODUCTS
    return mod


def _vm_snapshot(products: tuple[str, ...] = ("Docker Desktop",), **over: Any) -> capacity.CapacitySnapshot:
    """The calm fixture with a container VM of 4.5 GB among the tools, its members belonging to
    *products* (``ToolGroup.products``); *over* replaces snapshot fields (``state``)."""
    vm = capacity.ToolGroup(key="container_vm", label="Container VM", kind=capacity.KIND_VM, procs=1,
                            footprint=4608 * MIB, products=products)
    snap = base._snapshot()
    return dataclasses.replace(snap, tools=(*snap.tools, vm), **over)


def _unreadable() -> Any:
    """``_isolated`` with no process table: every pass is ``ok: false``."""
    iso = base._isolated(table=None, panel_running=False)

    @contextlib.contextmanager
    def ctx() -> Iterator[Any]:
        with iso as env:
            capacity.default_table = lambda: None  # type: ignore[assignment]
            procs.default_table = lambda: None  # type: ignore[assignment]
            yield env

    return ctx()


# ---------------------------------------------------------------------------
# 1. bswap capacity mcp
# ---------------------------------------------------------------------------

CALLS = {"1c6f7d2b-3e4a-4b5c-9d8e-0f1a2b3c4d5e": {"server": 1}}


MCP_ROWS = (
    base.fleet_mod.SessionRow(pid=100, cwd="/work/orbit", name="orbit-7c", status="waiting", session_id="sid-orbit-7c"),
    base.fleet_mod.SessionRow(pid=200, cwd="/work/lumen", name="lumen-2", status="idle", session_id="sid-lumen-2"),
)
"""Two live sessions of the fixture table, each running one long-lived child (100 MB each)."""
MCP_CALLS = {"sid-orbit-7c": {"server": 2}}
"""The calls since yesterday: orbit-7c called its server twice; lumen-2 called none."""


def test_mcp_prints_the_sentence_each_kind_and_the_finding_from_one_reading() -> None:
    """The real model's words, in its order: the sentence, one line per kind, the idle line,
    then the finding. The real ``mcp.build`` is handed this pass's reading of the fixture table,
    the fleet's rows and the calls since yesterday, so the counts are the panel's and the command composes
    none of them; ``--json`` is ``mcp.to_json`` of the same build."""
    from cc_usage_widget import mcp as real_mcp

    asked: list[tuple[Any, float]] = []

    def calls(settings: Any, now: float) -> Any:
        asked.append((settings, now))
        return MCP_CALLS

    with base._isolated(table=base._table(), fleet_rows=MCP_ROWS), \
            _patched(bswap_cli, "_capacity_mcp_calls", calls):
        rc, out, err = base._run(["capacity", "mcp"])
        rc_json, js, _e = base._run(["cap", "mcp", "--json"])
        snap, _host = bswap_cli._capacity_sample(MCP_ROWS, {}, quick=True)
    expected = real_mcp.build(snap, MCP_ROWS, MCP_CALLS, now=base.FIXED_NOW)
    lines = _lines(out)
    assert rc == 0 and err == "", (rc, err)
    sentence = lines.index("MCP servers: 2 in 2 sessions hold 200 MB")
    first = lines.index("node server.js · 1 session · 100 MB · called in 1 since yesterday")
    second = lines.index("python3 helper.py · 1 session · 100 MB")
    idle = lines.index("1 of the 2 sessions that run them called none since yesterday (about 100 MB).")
    assert sentence < first < second < idle, lines
    assert [k.text for k in expected.kinds] == [lines[first], lines[second]], expected
    finding = real_mcp.doctor_finding(expected)
    assert (f"ℹ {finding}" in lines) if finding else not any(line.startswith("ℹ") for line in lines), lines
    assert rc_json == 0 and json.loads(js) == json.loads(json.dumps(real_mcp.to_json(expected))), js
    assert len(asked) == 2 and asked[0][1] == base.FIXED_NOW, asked


def test_mcp_with_no_reading_or_no_build_says_so_and_exits_1() -> None:
    """Nothing read is never "no MCP server": a pass that could not read, a build that raised and
    a build without the mcp module each exit 1 with the reason and print no sentence. The
    control: a reading that found no server is exit 0 with its own words."""
    mod = _mcp(_cost())
    with _unreadable(), _module("mcp", mod):
        rc, out, err = base._run(["capacity", "mcp"])
        rc_json, js, _e = base._run(["capacity", "mcp", "--json"])
    assert rc == 1 and "Not measured" in err and "MCP servers:" not in out, (rc, out, err)
    assert "No MCP server" not in out, out
    assert rc_json == 1 and js.strip() == "null", (rc_json, js)
    assert mod.built == [], "a build was made from a pass that did not read"

    for failing in (_mcp(_cost(), raises=RuntimeError("boom")), None):
        with base._isolated(snapshot=base._snapshot()), _module("mcp", failing):
            rc, out, err = base._run(["capacity", "mcp"])
        assert rc == 1 and "could not be counted" in err, (rc, err)
        assert "No MCP server" not in out and "MCP servers:" not in out, out

    with base._isolated(snapshot=base._snapshot()), _module("mcp", _mcp(_cost(sentence=""), finding="")):
        rc, out, err = base._run(["capacity", "mcp"])
    assert rc == 0 and "No MCP server runs in a live Claude Code session." in _lines(out), (rc, out, err)
    assert not any(line.startswith("ℹ") for line in _lines(out)), out


def _real_cost(**over: Any) -> Any:
    """A real ``mcp.McpCost`` of ten sessions that run servers, seven of them idle today."""
    from cc_usage_widget import mcp as real_mcp

    kind = real_mcp.McpKind("server.py", 10, 12, 453 * MIB, None, None,
                            "server.py · 10 sessions · 453 MB · not tied to a tool name", "tip")
    fields: dict[str, Any] = dict(built_at=base.FIXED_NOW, kinds=(kind,), footprint=453 * MIB, sessions=10,
                                  sentence="MCP servers: 12 in 10 sessions hold 453 MB",
                                  idle_sessions=7, idle_footprint=440 * MIB)
    fields.update(over)
    return real_mcp.McpCost(**fields)


def test_mcp_says_how_many_sessions_called_no_server_since_yesterday_and_when_that_is_unknown() -> None:
    """SPEC-CAPACITY 19.1 as joined, over two days since Z8 of the wave 7 fix round: the figure
    that needs no tie between a server and its calls. Known, one line says how many of the
    sessions that run servers called none since yesterday and what their servers hold; unknown
    (the two days not both counted whole), one line says so: an unknown is never printed as 0
    idle sessions, nor left out so the reader assumes every session used its servers. When the
    model's finding holds the idle figure, the figure is said once, in the finding: the rule that
    leaves the idle line out must still match the new words, or a person reads it twice.
    The JSON is ``mcp.to_json`` itself: its own keys, none added or renamed here."""
    from cc_usage_widget import mcp as real_mcp

    outs = {}
    for name, cost in (("known", _real_cost()), ("unread_memory", _real_cost(idle_footprint=None)),
                       ("unknown", _real_cost(idle_sessions=None, idle_footprint=None))):
        with base._isolated(snapshot=base._snapshot()), \
                _patched(bswap_cli, "_capacity_mcp_cost", lambda *a, _c=cost, **k: _c):
            rc, out, err = base._run(["capacity", "mcp"])
            rc_json, js, _e = base._run(["capacity", "mcp", "--json"])
        assert rc == 0 and rc_json == 0 and err == "", (name, rc, err)
        assert json.loads(js) == json.loads(json.dumps(real_mcp.to_json(cost))), (name, js)
        outs[name] = _lines(out)
    # Seven of ten is also the model's finding, which says the figure with what to do about it:
    # the same numbers are on one line, not two.
    for name, size in (("known", "about 440 MB"), ("unread_memory", "")):
        said = [line for line in outs[name] if "of the 10 sessions that run them called none since yesterday" in line]
        assert len(said) == 1 and said[0].startswith("ℹ MCP servers: 7 of the 10 sessions"), (name, outs[name])
        assert (size in said[0]) if size else ("hold" not in said[0]), (name, said)
    assert not any("0 MB" in line for line in outs["unread_memory"]), outs["unread_memory"]
    # Two of ten is a figure and no finding: its own line, once.
    few = _real_cost(idle_sessions=2, idle_footprint=100 * MIB)
    with base._isolated(snapshot=base._snapshot()), \
            _patched(bswap_cli, "_capacity_mcp_cost", lambda *a, **k: few):
        lines = _lines(base._run(["capacity", "mcp"])[1])
    assert [line for line in lines if "called none" in line] == [
        "2 of the 10 sessions that run them called none since yesterday (about 100 MB)."], lines
    unknown = [line for line in outs["unknown"] if "called none" in line or "not counted" in line]
    assert unknown == [
        "MCP tool calls are not counted over two whole days yet, so how many sessions called none is unknown."], \
        outs["unknown"]
    assert not any("today" in line for name in outs for line in outs[name]), outs
    assert not any("of the 10 sessions" in line for line in outs["unknown"]), outs["unknown"]
    # No server runs: no idle line at all, known or not.
    for idle in (0, None):
        none_run = _real_cost(kinds=(), footprint=None, sessions=0, sentence="", idle_sessions=idle, idle_footprint=None)
        with base._isolated(snapshot=base._snapshot()), \
                _patched(bswap_cli, "_capacity_mcp_cost", lambda *a, _c=none_run, **k: _c):
            lines = _lines(base._run(["capacity", "mcp"])[1])
        assert "No MCP server runs in a live Claude Code session." in lines, lines
        assert not any("called none" in line or "not counted" in line for line in lines), lines


def test_the_doctor_takes_its_mcp_sentence_from_the_model_alone() -> None:
    """``bswap doctor`` prints ``mcp.doctor_finding`` word for word and keeps no copy of its rule:
    the real model's idle finding reaches the doctor whole, and when the model's maker is
    replaced, the doctor's line follows it, so a rule changed in the model changes the doctor."""
    from cc_usage_widget import mcp as real_mcp

    cost = _real_cost()
    expected = real_mcp.doctor_finding(cost)
    assert expected.startswith("MCP servers: 7 of the 10 sessions that run them called none since yesterday"), expected
    iso = dict(snapshot=base._snapshot(), table=base._table(panel_mb=90))
    with _patched(bswap_cli, "_capacity_mcp_cost", lambda *a, **k: cost):
        doc, text = _doctor(**iso)
        assert doc["machine"]["mcp_finding"] == expected and f"ℹ {expected}" in text, (doc["machine"], text)
        with _patched(real_mcp, "doctor_finding", lambda c: "orbit-7c sentence from the model"):
            doc, text = _doctor(**iso)
        assert doc["machine"]["mcp_finding"] == "orbit-7c sentence from the model", doc["machine"]
        assert expected not in text and "ℹ orbit-7c sentence from the model" in text, text
        with _patched(real_mcp, "doctor_finding", lambda c: ""):
            doc, text = _doctor(**iso)
        assert doc["machine"]["mcp_finding"] == "" and "called none" not in text, text


def test_capacity_json_carries_mcp_right_after_vendors_and_null_when_not_built() -> None:
    """Other lanes and scripts read ``mcp`` by its place in the contract: right after
    ``vendors``. A document that was not built is null, never an empty document that would say
    no server runs."""
    from cc_usage_widget import mcp as real_mcp

    with base._isolated(table=base._table(), fleet_rows=MCP_ROWS), \
            _patched(bswap_cli, "_capacity_mcp_calls", lambda settings, now: MCP_CALLS):
        rc, out, _err = base._run(["capacity", "--json"])
    doc = json.loads(out)
    keys = list(doc)
    assert rc == 0 and keys[keys.index("vendors") + 1] == "mcp", keys
    assert keys[-3:] == ["vendors", "mcp", "system_big"], keys
    assert list(doc["mcp"]) == list(real_mcp.to_json(real_mcp.McpCost(built_at=0.0))), doc["mcp"]
    assert (doc["mcp"]["sentence"], doc["mcp"]["idle_sessions"]) == ("MCP servers: 2 in 2 sessions hold 200 MB", 1), doc
    mod = _mcp(_cost())

    with base._isolated(snapshot=base._snapshot()), _module("mcp", None):
        doc = json.loads(base._run(["capacity", "--json"])[1])
    assert doc["mcp"] is None, doc["mcp"]
    with _unreadable(), _module("mcp", mod):
        mod.built.clear()
        doc = json.loads(base._run(["capacity", "--json"])[1])
    assert doc["mcp"] is None and mod.built == [], (doc["mcp"], mod.built)
    with base._isolated(snapshot=base._snapshot(), settings={"capacity_enabled": False}), _module("mcp", mod):
        doc = json.loads(base._run(["capacity", "--json"])[1])
    assert doc["mcp"] is None, "the panel does not build it while Capacity is off, and the JSON follows the panel"


class _FakeStore:
    """``AttributionStore`` with the readers ``mcp_calls(day)`` and ``mcp_calls_recent(now)``; any
    write is recorded. ``days`` records the one-day reader, ``nows`` the two-day one."""

    made: list["_FakeStore"] = []
    read_ok = True
    answer: Any = None
    fails = False

    def __init__(self, path: Any = None, projects_dir: Any = None) -> None:
        self.path = path
        self.days: list[str] = []
        self.nows: list[float] = []
        self.writes: list[str] = []
        _FakeStore.made.append(self)

    def load(self) -> None:
        pass

    @property
    def file_read(self) -> bool:
        return _FakeStore.read_ok

    def mcp_calls(self, day: str) -> Any:
        self.days.append(day)
        if _FakeStore.fails:
            raise AttributeError("an older store has no counter")
        return _FakeStore.answer

    def mcp_calls_recent(self, now: float) -> Any:
        self.nows.append(now)
        if _FakeStore.fails:
            raise AttributeError("an older store has no counter")
        return _FakeStore.answer

    def save(self, *a: Any, **k: Any) -> None:
        self.writes.append("save")


def test_the_calls_come_from_the_panels_store_and_are_unknown_when_it_was_not_read() -> None:
    """The call figures are the panel's own (``attribution.json`` in the data folder), asked of
    the store's two-day reader with this moment, read and never written. A store switched off, a
    file not read, a store without the counter or the test flag each give None: a day nobody
    read is not a day of no calls."""
    with _patched(attribution, "AttributionStore", _FakeStore), base._isolated(snapshot=base._snapshot()) as env:
        _FakeStore.made.clear()
        _FakeStore.read_ok, _FakeStore.answer, _FakeStore.fails = True, CALLS, False
        got = bswap_cli._capacity_mcp_calls({}, base.FIXED_NOW)
        store = _FakeStore.made[-1]
        assert got == CALLS, got
        assert Path(store.path) == env.widget / "attribution.json", store.path
        assert store.nows == [base.FIXED_NOW] and store.days == [] and store.writes == [], \
            (store.nows, store.days, store.writes)

        _FakeStore.read_ok = False
        assert bswap_cli._capacity_mcp_calls({}, base.FIXED_NOW) is None
        assert _FakeStore.made[-1].nows == [], "an unread file was asked for its calls"
        _FakeStore.read_ok, _FakeStore.fails = True, True
        assert bswap_cli._capacity_mcp_calls({}, base.FIXED_NOW) is None
        _FakeStore.fails = False
        made = len(_FakeStore.made)
        assert bswap_cli._capacity_mcp_calls({"cost_by_project_enabled": False}, base.FIXED_NOW) is None
        assert len(_FakeStore.made) == made, "the store was opened while it is switched off"
    with _patched(attribution, "AttributionStore", _FakeStore), \
            base._isolated(snapshot=base._snapshot(), live_flag=None):
        made = len(_FakeStore.made)
        assert bswap_cli._capacity_mcp_calls({}, base.FIXED_NOW) is None
        assert len(_FakeStore.made) == made, "the store was read under the test flag"


def test_the_calls_are_since_yesterday_by_the_stores_own_rule() -> None:
    """Z8 of the wave 7 fix round, through the REAL store the panel writes: a session is idle when
    it made no MCP call since yesterday, so a call made late yesterday still counts five minutes
    past midnight, and the figure is unknown (None, never {}) until both days were counted whole.
    The command keeps no copy of that rule: it asks ``AttributionStore.mcp_calls_recent``."""
    from cc_usage_widget.attribution import AttributionPass, AttributionStore

    today = local_day_key(base.FIXED_NOW)
    yesterday = (dt.date.fromisoformat(today) - dt.timedelta(days=1)).isoformat()
    before = (dt.date.fromisoformat(today) - dt.timedelta(days=2)).isoformat()
    key = "claude\x1forbit\x1fsid-orbit-7c"
    with base._isolated(snapshot=base._snapshot()) as env:
        path = env.widget / "attribution.json"
        store = AttributionStore(path=path, projects_dir=env.widget)
        store.prune(today=before)  # counting began two days ago: yesterday and today are whole
        store.apply(AttributionPass(mcp_adds=(
            (key, "sid-orbit-7c", before, "orbit-db", 9),   # outside the two days
            (key, "sid-orbit-7c", yesterday, "orbit-db", 3),
            (key, "sid-orbit-7c", today, "orbit-db", 2),
            ("claude\x1flumen\x1fsid-lumen-2", "sid-lumen-2", yesterday, "pat", 1),
        )))
        store.save(force=True)
        written = path.read_bytes()
        got = bswap_cli._capacity_mcp_calls({}, base.FIXED_NOW)
        assert got == {"sid-orbit-7c": {"orbit-db": 5}, "sid-lumen-2": {"pat": 1}}, got
        assert path.read_bytes() == written, "the command wrote the panel's store"

        partial = AttributionStore(path=path, projects_dir=env.widget)
        partial.prune(today=yesterday)  # counting began yesterday: yesterday is partial
        partial.apply(AttributionPass(mcp_adds=((key, "sid-orbit-7c", today, "orbit-db", 2),)))
        partial.save(force=True)
        assert bswap_cli._capacity_mcp_calls({}, base.FIXED_NOW) is None, \
            "a day counted in part made the sessions whose calls were not read look idle"


PATH_NAME = "/private/canary/x"
"""A session whose Claude Code name is a folder path (Z6 of the wave 7 fix round)."""
PATH_CANARY = "/private"


def _path_named_rows() -> tuple[Any, ...]:
    """The fixture's live session (pid 100 in ``/work/orbit``) under a name that is a path."""
    return (base.fleet_mod.SessionRow(pid=100, cwd="/work/orbit", name=PATH_NAME, status="waiting",
                                      session_id="sid-canary-1"),)


def test_a_session_name_that_is_a_path_reaches_no_command_output() -> None:
    """Z6 of the wave 7 fix round: a fleet row named with a path carried it through the real
    Capacity engine into the session JSON. Claude Code's name for a session can be a folder path,
    and a path may reach no row, sentence or JSON, so every command takes its rows through
    ``control.safe_name`` with the session's place, where it gets them: bswap capacity (rows,
    sessions, --json), the doctor (its largest holder is this session), the TUI's Capacity and
    Doctor entries, bswap sessions (a copy names the session it was copied from), and bswap
    handoff's candidate list and its messages; the Command Center, which counts sessions and
    names none, is checked too. The control: the session is still there, under its place."""
    import test_cli_wave6 as w6

    # The path-named session holds 5 GB, more than any tool or app: the doctor names it.
    big = base.StaticTable({**base._procs(), 100: base._proc(50, 5000, ("claude",), base.CLAUDE, comm="9.9.9",
                                                             cwd="/work/orbit")}, base._host())
    outputs: dict[str, str] = {}
    with base._isolated(table=big, fleet_rows=_path_named_rows()) as env:
        for argv in (["capacity"], ["capacity", "--json"], ["capacity", "sessions"],
                     ["capacity", "sessions", "--json"], ["capacity", "tools"], ["capacity", "mcp"],
                     ["capacity", "mcp", "--json"], ["capacity", "orphans", "--json"],
                     ["doctor"], ["doctor", "--json"]):
            rc, out, err = base._run(argv)
            outputs[" ".join(argv)] = out + err
        doc = json.loads(base._run(["capacity", "--json"])[1])
        by_pid = {row["pid"]: row["name"] for row in doc["sessions"]}
        assert by_pid.get(100) == "orbit", doc["sessions"]
        assert "orbit" in [row["name"] for row in doc["control"]["sessions"]], doc["control"]["sessions"]
        outputs["tui capacity"] = repr(bswap_cli._capacity_menu_entries(bswap_cli._capacity_machine_view(with_room=True)))
        outputs["tui doctor"] = repr(bswap_cli._capacity_machine_view(quick=True)["snap"])
        html = env.root / "dashboard.html"
        with _patched(bswap_cli, "_collect_claude_radar_rows", lambda: ([], {})), \
                _patched(bswap_cli, "_collect_codex_quota_rows", lambda **kw: []), \
                _patched(bswap_cli, "_load_antigravity_snapshot", lambda **kw: None), \
                _patched(bswap_cli, "_data_home", lambda: env.widget):
            rc, out, err = base._run(["dashboard", "--no-open", "--path", str(html)])
        assert rc == 0, (rc, out, err)
        outputs["dashboard"] = html.read_text(encoding="utf-8")
    assert "orbit" in outputs["capacity sessions"], outputs["capacity sessions"]
    assert "Largest holder: orbit (session)" in base._plain(outputs["doctor"]), outputs["doctor"]

    outputs["sessions"] = w6._sessions_output((
        w6._sess(100, "sid-canary-1", "/work/orbit", name=PATH_NAME),
        w6._sess(102, "sid-copy-2", "/work/orbit", name="orbit-copy", parent="sid-canary-1"),
    ))
    assert "copied from orbit" in outputs["sessions"], outputs["sessions"]

    def two(repo: Path) -> list[Any]:
        return [w6._sess(4301, "sid-canary-1", str(repo.parent / "gone"), name=PATH_NAME, status="idle", pinned=False),
                w6._sess(4302, "sid-canary-2", str(repo), name="/private/canary/y", status="idle", pinned=False)]

    with w6._handoff_world(two) as world:
        rc_many, outputs["handoff candidates"] = w6._run(bswap_cli._cmd_handoff, ["sid-canary"], confirm=lambda _q: True)
        rc_gone, outputs["handoff message"] = w6._run(bswap_cli._cmd_handoff, ["sid-canary-1"], confirm=lambda _q: True)
        assert world.launched == [], world.launched
    assert rc_many == 2 and "gone  sid-canary-1" in base._plain(outputs["handoff candidates"]), outputs
    assert rc_gone == 1 and "Session gone: its folder is not there" in base._plain(outputs["handoff message"]), outputs

    leaked = {name: text for name, text in outputs.items() if PATH_CANARY in text}
    assert leaked == {}, leaked


def test_the_busiest_list_cuts_a_session_name_to_the_rows_width() -> None:
    """Z6 of the wave 7 fix round: the busiest list printed its owner whole, and a live name that
    was the start of a prompt ran past 100 characters. The owner is cut to the 28 characters the
    session rows use."""
    long_name = "please look at the failing build and fix whatever broke it before lunch"
    line = capacity.ProcLine(pid=501, start_us=11, label="node vitest", footprint=4 * GIB, cpu_pct=97.0,
                             owner=long_name)
    with base._isolated(snapshot=base._snapshot(top_cpu=(line,))):
        lines = _lines(base._run(["capacity"])[1])
    busy = [text for text in lines if text.startswith("node vitest")]
    assert busy and busy[0].endswith(long_name[:28]) and long_name[:29] not in busy[0], busy


# ---------------------------------------------------------------------------
# 2. The doctor: the MCP finding and the budget
# ---------------------------------------------------------------------------


def _doctor(**iso: Any) -> tuple[dict[str, Any], str]:
    with base._isolated(**iso):
        rc, js, err = base._run(["doctor", "--json"])
        _rc, text, _e = base._run(["doctor"])
    assert rc == 0, (rc, err)
    plain = base._plain(text)
    return json.loads(js), plain[plain.index("5. Machine (Capacity)"):]


def test_the_doctor_prints_the_mcp_finding_and_counts_it_as_no_issue() -> None:
    """The finding is a line in section 5 and in ``machine.mcp_finding``; the issue count and
    the strict exit do not move with it: there is nothing for ``--fix`` or the owner to repair
    from here, and the panel never edits Claude Code's configuration. The real model decides:
    seven idle of ten is a finding, an unknown idle count with no tied kind is none."""
    from cc_usage_widget import mcp as real_mcp

    iso = dict(snapshot=base._snapshot(), table=base._table(panel_mb=90))
    quiet_cost, loud_cost = _real_cost(idle_sessions=None, idle_footprint=None), _real_cost()
    with _patched(bswap_cli, "_capacity_mcp_cost", lambda *a, **k: quiet_cost):
        quiet, quiet_text = _doctor(**iso)
    with _patched(bswap_cli, "_capacity_mcp_cost", lambda *a, **k: loud_cost):
        loud, loud_text = _doctor(**iso)
    finding = real_mcp.doctor_finding(loud_cost)
    assert finding and real_mcp.doctor_finding(quiet_cost) == "", finding
    assert loud["machine"]["mcp_finding"] == finding and quiet["machine"]["mcp_finding"] == "", loud["machine"]
    assert f"ℹ {finding}" in loud_text and finding not in quiet_text, loud_text
    assert loud["issues_count"] == quiet["issues_count"], (loud["issues_count"], quiet["issues_count"])
    assert loud["machine"]["issues"] == [] and finding not in json.dumps(loud["issues"]), loud["issues"]
    assert loud_text.count("⚠") == quiet_text.count("⚠"), (loud_text, quiet_text)


def test_the_panels_footprint_is_compared_with_its_budget() -> None:
    """``capacity_self_budget_mb`` (150 MB unless set): above it is a Machine issue, as above
    the cap is; at or under it is none; above the cap the cap's issue stands alone (one
    footprint, one issue); a setting that is not a number falls back to 150."""
    snap = base._snapshot()
    issues = bswap_cli._capacity_issues

    def budget_issues(mb: int, settings: dict[str, Any] | None = None) -> list[str]:
        return [i for i in issues(snap, settings or {}, mb * MIB) if "capacity_self_" in i]

    assert budget_issues(150) == [] and budget_issues(149) == []
    over = budget_issues(151)
    assert len(over) == 1 and "capacity_self_budget_mb (150 MB)" in over[0] and "151 MB" in over[0], over
    assert budget_issues(200, {"capacity_self_budget_mb": 300}) == []
    assert len(budget_issues(301, {"capacity_self_budget_mb": 300})) == 1
    assert len(budget_issues(200, {"capacity_self_budget_mb": "lots"})) == 1
    capped = budget_issues(1100)
    assert len(capped) == 1 and "capacity_self_cap_mb (1024 MB)" in capped[0], capped
    assert issues(snap, {}, None) == [], "an unread footprint is not over any budget"

    calm, calm_text = _doctor(snapshot=base._snapshot(), table=base._table(panel_mb=90))
    big, big_text = _doctor(snapshot=base._snapshot(self_footprint=200 * MIB), table=base._table(panel_mb=200))
    assert calm["machine"]["panel"]["over_budget"] is False and calm["machine"]["panel"]["self_budget_mb"] == 150
    assert "Panel budget: 90 MB of 150 MB (capacity_self_budget_mb)" in calm_text, calm_text
    assert big["machine"]["panel"]["over_budget"] is True, big["machine"]["panel"]
    assert big["issues_count"] == calm["issues_count"] + 1, (big["issues_count"], calm["issues_count"])
    assert any("capacity_self_budget_mb (150 MB)" in i for i in big["issues"]), big["issues"]
    assert "Panel budget: 200 MB, above its 150 MB (capacity_self_budget_mb)" in big_text, big_text

    gone, gone_text = _doctor(snapshot=base._snapshot(), table=base._table(), panel_running=False)
    assert gone["machine"]["panel"]["over_budget"] is None, gone["machine"]["panel"]
    assert "Panel budget: 150 MB (capacity_self_budget_mb); no panel runs to compare" in gone_text, gone_text


def test_the_budget_setting_reads_as_the_panel_reads_it() -> None:
    """``capacity_self_budget_mb`` is the panel's setting (default 150, bounds 32 to 8192): the
    doctor must judge the footprint against the value the panel itself reads, through the real
    normalizer, or the two would disagree on whether the panel is over its budget. A value that
    is not a number reads as the default; a value out of bounds reads as the normalizer clamps it
    (not as the default: the real ``contracts.normalize_settings`` clamps every int setting).
    The doctor's own reader gives the same figure for a raw mapping, and its budget line and
    JSON follow the value read."""
    from cc_usage_widget.contracts import normalize_settings

    cases = (
        ("unset", None, 150),
        ("set", 300, 300),
        ("junk", "lots", 150),
        ("below", 10, 32),
        ("above", 99_999, 8192),
    )
    for label, raw, expected in cases:
        stored = {} if raw is None else {"capacity_self_budget_mb": raw}
        assert normalize_settings(stored)["capacity_self_budget_mb"] == expected, (label, normalize_settings(stored))
        assert bswap_cli._capacity_self_budget_mb(stored) == expected, (label, bswap_cli._capacity_self_budget_mb(stored))
        doc, text = _doctor(snapshot=base._snapshot(), table=base._table(panel_mb=90), settings=stored)
        panel = doc["machine"]["panel"]
        assert panel["self_budget_mb"] == expected, (label, panel)
        assert panel["over_budget"] is (90 > expected), (label, panel)
        line = (f"Panel budget: 90 MB, above its {expected} MB (capacity_self_budget_mb)" if 90 > expected
                else f"Panel budget: 90 MB of {expected} MB (capacity_self_budget_mb)")
        assert line in text, (label, text)
        budget_issue = [i for i in doc["issues"] if "capacity_self_budget_mb" in i]
        assert len(budget_issue) == (1 if 90 > expected else 0), (label, doc["issues"])


# ---------------------------------------------------------------------------
# 3. The 15-minute load and the cores
# ---------------------------------------------------------------------------


SUPER_PERFORMANCE = (("Super", 6), ("Performance", 12))
"""The build Mac's two kinds of core under its own names, fastest first (SPEC-CAPACITY 19.5 as
joined): neither is called efficiency there, so no name may be assumed."""


def _machine(**over: Any) -> capacity.Machine:
    """The fixture's real ``capacity.Machine`` with the 15-minute load and the kinds of core."""
    fields: dict[str, Any] = dict(load15=8.0, core_kinds=SUPER_PERFORMANCE)
    fields.update(over)
    return dataclasses.replace(base._snapshot().machine, **fields)


def test_the_15_minute_load_and_the_cores_print_only_when_read() -> None:
    """Read, they reach the Machine block, the doctor's section and the JSON, each kind under the
    Mac's own name; not read, the block keeps its two loads and its core count, the doctor
    prints no load line, and the JSON says null and an empty list: a load of 0.0, 0 cores or a
    kind named performance on a Mac that calls it Super would be a reading nobody took."""
    read = dataclasses.replace(base._snapshot(), machine=_machine())
    unread = dataclasses.replace(base._snapshot(), machine=_machine(load15=None, core_kinds=()))
    outputs = {}
    for name, snap in (("read", read), ("unread", unread)):
        with base._isolated(snapshot=snap):
            outputs[name] = (base._plain(base._run(["capacity"])[1]), json.loads(base._run(["capacity", "--json"])[1]),
                             base._plain(base._run(["doctor"])[1]))
    text, doc, doctor = outputs["read"]
    assert "load 6.0 / 7.0 / 8.0 (1, 5 and 15 min) on 18 cores: 6 Super, 12 Performance" in text, text
    assert doc["machine"]["load15"] == 8.0, doc["machine"]
    assert doc["machine"]["core_kinds"] == [{"name": "Super", "cores": 6}, {"name": "Performance", "cores": 12}], doc
    assert "cores_performance" not in doc["machine"] and "cores_efficiency" not in doc["machine"], doc["machine"]
    assert "Load 6.0 / 7.0 / 8.0 (1, 5 and 15 min) on 18 cores: 6 Super, 12 Performance" in doctor, doctor
    assert "efficiency" not in text + doctor and "performance," not in text + doctor, text
    text, doc, doctor = outputs["unread"]
    assert "load 6.0 / 7.0 on 18 cores" in text and "15 min" not in text, text
    assert "Super" not in text and "Performance" not in text and "cores:" not in text, text
    assert doc["machine"]["load15"] is None and doc["machine"]["core_kinds"] == [], doc["machine"]
    assert "Load " not in doctor, doctor
    no_load = _machine(load15=None)
    assert bswap_cli._machine_load_words(no_load) == "load 6.0 / 7.0 on 18 cores: 6 Super, 12 Performance"
    three = _machine(core_kinds=(("Super", 4), ("Performance", 8), ("Efficiency", 4)))
    assert bswap_cli._machine_load_words(three).endswith("on 18 cores: 4 Super, 8 Performance, 4 Efficiency")
    # A pair the reader cannot vouch for (no name, a count that is not a positive whole number)
    # empties the kinds whole, as the engine itself does: never a half.
    for broken in ((("Super", 6), ("", 12)), (("Super", 0), ("Performance", 12)), (("Super", "6"),)):
        machine = _machine(core_kinds=broken)
        assert bswap_cli._machine_load_words(machine).endswith("on 18 cores"), broken
        assert "cores:" not in bswap_cli._machine_load_words(machine), broken
        assert bswap_cli._cap_machine_json(machine)["core_kinds"] == [], broken


class _LiveLike(procs.LibprocTable):
    """A table the engine takes for the live one (``reads_live_processes`` is true), over the
    fixture's processes and a fixed answer for each sysctl: no ctypes, no process of this Mac.
    The engine asks only such a table for the kinds of core, so only such a table can show
    whether the command hands the engine the live table or something that hides it."""

    SYSCTL_INT = {"hw.nperflevels": 2, "hw.perflevel0.logicalcpu": 6, "hw.perflevel1.logicalcpu": 12}
    SYSCTL_STR = {"hw.perflevel0.name": "Super", "hw.perflevel1.name": "Performance"}

    def __init__(self, inner: Any) -> None:  # noqa: D401 - no libproc handle is opened
        self._inner = inner

    def pids(self) -> Any:
        return self._inner.pids()

    def info(self, pid: int) -> Any:
        return self._inner.info(pid)

    def usage(self, pid: int) -> Any:
        return self._inner.usage(pid)

    def cwd(self, pid: int) -> Any:
        return self._inner.cwd(pid)

    def argv(self, pid: int) -> Any:
        return self._inner.argv(pid)

    def env_value(self, pid: int, key: str) -> Any:
        return self._inner.env_value(pid, key)

    def path(self, pid: int) -> Any:
        return self._inner.path(pid)

    def open_paths(self, pid: int) -> Any:
        return self._inner.open_paths(pid)

    def host(self) -> Any:
        return self._inner.host()

    def _sysctl_int(self, name: str) -> Any:
        return self.SYSCTL_INT.get(name)

    def _sysctl_str(self, name: str) -> Any:
        return self.SYSCTL_STR.get(name)


def test_the_command_hands_the_engine_the_live_table_so_the_kinds_of_core_are_read() -> None:
    """Found on the build Mac (C3 of the wave 7 join): ``bswap capacity --json`` said
    ``core_kinds: []`` on a Mac whose sysctl names Super and Performance, because the command
    wrapped the live table to record its host sample and the engine asks only the live table
    itself for the kinds of core. Over a table the engine takes for the live one, the kinds reach
    the text and the JSON, and ``why`` still shows the parts of the very host sample the engine
    used. The machine's own readers (ps, top, launchd's list) are stand-ins here."""
    asked: list[str] = []
    live = _LiveLike(base._table(panel_mb=90))
    assert capacity.reads_live_processes(live), "control: the stand-in must pass for the live table"
    with base._isolated(table=live), \
            _patched(capacity, "run_ps", lambda *a, **k: (asked.append("ps"), "")[1]), \
            _patched(capacity, "launchd_job_pids", lambda *a, **k: (asked.append("launchd"), frozenset())[1]):
        rc, js, err = base._run(["capacity", "--json"])
        _rc, text, _e = base._run(["capacity"])
    doc = json.loads(js)
    assert rc == 0 and doc["ok"] is True, (rc, err)
    assert doc["machine"]["core_kinds"] == [{"name": "Super", "cores": 6}, {"name": "Performance", "cores": 12}], doc["machine"]
    assert "cores: 6 Super, 12 Performance" in base._plain(text), base._plain(text)
    sample = live._inner.host()
    arithmetic = doc["arithmetic"]
    assert (arithmetic["free_bytes"], arithmetic["purgeable_bytes"], arithmetic["file_backed_bytes"]) == (
        sample.free, sample.purgeable, sample.file_backed), arithmetic
    assert "host" not in vars(live), "the command left its recorder on the table"


# ---------------------------------------------------------------------------
# 4. bswap capacity tuning
# ---------------------------------------------------------------------------

TODAY = dt.date.fromtimestamp(base.FIXED_NOW)


def _key(days_ago: int) -> str:
    return (TODAY - dt.timedelta(days=days_ago)).isoformat()


def test_tuning_says_how_many_days_there_are_until_three() -> None:
    """A finding needs three days of counters; before that the command says how many there are,
    in words and in the JSON, read by the real ``tuning.load`` from the panel's own tuning.json.
    A day the panel kept but could not measure (no pass read) is not a day of counters: the
    real ``tuning.report`` makes no finding from it, so counting it would print "none of the
    three habits shows" from two measured days."""
    with base._isolated() as env:
        _save_days(env.widget, [_day(_key(2), 8, passes=0), _day(_key(1), 8), _day(_key(0), 8)])
        before = sorted(p.name for p in env.widget.iterdir())
        rc, out, _err = base._run(["capacity", "tuning"])
        rc_json, js, _e = base._run(["capacity", "tuning", "--json"])
        after = sorted(p.name for p in env.widget.iterdir())
    assert rc == 0 and "Not three days of counters yet: 2 days so far." in _lines(out), out
    assert "Test workers" not in out and "None of the three habits" not in out, out
    assert rc_json == 0 and json.loads(js) == {"schema": "bswap.tuning/1", "days": 2, "enough_days": False,
                                               "findings": []}, js
    assert before == after, (before, after)


def test_tuning_prints_each_finding_with_its_numbers_and_writes_nothing() -> None:
    """The finding is the real ``tuning.report``'s own words and numbers; the command composes
    none of them, and reads without writing (the running panel keeps the counters)."""
    from cc_usage_widget import tuning

    days = [_day(_key(n), 8) for n in range(4)]
    with base._isolated() as env:
        path = _save_days(env.widget, days)
        stamp = path.stat().st_mtime_ns
        before = sorted(p.name for p in env.widget.iterdir())
        rc, out, _err = base._run(["capacity", "tuning"])
        rc_json, js, _e = base._run(["capacity", "tuning", "--json"])
        after = sorted(p.name for p in env.widget.iterdir())
        assert path.stat().st_mtime_ns == stamp, "tuning.json was written"
    lines = _lines(out)
    assert rc == 0 and "Test workers: up to 8 at once, 8.0 GB (seen on 4 of 4 days)" in lines, lines
    tip = tuning.report(tuple(days)).findings[0][2]
    assert tip in lines, lines
    doc = json.loads(js)
    assert doc["days"] == 4 and doc["enough_days"] is True and [f["key"] for f in doc["findings"]] == ["forked_workers"], doc
    assert before == after, (before, after)


def test_compare_calls_nothing_better_from_two_days_of_counters() -> None:
    """The case that matters: the panel ran five of the earlier days and two of the last five.
    The habit was a finding before; two later days can make no finding at all, so its absence
    is not called better. With a third later day it is. Calendar days, not entries: the later
    span is the last five days, whatever the panel counted in them. The verdict is the real
    ``tuning.compare``'s, not a second copy of its rule here."""
    earlier = [_day(_key(n), 8) for n in range(5, 10)]
    two_later = [_day(_key(1), 1), _day(_key(0), 1)]
    with base._isolated() as env:
        _save_days(env.widget, earlier + two_later)
        rc, out, _err = base._run(["capacity", "tuning", "--compare", "5"])
        rc_json, js, _e = base._run(["capacity", "tuning", "--compare=5", "--json"])
    lines = _lines(out)
    assert rc == 0 and "better" not in lines, lines
    assert "The last 5 days (2 with counters) beside the 5 before them (5 with counters)" in lines, lines
    doc = json.loads(js)
    row = next(r for r in doc["habits"] if r["key"] == "forked_workers")
    assert row["verdict"] == "too few days", row
    assert row["before"] == "Test workers: up to 8 at once, 8.0 GB (seen on 5 of 5 days)", row
    assert row["after"] == "not judged (2 days)", row
    assert (doc["before_days"], doc["after_days"]) == (5, 2), doc
    counters = doc["counters"]
    assert (counters["before"]["days"], counters["before"]["workers_most"]) == (5, 8), counters
    assert (counters["after"]["days"], counters["after"]["workers_most"]) == (2, 1), counters

    with base._isolated() as env:
        _save_days(env.widget, earlier + [_day(_key(2), 1)] + two_later)
        rc, out, _err = base._run(["capacity", "tuning", "--compare", "5"])
    assert rc == 0 and "better" in _lines(out), out


def test_compare_judges_the_queue_by_the_days_the_queue_was_on() -> None:
    """Heavy runs around the queue are counted only in passes where the queue was on, so that
    habit is judged by the days the queue was on (``TuningSpan.queue_days``), not by every
    measured day: three later days with the queue on for one of them cannot show that the habit
    went away, and the comparison must not call it better."""
    earlier = [_day(_key(n), 1, queue_passes=10, bypass=4) for n in range(3, 6)]
    later = [_day(_key(2), 1, queue_passes=10), _day(_key(1), 1), _day(_key(0), 1)]
    with base._isolated() as env:
        _save_days(env.widget, earlier + later)
        rc_json, js, _e = base._run(["capacity", "tuning", "--compare", "3", "--json"])
    doc = json.loads(js)
    row = next(r for r in doc["habits"] if r["key"] == "queue_bypass")
    assert rc_json == 0 and doc["after_days"] == 3, doc
    assert row["before"].startswith("Heavy checks outside the queue: in 12 passes"), row
    assert row["verdict"] == "too few days" and row["after"] == "not judged (1 day)", row
    assert doc["counters"]["after"]["queue_days"] == 1, doc["counters"]


def test_the_reading_commands_leave_no_file_behind() -> None:
    """C6 of the wave 7 join: a test run of the merged tree left a real tuning.json in the tree's
    root. ``bswap capacity tuning``, ``tuning --compare 3`` and ``mcp`` only read: with the data
    folder an empty temporary folder they leave it empty, and nothing appears in this tree's root
    or the working folder either. The control: the same commands do read there (the tuning
    command finds a file put there and says so), so an empty folder is not a folder never used."""
    repo_root = Path(__file__).resolve().parents[1]
    roots = (repo_root, Path.cwd())
    before_roots = [sorted(p.name for p in root.iterdir()) for root in roots]
    with base._isolated(table=base._table(), fleet_rows=MCP_ROWS, panel_running=False) as env:
        assert list(env.widget.iterdir()) == [], "the data folder must start empty"
        codes = [base._run(argv)[0] for argv in (["capacity", "tuning"], ["capacity", "tuning", "--compare", "3"],
                                                ["capacity", "mcp"], ["capacity", "tuning", "--json"],
                                                ["capacity", "mcp", "--json"])]
        left = sorted(p.name for p in env.widget.iterdir())
        _save_days(env.widget, [_day(_key(n), 8) for n in range(4)])
        control = base._plain(base._run(["capacity", "tuning"])[1])
    assert codes == [0, 0, 0, 0, 0], codes
    assert left == [], left
    assert "Test workers: up to 8 at once" in control, control
    assert [sorted(p.name for p in root.iterdir()) for root in roots] == before_roots, "a file appeared in the tree"


def test_compare_takes_1_to_35_days_and_refuses_anything_else_before_any_read() -> None:
    """Z13 of the wave 7 fix round: ``--compare 9999999`` with a dated record raised
    OverflowError. The span is 1 to 35 days (the counters keep about five weeks); anything else
    is the usage error, exit 2, and nothing is read: a refused option never opens tuning.json."""
    from cc_usage_widget import tuning

    loads: list[Any] = []
    real_load = tuning.load

    def load(path: Any = None) -> Any:
        loads.append(path)
        return real_load(path=path)

    with base._isolated() as env, _patched(tuning, "load", load):
        _save_days(env.widget, [_day(_key(0), 1)])
        for bad in (["--compare"], ["--compare", "0"], ["--compare", "two"], ["--compare", "36"],
                    ["--compare=9999999"], ["--compare", "9999999", "--json"], ["--compare", "-3"], ["--bogus"]):
            rc, out, err = base._run(["capacity", "tuning", *bad])
            assert rc == 2 and out == "" and "Usage: bswap capacity tuning" in err, (bad, rc, out, err)
        assert loads == [], "a refused option read the counters"
        for good in ("1", "35"):
            rc, out, err = base._run(["capacity", "tuning", "--compare", good])
            assert rc == 0 and f"The last {good} day" in base._plain(out), (good, rc, out, err)
        assert len(loads) == 2, loads


def test_tuning_that_could_not_be_read_says_so_and_exits_1() -> None:
    """Z13 of the wave 7 fix round: an unreadable tuning.json once read as zero days (exit 0,
    ``days: 0``), which says the panel counted nothing. ``tuning.load`` gives None for a file
    that is there and could not be read; the command says the counters could not be read and
    exits 1, ``null`` under --json, with and without --compare. The control: no file at all is
    zero days, exit 0 (the panel has not counted yet)."""
    with base._isolated() as env:
        path = _save_days(env.widget, [_day(_key(n), 8) for n in range(4)])
        path.chmod(0)
        try:
            runs = {tuple(argv): base._run(["capacity", "tuning", *argv])
                    for argv in ([], ["--json"], ["--compare", "3"], ["--compare", "3", "--json"])}
        finally:
            path.chmod(0o600)
        path.unlink()
        path.mkdir()  # a folder where the file should be: there, and not a file it wrote
        folder = base._run(["capacity", "tuning", "--json"])
        path.rmdir()
        control = base._run(["capacity", "tuning", "--json"])
    for argv, (rc, out, err) in runs.items():
        assert rc == 1 and "The tuning counters could not be read." in base._plain(err), (argv, rc, out, err)
        assert (out.strip() == "null") if "--json" in argv else (out == ""), (argv, out)
    assert folder[0] == 1 and folder[1].strip() == "null", folder
    assert control[0] == 0 and json.loads(control[1])["days"] == 0, control


def test_compare_spans_are_calendar_days_from_each_records_own_day() -> None:
    """Z14 of the wave 7 fix round: the spans are made by calendar day from ``TuningDay.day``
    alone. A record whose day is not ``YYYY-MM-DD`` is left out, never a reason to fall back to
    slicing by position (which compared spans that were not the same calendar days), and a
    mapping keyed by day, a shape ``tuning.load`` never gives, is not read as one."""
    from cc_usage_widget import tuning

    dated = [_day(_key(n), n) for n in (5, 4, 3, 1, 0)]
    odd = [tuning.TuningDay(day="not-a-day", passes=10, workers_most=99),
           tuning.TuningDay(day=_key(2).replace("-", ""), passes=10, workers_most=98),
           tuning.TuningDay(day=_key(2) + "T00:00", passes=10, workers_most=97)]
    before, after = bswap_cli._tuning_spans(tuple(dated[:3] + odd + dated[3:]), 3, TODAY)
    assert [d.day for d in after] == [_key(1), _key(0)], after
    assert [d.day for d in before] == [_key(5), _key(4), _key(3)], before
    keyed = {_key(n): _day(_key(n), n) for n in range(4)}
    assert bswap_cli._tuning_spans(keyed, 2, TODAY) == ([], []), "a mapping was read by its keys"


# ---------------------------------------------------------------------------
# 5. bswap capacity containers
# ---------------------------------------------------------------------------


def test_containers_prints_each_row_the_total_and_the_advice() -> None:
    """One read through ``containers.read``, given the VM's size from this pass so the advice can
    compare the two; the rows, the total and the advice are the real module's."""
    mod = _containers()
    with base._isolated(snapshot=_vm_snapshot()), _module("containers", mod):
        rc, out, err = base._run(["capacity", "containers"])
        rc_json, js, _e = base._run(["capacity", "containers", "--json"])
    lines = _lines(out)
    assert rc == 0 and err == "", (rc, err)
    assert any(line.startswith(CANARY) and "1.0 GB" in line and "2.0 GB" in line for line in lines), lines
    assert any(line.startswith("orbit-db") and "512 MB" in line and "7.6 GB" in line for line in lines), lines
    assert "Together 1.5 GB  ·  the VM holds 4.5 GB" in lines, lines
    assert ADVICE in lines, lines
    assert mod.asked[0] == {"runner": None, "vm_bytes": 4608 * MIB, "timeout": 4.0, "now": None}, mod.asked
    assert mod.argv[0][0][1:3] == ("stats", "--no-stream"), mod.argv
    doc = json.loads(js)
    assert rc_json == 0 and doc["ok"] is True, doc
    assert doc["rows"][1] == {"name": "orbit-db", "bytes": 512 * MIB, "limit": int(7.6 * GIB)}, doc["rows"]
    assert (doc["vm_bytes"], doc["used_bytes"], doc["advice"]) == (4608 * MIB, 1536 * MIB, ADVICE), doc


def test_a_failed_containers_read_says_why_and_exits_1() -> None:
    """The read's own note is the reason, one of the module's own sentences; nothing of the
    exception (its message can quote a path) is printed; under the test flag nothing is read.
    Each exits 1 and lists no container."""
    import subprocess

    cases = (
        (_containers(raises=subprocess.TimeoutExpired(["docker"], 4.0)), "the container tool did not answer in 4 s"),
        (_containers(raises=OSError("/work/orbit/docker.sock")), "the container tool failed"),
        (_containers(output="Cannot connect to /work/orbit/docker.sock"), "the container tool printed something else"),
    )
    for mod, why in cases:
        with base._isolated(snapshot=_vm_snapshot()), _module("containers", mod):
            rc, out, err = base._run(["capacity", "containers"])
            rc_json, js, _e = base._run(["capacity", "containers", "--json"])
        assert rc == 1 and why in err and CANARY not in out, (rc, out, err)
        assert "/work/orbit" not in err + out + js, err
        doc = json.loads(js)
        assert rc_json == 1 and doc["ok"] is False and doc["rows"] == [] and doc["note"] == why, doc
    mod = _containers()
    with base._isolated(snapshot=_vm_snapshot(), live_flag=None), _module("containers", mod):
        rc, _out, err = base._run(["capacity", "containers"])
    assert rc == 1 and mod.asked == [] and "not read under CC_USAGE_WIDGET_NO_REVEAL" in err, (rc, err, mod.asked)
    with base._isolated(snapshot=_vm_snapshot()), _module("containers", None):
        rc, _out, err = base._run(["capacity", "containers"])
    assert rc == 1 and "this build has no containers reader" in err, (rc, err)


def test_containers_are_not_read_while_memory_is_critical() -> None:
    """Z1 of the wave 7 fix round: the command bypassed the panel's critical-state guard; two
    calls against a critical reading both started the container tool. A read is a process start,
    so while the command's own Capacity reading is critical no container is read: one sentence
    says so, exit 1, ``null`` under --json. The once-a-minute bound stays the panel's alone: a
    command a person runs is its own asking, so two calls on a calm reading read twice."""
    mod = _containers()
    with base._isolated(snapshot=_vm_snapshot(state=capacity.STATE_CRITICAL)), _module("containers", mod):
        runs = [base._run(["capacity", "containers"]), base._run(["capacity", "containers", "--json"])]
    assert mod.asked == [] and mod.argv == [], "the container tool was started while memory is critical"
    for rc, out, err in runs[:1]:
        assert rc == 1 and out == "" and CANARY not in err, (rc, out, err)
        assert _lines(err) == ["The containers are not listed while this Mac's memory is critical."], err
    assert runs[1][0] == 1 and runs[1][1].strip() == "null", runs[1]

    calm = _containers()
    with base._isolated(snapshot=_vm_snapshot()), _module("containers", calm):
        codes = [base._run(["capacity", "containers"])[0] for _ in range(2)]
    assert codes == [0, 0] and len(calm.argv) == 2, (codes, calm.argv)
    with base._isolated(snapshot=_vm_snapshot()):
        help_text = " ".join(base._plain(base._run(["capacity", "--help"])[1]).split())
    assert "once-a-minute bound is the panel's alone" in help_text, help_text


def test_the_vm_figure_is_one_container_products_or_no_advice() -> None:
    """Z9 of the wave 7 fix round: the advice compares the containers with the VM, and the VM
    figure is ``containers.vm_bytes_for`` alone: one container product's VM. With two products
    running (the group holds both VMs) the containers are still listed, no advice is given, and
    the line says the VM's size is not known to be this tool's, never a size of both VMs."""
    for products in (("Colima / Lima", "Docker Desktop"), ("",)):
        mod = _containers()
        with base._isolated(snapshot=_vm_snapshot(products)), _module("containers", mod):
            rc, out, err = base._run(["capacity", "containers"])
            rc_json, js, _e = base._run(["capacity", "containers", "--json"])
        lines = _lines(out)
        assert rc == 0 and err == "", (products, rc, err)
        assert mod.asked[0]["vm_bytes"] is None, (products, mod.asked)
        assert any(line.startswith(CANARY) for line in lines) and ADVICE not in lines, (products, lines)
        assert "Together 1.5 GB  ·  the VM's size is not known to be this tool's" in lines, (products, lines)
        assert not any("4.5 GB" in line for line in lines), (products, lines)
        doc = json.loads(js)
        assert rc_json == 0 and (doc["vm_bytes"], doc["advice"]) == (None, ""), (products, doc)
    mod = _containers()
    with base._isolated(snapshot=dataclasses.replace(base._snapshot())), _module("containers", mod):
        lines = _lines(base._run(["capacity", "containers"])[1])
    assert "Together 1.5 GB  ·  the VM holds an amount that was not read" in lines, lines


class _Records(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.DEBUG)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


def test_a_container_name_reaches_no_log_line_and_no_file() -> None:
    """SPEC-CAPACITY 19.3: a container's name is shown, never logged and never written. Every
    log record of the run is caught at DEBUG; the data folder is searched afterwards. The
    control: the name does reach stdout, so the canary is in play."""
    handler = _Records()
    root = logging.getLogger()
    saved_level = root.level
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    try:
        for mod in (_containers(), _containers(output=f'"{CANARY}"\tnot a size')):
            with base._isolated(snapshot=_vm_snapshot()) as env, _module("containers", mod):
                rc, out, err = base._run(["capacity", "containers"])
                written = [p.read_bytes() for p in env.root.rglob("*") if p.is_file()]
            assert all(CANARY.encode() not in blob for blob in written), "a container's name was written to a file"
            if rc == 0:
                assert CANARY in out, "control: the name must print, or the search proves nothing"
            assert CANARY not in err, err
    finally:
        root.removeHandler(handler)
        root.setLevel(saved_level)
    assert not [m for m in handler.messages if CANARY in m], handler.messages


# ---------------------------------------------------------------------------
# 6. Registration
# ---------------------------------------------------------------------------


def test_the_three_commands_are_registered_everywhere() -> None:
    """Help, the grouped help, the completions of three shells and the did-you-mean: a command a
    person cannot find is a command nobody runs."""
    _rc, help_out = 0, ""
    with base._isolated():
        rc, help_out, _e = base._run(["capacity", "--help"])
        rc_typo, _o, typo = base._run(["capacity", "tunning"])
        rc_typo2, _o, typo2 = base._run(["capacity", "contaners"])
        rc_bad, _o, bad = base._run(["capacity", "mcp", "--bogus"])
    text = base._plain(help_out)
    for usage in ("bswap capacity mcp [--json]", "bswap capacity tuning [--json] [--compare DAYS]",
                  "bswap capacity containers [--json]"):
        assert usage in text, usage
    assert '"mcp" is what each session\'s MCP servers hold' in text, text
    assert rc_typo == 2 and "Did you mean `bswap capacity tuning`?" in typo, typo
    assert rc_typo2 == 2 and "Did you mean `bswap capacity containers`?" in typo2, typo2
    assert rc_bad == 2 and "Unknown option for `bswap capacity mcp`" in bad, bad
    import io

    grouped = io.StringIO()
    with contextlib.redirect_stdout(grouped):
        bswap_cli._cmd_help()
    for usage in ("bswap capacity mcp [--json]", "bswap capacity tuning [--json] [--compare DAYS]",
                  "bswap capacity containers [--json]"):
        assert usage in base._plain(grouped.getvalue()), usage
    for shell in ("zsh", "bash", "fish"):
        script = bswap_cli._render_completions(shell)
        for alias in ("capacity", "cap", "machine"):
            line = next(l for l in script.splitlines() if re.search(rf"\b{alias}\)|from {alias}'", l))
            for word in ("mcp", "tuning", "containers", "--compare"):
                assert re.search(rf"(?<![\w-]){re.escape(word)}(?![\w-])", line), (shell, alias, word, line)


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
