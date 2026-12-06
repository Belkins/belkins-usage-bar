"""The other AI tools in the room (``SPEC-CAPACITY.md`` 17.2): one line each for Codex and Antigravity.

The room shows every AI tool without claiming to know their sessions. What each test defends,
and why it matters:

===  =========================================================================  ============================================================
 1   a tool not in use gives no line: a quiet Mac draws nothing new              :func:`test_a_tool_not_in_use_gives_no_line`
 2   an unread part is a dash in the text and None in the data, never zero       :func:`test_an_unread_part_is_a_dash_and_none_never_zero`
 3   a count of processes is called processes, never sessions                    :func:`test_processes_are_never_called_sessions`
 4   the text for each combination of read and unread parts, word for word       :func:`test_the_text_for_each_combination_of_parts`
 5   the JSON is an allow-list, key by key                                       :func:`test_the_json_is_an_allow_list`
 6   memory jitter never asks for a publish; a tool coming into use does         :func:`test_jitter_never_publishes_and_a_new_tool_does`
 7   the worker publishes the lines, and a failing build publishes ()            :func:`test_the_worker_publishes_the_lines_and_a_failure_is_empty`
===  =========================================================================  ============================================================

The cost breakdown is the real :class:`~cc_usage_widget.contracts.CostBreakdown` the Cost section
draws; the Capacity groups are real :class:`~cc_usage_widget.capacity.ToolGroup` rows. No live
process is read.

Run directly::

    CC_USAGE_WIDGET_NO_REVEAL=1 ~/.local/share/uv/tools/claude-swap/bin/python tests/test_vendors.py
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import time
import traceback
from dataclasses import replace
from pathlib import Path
from typing import Any

os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")  # never open Finder from a test
os.environ.setdefault("CC_USAGE_WIDGET_HOME", tempfile.mkdtemp(prefix="vendors-test-"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cc_usage_widget import app as app_mod  # noqa: E402
from cc_usage_widget import antigravity, vendors  # noqa: E402
from cc_usage_widget.capacity import CapacitySnapshot, Machine, ToolGroup  # noqa: E402
from cc_usage_widget.contracts import (  # noqa: E402
    SETTINGS_DEFAULTS,
    CostBreakdown,
    IndexProgress,
    ModelUsage,
    VendorCostRow,
    WindowCost,
    normalize_settings,
)

GIB = 1024**3
MIB = 1024**2
NOW = 1_795_000_000.0
CANARY = "VENDORS_CANARY_5T9_do_not_leak"


def _cap(*groups: ToolGroup) -> CapacitySnapshot:
    return CapacitySnapshot(sampled_at=NOW, ok=True, machine=Machine(ram_total=16 * GIB, wanted=8 * GIB, available=4 * GIB),
                            headroom=4, tools=groups)


CODEX = ToolGroup(key="chatgpt_codex", label="ChatGPT / Codex", procs=4, footprint=int(2.3 * GIB))
AGY = ToolGroup(key="antigravity", label="Antigravity", procs=3, footprint=812 * MIB)


def _cost(codex_usd: float | None, *, complete: bool = True) -> CostBreakdown:
    window = WindowCost(label="Today", usd=codex_usd or 0.0, total_tokens=1000, window_days=1, days_counted=1)
    rows = () if codex_usd is None else (VendorCostRow(vendor="codex", usd=codex_usd, usage=ModelUsage(input=1000)),)
    return CostBreakdown(today=window, last_7d=window, last_30d=window, by_vendor=rows,
                         progress=IndexProgress(complete=complete))


def _agy(running: int, *, read: bool = True) -> Any:
    activity = antigravity.AntigravityLocalActivity(app_installed=True, running_conversations=running, active_24h=9,
                                                    conversations_read=read)
    return antigravity.AntigravitySnapshot(
        generated_at=NOW, probe_mode="local", plan_tier="", api_key_configured=False, api_http_status=None,
        api_latency_ms=None, api_error="", service_health=antigravity.AntigravityServiceHealth(status="ok"),
        activity=activity, quota_buckets=(), models=(), notes=())


def _snap(**over: Any) -> Any:
    return app_mod.UiSnapshot(settings=normalize_settings(dict(SETTINGS_DEFAULTS)), **over)


def _texts(lines: Any) -> list[str]:
    return [line.text for line in lines]


# ---------------------------------------------------------------------------


def test_a_tool_not_in_use_gives_no_line() -> None:
    """Every other line in the room is something running; a line for a tool nobody uses is
    noise in a page that must fit. In use: a process now, or a figure for today."""
    assert vendors.VENDORS_SCHEMA == "bswap.vendors/1"
    assert vendors.build(_cap(), _snap(), now=NOW) == ()
    assert vendors.build(None, _snap(), now=NOW) == ()
    # A complete cost index with no Codex row today, and Antigravity running nothing.
    assert vendors.build(_cap(), _snap(cost=_cost(None), antigravity=_agy(0)), now=NOW) == ()
    assert _texts(vendors.build(_cap(CODEX), _snap(), now=NOW)) == ["ChatGPT / Codex · 4 processes · 2.3 GB · — today"]
    assert _texts(vendors.build(_cap(AGY), _snap(), now=NOW)) == ["Antigravity · — conversations · 812 MB"]
    assert [line.key for line in vendors.build(_cap(CODEX, AGY), _snap(), now=NOW)] == ["codex", "antigravity"]


def test_an_unread_part_is_a_dash_and_none_never_zero() -> None:
    """Capacity off or old: no count of processes and no memory, so the line says a dash,
    and the data says ``None``; a zero would claim the tool holds nothing."""
    lines = vendors.build(None, _snap(cost=_cost(3.10), antigravity=_agy(2)), now=NOW)
    codex, agy = lines
    assert (codex.count, codex.footprint, codex.usd, codex.usd_note) == (None, None, 3.10, ""), codex
    assert codex.text == "ChatGPT / Codex · — processes · — · $3.10 today", codex.text
    assert (agy.count, agy.footprint, agy.usd, agy.usd_note) == (2, None, None, "not_tracked"), agy
    assert agy.text == "Antigravity · 2 conversations · —", agy.text
    assert "memory was not read" in codex.tip and "memory was not read" in agy.tip
    # Spend still indexing, or the index off: a dash with its reason, never $0.00.
    partial = vendors.build(_cap(CODEX), _snap(cost=_cost(3.10, complete=False)), now=NOW)[0]
    assert (partial.usd, partial.usd_note) == (None, "indexing") and partial.text.endswith("— today"), partial
    off = vendors.build(_cap(CODEX), _snap(), now=NOW)[0]
    assert (off.usd, off.usd_note) == (None, "off"), off
    none_yet = vendors.build(_cap(CODEX), _snap(cost=_cost(None)), now=NOW)[0]
    assert (none_yet.usd, none_yet.usd_note) == (None, "none_yet"), none_yet
    assert "$0" not in partial.text + off.text + none_yet.text


def test_a_zero_is_drawn_only_when_it_was_read() -> None:
    """A current Capacity reading with no Codex group proves nothing: Capacity leaves out every
    process whose memory it could not read, and records no count of them, so a Codex that is
    running with an unreadable footprint looks exactly like no Codex. The line draws dashes and
    ``None``, never ``0 processes · 0 MB``, and its tip says the processes were not found among
    those read. Antigravity's count is its own database's: one that is missing or unreadable is
    a dash, and only a database that was read and holds no running conversation is a zero."""
    absent = vendors.build(_cap(), _snap(cost=_cost(3.10)), now=NOW)
    assert [(v.count, v.footprint) for v in absent] == [(None, None)], absent
    assert absent[0].text == "ChatGPT / Codex · — processes · — · $3.10 today", absent[0].text
    assert "not found among those read" in absent[0].tip, absent[0].tip
    assert "0 processes" not in absent[0].text and " 0 MB" not in absent[0].text
    # Antigravity running, its conversation database not read: a dash; read and empty: a zero.
    unread = vendors.build(_cap(AGY), _snap(antigravity=_agy(0, read=False)), now=NOW)
    assert [(v.key, v.count, v.text) for v in unread] == [
        ("antigravity", None, "Antigravity · — conversations · 812 MB")], unread
    zero = vendors.build(_cap(AGY), _snap(antigravity=_agy(0)), now=NOW)
    assert [(v.count, v.text) for v in zero] == [(0, "Antigravity · 0 conversations · 812 MB")], zero
    # A group whose memory Capacity read stays as read (control).
    assert _texts(vendors.build(_cap(CODEX), _snap(), now=NOW)) == ["ChatGPT / Codex · 4 processes · 2.3 GB · — today"]


def test_antigravity_tells_a_read_empty_database_from_a_missing_one() -> None:
    """The snapshot carries whether the conversation database was read
    (``conversations_read``): a missing file or one without the table is not read, a database
    with the table and no running conversation is read with zero, and the flag survives the
    snapshot's JSON round trip (an older snapshot without it reads as not read)."""
    import sqlite3
    import tempfile

    from cc_usage_widget.antigravity import collect_antigravity_snapshot

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        empty_db = root / "empty.db"
        con = sqlite3.connect(str(empty_db))
        con.execute("CREATE TABLE conversation_summaries (conversation_id TEXT, last_modified_time DATETIME, "
                    "status TEXT, not_fully_idle NUMERIC)")
        con.commit()
        con.close()
        broken_db = root / "broken.db"
        broken_db.write_bytes(b"not a database at all")

        def collect(db: Path) -> Any:
            return collect_antigravity_snapshot(
                app_plist_path=root / "a.plist", ide_plist_path=root / "i.plist", config_json_path=root / "c.json",
                cli_settings_path=root / "s.json", summaries_db_path=db, statusline_path=root / "sl.json",
                api_key_path=root / "k.json", discover_cli=False, transport=_NoNetwork(), probe_gcp=False, env={},
                now=NOW)

        read, missing, broken = collect(empty_db), collect(root / "missing.db"), collect(broken_db)
    assert (read.activity.conversations_read, read.activity.running_conversations) == (True, 0), read.activity
    assert missing.activity.conversations_read is False and broken.activity.conversations_read is False
    for snap in (read, missing):
        back = antigravity.snapshot_from_dict(antigravity.snapshot_to_dict(snap))
        assert back is not None and back.activity.conversations_read is snap.activity.conversations_read
    old = antigravity.snapshot_to_dict(read)
    del old["activity"]["conversations_read"]
    assert antigravity.snapshot_from_dict(old).activity.conversations_read is False


class _NoNetwork:
    """A transport that refuses every request: no test reaches the network."""

    def get(self, url: str, headers: dict[str, str], timeout: float) -> Any:
        raise OSError("no network in tests")


def test_processes_are_never_called_sessions() -> None:
    """The room's sessions are Claude Code's, verified one by one; a Codex process count
    called sessions would be a claim nobody checked (13.9)."""
    for lines in (vendors.build(_cap(CODEX, AGY), _snap(cost=_cost(1.0), antigravity=_agy(2)), now=NOW),
                  vendors.build(_cap(replace(CODEX, procs=1)), _snap(), now=NOW)):
        for line in lines:
            assert "session" not in line.text, line.text
            assert line.noun in ("processes", "conversations")
            assert "not its sessions" in line.tip or line.key == "antigravity", line.tip
    one = vendors.build(_cap(replace(CODEX, procs=1)), _snap(), now=NOW)[0]
    assert one.text.startswith("ChatGPT / Codex · 1 process · "), one.text


def test_the_text_for_each_combination_of_parts() -> None:
    """Word for word: count read or not, memory read or not, spend read or not."""
    cases = [
        ((_cap(CODEX), _snap(cost=_cost(3.10))), "ChatGPT / Codex · 4 processes · 2.3 GB · $3.10 today"),
        ((_cap(CODEX), _snap(cost=_cost(123.4))), "ChatGPT / Codex · 4 processes · 2.3 GB · $123 today"),
        ((None, _snap(cost=_cost(3.10))), "ChatGPT / Codex · — processes · — · $3.10 today"),
        ((_cap(), _snap(cost=_cost(3.10))), "ChatGPT / Codex · — processes · — · $3.10 today"),
        ((_cap(CODEX), _snap(cost=_cost(3.10, complete=False))), "ChatGPT / Codex · 4 processes · 2.3 GB · — today"),
        ((_cap(AGY), _snap(antigravity=_agy(2))), "Antigravity · 2 conversations · 812 MB"),
        ((_cap(AGY), _snap(antigravity=_agy(1))), "Antigravity · 1 conversation · 812 MB"),
        ((None, _snap(antigravity=_agy(2))), "Antigravity · 2 conversations · —"),
        ((_cap(AGY), _snap()), "Antigravity · — conversations · 812 MB"),
    ]
    for (cap, snap), want in cases:
        got = _texts(vendors.build(cap, snap, now=NOW))
        assert got == [want], (want, got)


def test_the_json_is_an_allow_list() -> None:
    """Agents read these keys; nothing else of the snapshot rides along."""
    lines = vendors.build(None, _snap(cost=_cost(3.10), antigravity=_agy(2)), now=NOW)
    doc = vendors.to_json(lines)
    assert list(doc) == ["schema", "lines"] and doc["schema"] == "bswap.vendors/1"
    assert [list(line) for line in doc["lines"]] == [
        ["key", "title", "count", "noun", "footprint", "usd", "usd_note", "text", "rows"]] * 2
    assert doc["lines"][0] == {"key": "codex", "title": "ChatGPT / Codex", "count": None, "noun": "processes", "footprint": None,
                               "usd": 3.1, "usd_note": "", "text": "ChatGPT / Codex · — processes · — · $3.10 today",
                               "rows": []}
    assert vendors.to_json(()) == {"schema": "bswap.vendors/1", "lines": []}
    # No path: the only slashes are the schema's and the group's own title.
    assert "/" not in json.dumps(doc).replace("bswap.vendors/1", "").replace("ChatGPT / Codex", ""), doc


def test_jitter_never_publishes_and_a_new_tool_does() -> None:
    """A publish is a full menu rebuild. Codex's memory moves a few MB every pass; it rides
    with the next publish. A tool coming into use, a count or a spend step is a change."""
    before = vendors.build(_cap(CODEX), _snap(cost=_cost(3.10)), now=NOW)
    jitter = vendors.build(_cap(replace(CODEX, footprint=CODEX.footprint + 30 * MIB)), _snap(cost=_cost(3.13)), now=NOW)
    assert vendors.display_key(before) == vendors.display_key(jitter)
    for moved in (vendors.build(_cap(replace(CODEX, procs=5)), _snap(cost=_cost(3.10)), now=NOW),
                  vendors.build(_cap(CODEX), _snap(cost=_cost(3.30)), now=NOW),
                  vendors.build(_cap(CODEX, AGY), _snap(cost=_cost(3.10)), now=NOW),
                  vendors.build(None, _snap(cost=_cost(3.10)), now=NOW)):
        assert vendors.display_key(moved) != vendors.display_key(before), moved
    worker = app_mod.BackgroundWorker(publish=lambda _s: None, snapshot=_snap(), sources=())
    worker._control_clock_fn = time.time
    worker._capacity_read_at = time.time()
    fresh = replace(_cap(CODEX), sampled_at=time.time())
    assert worker._vendors_moved(replace(worker._snapshot, capacity=fresh)) is True
    published = replace(worker._snapshot, capacity=fresh, vendors=worker._build_vendors(
        replace(worker._snapshot, capacity=fresh), time.time()))
    wobble = replace(fresh, tools=(replace(CODEX, footprint=CODEX.footprint + 20 * MIB),))
    assert worker._vendors_moved(replace(published, capacity=wobble)) is False


def test_the_worker_publishes_the_lines_and_a_failure_is_empty() -> None:
    """The lines ride on the publish; a build that raises is one log line by type and an
    empty tuple, never the lines of a pass before."""
    published: list[Any] = []
    worker = app_mod.BackgroundWorker(publish=published.append,
                                      snapshot=_snap(cost=_cost(3.10), antigravity=_agy(2)), sources=())
    worker._publish(worker._snapshot)
    assert _texts(published[-1].vendors) == ["ChatGPT / Codex · — processes · — · $3.10 today",
                                             "Antigravity · 2 conversations · —"], published[-1].vendors
    first = published[-1].vendors
    worker._publish(worker._snapshot)
    assert published[-1].vendors is first, "unchanged lines are the same object"
    lines: list[str] = []
    saved_log, saved_build = app_mod._log, vendors.build
    app_mod._log = lambda message: lines.append(str(message))  # type: ignore[assignment]
    vendors.build = lambda *a, **k: (_ for _ in ()).throw(KeyError(CANARY))  # type: ignore[assignment]
    try:
        worker._publish(worker._snapshot)
        worker._publish(worker._snapshot)
    finally:
        app_mod._log, vendors.build = saved_log, saved_build  # type: ignore[assignment]
    assert published[-1].vendors == (), published[-1].vendors
    assert [line for line in lines if "vendors" in line] == ["vendors build failed: KeyError"], lines
    assert CANARY not in "".join(lines)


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
        print(
            f"ERROR: {len(orphans)} test(s) are defined in this file but were never "
            f"collected — they sit below the `if __name__` guard: " + ", ".join(orphans)
        )
    return 1 if (failures or orphans) else 0


if __name__ == "__main__":
    raise SystemExit(main())
