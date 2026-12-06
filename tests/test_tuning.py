"""Which tuning would help this Mac (``cc_usage_widget.tuning``, SPEC-CAPACITY 19.2).

What these tests hold, and why each matters:

* a finding is made only from counters of at least three days, and says its numbers: a
  "habit" read from one bad afternoon would send a person to change a repository for nothing.
  Each of the three findings is tried at three days (made) and at two (not made);
* a pass is counted only when it was read: a snapshot that failed or carries no developer-tool
  count adds nothing, so an unread pass never reads as a quiet one;
* going around the queue is counted only where it is certain: the queue on, read at the same
  moment, holding no run, and a heavy check running. A pass where the queue holds a run, is
  off, or was read long before says nothing and is not counted;
* the file holds counts only: a canary package name and folder path in the labels and the
  queue's record reach neither ``tuning.json`` nor a finding, and the file is 0600;
* the file keeps 35 days, and a file this module did not write is not read;
* a change is called better only when the later span has at least three days;
* the first typecheck of a rise from none overlaps nothing, and a date handed twice is one day
  (X12 of the wave 7 fix round);
* a file that is there and cannot be read is unread (``None``), never empty, and the panel's
  tuner does not write over it until it has read it (X13).

Every clock this file reads is a fixed time it builds (5 December 2026, local noon), never the
real one. Every file is in a temporary folder this test makes. No real process, queue or file
is read.

Run standalone:
    CC_USAGE_WIDGET_NO_REVEAL=1 ~/.local/share/uv/tools/claude-swap/bin/python tests/test_tuning.py
"""

from __future__ import annotations

import json
import os
import re
import stat
import sys
import tempfile
import time
import traceback
from pathlib import Path
from types import SimpleNamespace
from typing import Any

os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cc_usage_widget import tuning  # noqa: E402
from cc_usage_widget.heavy_queue import QueueLane, QueueRuns, QueueState  # noqa: E402
from cc_usage_widget.tuning import TuningDay  # noqa: E402

CANARY_PKG = "orbit-7c-canary-pkg"
CANARY_PATH = "/work/orbit/zq9-canary-folder"
GIB = 1024**3

# Noon on 5 December 2026, local time: the day key is "2026-12-05" in any zone.
NOON = time.mktime((2026, 12, 5, 12, 0, 0, 0, 0, -1))
FIXED_DAY = "2026-12-05"
NEXT_DAY = "2026-12-06"


def _snap(*counts: tuple[str, int, int], at: float = NOON, ok: bool = True) -> Any:
    """A stand-in Capacity snapshot carrying exactly ``dev_counts``."""
    return SimpleNamespace(ok=ok, sampled_at=at, dev_counts=tuple(counts))


def _queue(running: int, *, at: float = NOON, off: bool = False, installed: bool = True, unavailable: str = "") -> QueueState:
    lanes = () if unavailable else (QueueLane("mem", None, running, 0, ()), QueueLane("cpu", None, 0, 1, ()))
    return QueueState(installed, off, unavailable, lanes, at)


def _no_runs(start: float, end: float) -> QueueRuns | None:
    return None


def _day(day: str, **values: Any) -> TuningDay:
    return TuningDay(day, **values)


def _tmp() -> Path:
    return Path(tempfile.mkdtemp(prefix="tuning-test-"))


def _clean(folder: Path) -> None:
    for item in folder.iterdir():
        item.unlink()
    folder.rmdir()


# ---------------------------------------------------------------------------
# Findings need three days, and say their numbers
# ---------------------------------------------------------------------------


def test_forked_workers_is_named_from_three_days_and_not_from_two() -> None:
    """Eight workers at once on three days is a habit; the same on two days is not yet one.
    The text gives the most at once, their memory and the days seen, so the person can check."""
    three = [
        _day("2026-12-01", passes=100, workers_most=8, workers_bytes=int(9.6 * GIB)),
        _day("2026-12-02", passes=100, workers_most=2, workers_bytes=GIB),
        _day("2026-12-03", passes=100, workers_most=6, workers_bytes=6 * GIB),
    ]
    got = tuning.report(three).findings
    assert [f[0] for f in got] == ["forked_workers"], got
    assert got[0][1] == "Test workers: up to 8 at once, 9.6 GB (seen on 2 of 3 days)", got[0][1]
    assert "vitest" in got[0][2] and "not in this count" not in got[0][2], got[0][2]
    assert tuning.report(three[:2]).findings == (), "a finding from two days"


def test_four_workers_at_once_is_where_the_habit_starts() -> None:
    """A runner held to three workers is already tuned: naming it would ask for a change that
    is done. Four at once is named."""
    days = [_day(f"2026-12-0{i}", passes=10, workers_most=3, workers_bytes=GIB) for i in (1, 2, 3)]
    assert tuning.report(days).findings == ()
    days[1] = _day("2026-12-02", passes=10, workers_most=4, workers_bytes=GIB)
    assert [f[0] for f in tuning.report(days).findings] == ["forked_workers"]


def test_repeated_typechecks_is_named_from_three_days_and_not_from_two() -> None:
    """Typechecks that start while another runs, three times over three days, are named with
    their numbers; over two days they are not."""
    three = [
        _day("2026-12-01", passes=50, typecheck_runs=10, typecheck_overlaps=2),
        _day("2026-12-02", passes=50, typecheck_runs=6, typecheck_overlaps=1),
        _day("2026-12-03", passes=50, typecheck_runs=5, typecheck_overlaps=0),
    ]
    got = tuning.report(three).findings
    assert got and got[0][0] == "repeated_typechecks", got
    assert got[0][1] == "Typechecks: 21 started, 3 while another ran (seen on 2 of 3 days)", got[0][1]
    # The first two days alone hold the same three overlaps: only their number of days is short.
    assert tuning.report(three[:2]).findings == (), "a finding from two days"
    two_overlaps = [_day(d.day, passes=50, typecheck_runs=4, typecheck_overlaps=0) for d in three]
    two_overlaps[0] = _day("2026-12-01", passes=50, typecheck_runs=4, typecheck_overlaps=2)
    assert tuning.report(two_overlaps).findings == (), "two overlaps in three days is below the floor of 3"


def test_queue_bypass_is_named_from_three_queue_days_and_not_from_two() -> None:
    """Heavy checks seen outside the queue on three days the queue was on are named; the days
    the queue was off say nothing about going around it, so they do not make up the three."""
    three = [
        _day("2026-12-01", passes=80, queue_passes=80, bypass_passes=4, bypass_most=2),
        _day("2026-12-02", passes=80, queue_passes=80, bypass_passes=0),
        _day("2026-12-03", passes=80, queue_passes=60, bypass_passes=3, bypass_most=1),
    ]
    got = tuning.report(three).findings
    assert [f[0] for f in got] == ["queue_bypass"], got
    assert got[0][1] == "Heavy checks outside the queue: in 7 passes, up to 2 at once (seen on 2 of 3 days)", got[0][1]
    off_day = [three[0], three[2], _day("2026-12-04", passes=80, queue_passes=0)]
    assert tuning.report(off_day).findings == (), "a day with the queue off counted as a queue day"


def test_a_day_with_no_measured_pass_does_not_count_toward_three() -> None:
    """A day the panel never read (the Mac asleep, Capacity off) holds zeros that were never
    measured: it must not make up the three days."""
    days = [
        _day("2026-12-01", passes=10, workers_most=8, workers_bytes=GIB),
        _day("2026-12-02", passes=10, workers_most=8, workers_bytes=GIB),
        _day("2026-12-03", passes=0),
    ]
    assert tuning.report(days).findings == ()


# ---------------------------------------------------------------------------
# One pass at a time
# ---------------------------------------------------------------------------


def test_observe_folds_workers_typechecks_and_the_queue_into_the_day() -> None:
    """The counters a finding reads, built pass by pass: the most workers at once and their
    memory, a typecheck counted when it starts (not every pass it runs), one that starts while
    another runs counted as overlapping, and a heavy check with the queue on and empty counted
    as going around it. A launcher label (``pnpm typecheck``) is not a second run."""
    tuner = tuning.Tuner(runs_reader=_no_runs)
    passes = [
        (_snap(("node processChild.js", 3, 3 * GIB), ("node tsc", 1, 400 * 1024**2)), 0),
        (_snap(("node processChild.js", 5, 6 * GIB), ("node tsc", 1, 400 * 1024**2), ("pnpm typecheck", 1, 1)), 1),
        (_snap(("node tsc", 3, GIB), ("pnpm typecheck", 3, 1)), 1),
        (_snap(("node tsc", 1, GIB)), 0),
        (_snap(), 0),
    ]
    days: tuple[TuningDay, ...] = ()
    for i, (snap, running) in enumerate(passes):
        at = NOON + 10 * i
        snap.sampled_at = at
        days = tuner.observe(snap, _queue(running, at=at), at)
    today = days[-1]
    assert today.day == FIXED_DAY and today.passes == 5, today
    assert (today.workers_most, today.workers_bytes) == (5, 6 * GIB), today
    # The first pass is the baseline (its run may have started before the panel looked);
    # 1 -> 3 is two starts, both with another running.
    assert (today.typecheck_runs, today.typecheck_overlaps) == (2, 2), today
    assert today.queue_passes == 5, today
    # Passes 1 and 4 had a heavy check with the queue empty; 2 and 3 had a queued run. The most
    # at once outside it: 3 workers and 1 tsc in the first pass.
    assert (today.bypass_passes, today.bypass_most) == (2, 4), today


def test_vitest_workers_are_counted_as_test_workers_and_its_runner_is_not() -> None:
    """E3 of the wave 7 join: vitest, the write-up's main case, forks a worker per core and
    titles each ``node (vitest N)``, which ``capacity.label_for`` reads as ``node vitest
    worker``. Those are the workers; the runner itself (``node vitest``) is not a worker, so
    one run with 8 workers is 8 at once, not 9."""
    tuner = tuning.Tuner(runs_reader=_no_runs)
    days = tuner.observe(_snap(("node vitest worker", 8, 8 * GIB), ("node vitest", 1, GIB)), None, NOON)
    assert (days[-1].workers_most, days[-1].workers_bytes) == (8, 8 * GIB), days[-1]
    assert "node vitest worker" in tuning.TEST_WORKER_LABELS and "node vitest" not in tuning.TEST_WORKER_LABELS


def test_an_unread_pass_adds_nothing() -> None:
    """A Capacity pass that failed, or a snapshot with no developer-tool count, is not a quiet
    pass: counting it would make "no workers" out of "not read"."""
    tuner = tuning.Tuner(runs_reader=_no_runs)
    tuner.observe(_snap(("node processChild.js", 9, 9 * GIB), ok=False), _queue(0), NOON)
    tuner.observe(SimpleNamespace(ok=True, sampled_at=NOON), _queue(0), NOON + 10)
    tuner.observe(None, _queue(0), NOON + 20)
    days = tuner.observe(_snap(("node processChild.js", "x", 1)), _queue(0), NOON + 30)
    assert days[-1].passes == 0 and days[-1].workers_most == 0 and days[-1].queue_passes == 0, days


def test_the_queue_counts_only_when_on_read_and_at_the_same_moment() -> None:
    """Going around the queue is only certain while the queue was on and read beside the pass.
    Off, not installed, not read, or read a minute before: no queue pass and no bypass."""
    heavy = ("node tsc", 2, GIB)
    for queue in (
        _queue(0, off=True),
        _queue(0, installed=False),
        _queue(0, unavailable="the mem lane could not be opened"),
        _queue(0, at=NOON - 31),
        None,
    ):
        tuner = tuning.Tuner(runs_reader=_no_runs)
        today = tuner.observe(_snap(heavy), queue, NOON)[-1]
        assert (today.queue_passes, today.bypass_passes) == (0, 0), (queue, today)
    tuner = tuning.Tuner(runs_reader=_no_runs)
    today = tuner.observe(_snap(heavy), _queue(0, at=NOON - 29), NOON)[-1]
    assert (today.queue_passes, today.bypass_passes, today.bypass_most) == (1, 1, 2), today


def test_the_queue_totals_are_read_once_a_minute_and_kept_unknown_until_read() -> None:
    """The record of runs is up to 5 MB: it is read at most once a minute, and the day's totals
    stay unknown (``None``, drawn as a dash) until a read succeeds, never zero."""
    calls: list[tuple[float, float]] = []
    answers: list[QueueRuns | None] = [None, QueueRuns(7, 3, 125.456)]

    def reader(start: float, end: float) -> QueueRuns | None:
        calls.append((start, end))
        return answers.pop(0) if answers else QueueRuns(9, 4, 200.0)

    tuner = tuning.Tuner(runs_reader=reader)
    today = tuner.observe(_snap(), _queue(0), NOON)[-1]
    assert today.queue_runs is None and today.queue_waits is None and today.queue_wait_longest is None, today
    tuner.observe(_snap(), _queue(0, at=NOON + 30), NOON + 30)
    assert len(calls) == 1, calls
    today = tuner.observe(_snap(), _queue(0, at=NOON + 60), NOON + 60)[-1]
    assert len(calls) == 2 and (today.queue_runs, today.queue_waits, today.queue_wait_longest) == (7, 3, 125.46), today
    start, end = calls[0]
    assert start <= NOON < end and 23 * 3600 <= end - start <= 25 * 3600, calls[0]


def test_a_new_local_day_starts_its_own_counters() -> None:
    """Counters are per local day: the morning after starts at zero and the evening before is
    kept as it was."""
    tuner = tuning.Tuner(runs_reader=_no_runs)
    tuner.observe(_snap(("node processChild.js", 6, GIB)), None, NOON)
    days = tuner.observe(_snap(("node processChild.js", 2, GIB)), None, NOON + 86400)
    assert [d.day for d in days] == [FIXED_DAY, NEXT_DAY], days
    assert (days[0].workers_most, days[1].workers_most) == (6, 2), days


# ---------------------------------------------------------------------------
# The file
# ---------------------------------------------------------------------------


def test_the_file_is_0600_and_holds_counts_only() -> None:
    """``tuning.json`` lives beside the panel's state on a Mac with other users: it is 0600. It
    holds counts and dates only: the canary package name and folder path that ride in the
    labels reach neither the file nor a finding."""
    folder = _tmp()
    try:
        path = str(folder / "tuning.json")
        tuner = tuning.Tuner(runs_reader=lambda s, e: QueueRuns(4, 2, 61.0))
        days: tuple[TuningDay, ...] = ()
        for i in range(3):
            at = NOON + i * 86400
            snap = _snap(
                ("node processChild.js", 6, 6 * GIB),
                (f"node {CANARY_PKG}", 2, GIB),
                (f"{CANARY_PATH}/bin/tsc", 1, GIB),
                ("node tsc", 1 + (i % 2), GIB),
                at=at,
            )
            days = tuner.observe(snap, _queue(0, at=at), at)
        tuning.save(days, path)
        mode = stat.S_IMODE(os.stat(path).st_mode)
        assert mode == 0o600, oct(mode)
        text = Path(path).read_text(encoding="utf-8")
        report = tuning.report(tuning.load(path))
        drawn = " ".join(" ".join(f[1:]) for f in report.findings)
        for canary in (CANARY_PKG, CANARY_PATH, "orbit", "processChild", "tsc"):
            assert canary not in text, (canary, text)
            assert canary not in drawn, (canary, drawn)
        doc = json.loads(text)
        assert sorted(doc) == ["days", "schema"] and doc["schema"] == "bswap.tuning/1", doc
        keys = {key for record in doc["days"] for key in record}
        assert keys == {
            "day", "passes", "workers_most", "workers_bytes", "typecheck_runs", "typecheck_overlaps",
            "queue_passes", "bypass_passes", "bypass_most", "queue_runs", "queue_waits", "queue_wait_longest",
        }, keys
        assert report.findings and report.schema == "bswap.tuning/1"
        assert os.listdir(folder) == ["tuning.json"], "a temporary file was left"
    finally:
        _clean(folder)


def test_an_old_world_readable_file_is_replaced_by_a_0600_one() -> None:
    """A file left 0644 by hand or by an older build is not written into in place: the new one
    is made 0600 and renamed over it."""
    folder = _tmp()
    try:
        path = folder / "tuning.json"
        path.write_text("{}", encoding="utf-8")
        os.chmod(path, 0o644)
        tuning.save([_day(FIXED_DAY, passes=1)], str(path))
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
        assert tuning.load(str(path)) == (_day(FIXED_DAY, passes=1),)
    finally:
        _clean(folder)


def test_the_file_keeps_35_days() -> None:
    """Five weeks are kept, enough for a before and after; older days are dropped so the file
    cannot grow for ever. 40 days in, the 35 newest out, the oldest 34 days before the newest."""
    folder = _tmp()
    try:
        import datetime as dt

        first = dt.date(2026, 10, 27)
        days = [_day((first + dt.timedelta(days=i)).isoformat(), passes=i + 1) for i in range(40)]
        path = str(folder / "tuning.json")
        tuning.save(days, path)
        kept = tuning.load(path)
        assert len(kept) == 35, len(kept)
        assert (kept[0].day, kept[-1].day) == ("2026-11-01", FIXED_DAY), (kept[0].day, kept[-1].day)
        tuner = tuning.Tuner(days, runs_reader=_no_runs)
        after = tuner.observe(_snap(), None, NOON + 86400)
        assert len(after) == 35 and (after[0].day, after[-1].day) == ("2026-11-02", NEXT_DAY), (after[0], after[-1])
    finally:
        _clean(folder)


def test_a_file_this_module_did_not_write_is_not_read() -> None:
    """Another schema, a negative count, a name where a count goes, or a file far larger than
    35 short records: nothing is read from it rather than a part, so no figure is made up. A
    whole file of another shape is unread (``None``, X13); a bad record in a good file is
    dropped alone."""
    folder = _tmp()
    try:
        path = folder / "tuning.json"
        good = {"day": FIXED_DAY, "passes": 3}
        for doc in (
            {"schema": "bswap.tuning/2", "days": [good]},
            {"schema": "bswap.tuning/1", "days": "x"},
        ):
            path.write_text(json.dumps(doc), encoding="utf-8")
            assert tuning.load(str(path)) is None, doc
        path.write_text(
            json.dumps({"schema": "bswap.tuning/1", "days": [good, {"day": "2026-12-04", "passes": -1},
                                                              {"day": "2026-12-03", "passes": CANARY_PKG},
                                                              {"day": CANARY_PATH, "passes": 1}]}),
            encoding="utf-8",
        )
        assert tuning.load(str(path)) == (_day(FIXED_DAY, passes=3),)
        path.write_text(json.dumps({"schema": "bswap.tuning/1", "days": [good], "pad": "x" * 300_000}), encoding="utf-8")
        assert tuning.load(str(path)) is None
        assert tuning.load(str(folder / "missing.json")) == ()
    finally:
        _clean(folder)


def test_the_default_path_is_beside_the_panel_state() -> None:
    """The worker saves without a path: the file must land beside room.json in the live install,
    not in the working folder of whoever imported the module."""
    from cc_usage_widget.contracts import WIDGET_HOME

    assert tuning.tuning_path() == os.path.join(str(WIDGET_HOME), "tuning.json")
    assert tuning.TUNING_SCHEMA == "bswap.tuning/1"


# ---------------------------------------------------------------------------
# Before and after
# ---------------------------------------------------------------------------


def test_compare_calls_nothing_better_from_fewer_than_three_days() -> None:
    """A change is read as before and after. One or two quiet days after it are not evidence:
    every verdict says so until the later span has three days; then lower is better."""
    before = [_day(f"2026-12-0{i}", passes=50, workers_most=8, typecheck_overlaps=4, queue_passes=50, bypass_passes=6)
              for i in (1, 2, 3)]
    one = [_day("2026-12-04", passes=50, workers_most=2, typecheck_overlaps=0, queue_passes=50, bypass_passes=0)]
    got = tuning.compare(before, one)
    assert dict(got.verdicts) == {
        "forked_workers": "too few days", "repeated_typechecks": "too few days", "queue_bypass": "too few days"
    }, got.verdicts
    assert got.after.days == 1 and got.before.days == 3 and got.after.workers_most == 2, got
    three = [_day(f"2026-12-0{i}", passes=50, workers_most=2, typecheck_overlaps=4, queue_passes=50, bypass_passes=9)
             for i in (4, 5, 6)]
    got = tuning.compare(before, three)
    assert dict(got.verdicts) == {
        "forked_workers": "better", "repeated_typechecks": "no change", "queue_bypass": "worse"
    }, got.verdicts


def test_compare_reads_rates_per_day_so_a_longer_span_is_not_worse_for_being_longer() -> None:
    """Seven days after a change will hold more overlaps in total than three days before it,
    even if each day holds fewer: the comparison is per day."""
    before = [_day(f"2026-11-0{i}", passes=50, typecheck_overlaps=6) for i in (1, 2, 3)]
    after = [_day(f"2026-11-1{i}", passes=50, typecheck_overlaps=3) for i in range(7)]
    assert dict(tuning.compare(before, after).verdicts)["repeated_typechecks"] == "better"


def test_the_first_typecheck_of_a_rise_from_none_overlaps_nothing() -> None:
    """X12 (a) of the wave 7 fix round: two typechecks seen where the pass before saw none is two
    starts, and only the second started while another ran. A rise from one to three is two
    starts that both overlapped (the one already running); from none to one, no overlap."""
    cases = ((0, 2, 2, 1), (0, 1, 1, 0), (0, 3, 3, 2), (1, 3, 2, 2), (2, 3, 1, 1))
    for before, after, runs, overlaps in cases:
        tuner = tuning.Tuner(runs_reader=_no_runs)
        tuner.observe(_snap(*((("node tsc", before, GIB),) if before else ())), None, NOON)
        today = tuner.observe(_snap(("node tsc", after, GIB)), None, NOON + 10)[-1]
        assert (today.typecheck_runs, today.typecheck_overlaps) == (runs, overlaps), (before, after, today)


def test_a_date_handed_twice_is_counted_once() -> None:
    """X12 (b): the same measured date handed three times is one day, not three; the last
    record of a date stands. Three copies of one day make no finding, a span of one day, and
    no verdict of better or worse."""
    old = _day("2026-12-01", passes=50, workers_most=1, typecheck_overlaps=0)
    one = _day("2026-12-01", passes=50, workers_most=8, workers_bytes=GIB, typecheck_overlaps=3)
    assert tuning.report([old, one, one, one]).findings == (), "three copies of a day made a finding"
    assert tuning.report([old, one, one, one]).days == (one,), "the last record of a date stands"
    assert tuning.span([one, one, one]).days == 1
    assert tuning.span([one, one, one]).typecheck_overlaps == 3, "the day's overlaps once, not three times"
    assert tuning.span([one, old]).workers_most == 1, "the last record of a date stands"
    before = [_day(f"2026-11-0{i}", passes=50, workers_most=8, typecheck_overlaps=4) for i in (1, 2, 3)]
    after = _day("2026-12-04", passes=50, workers_most=2, typecheck_overlaps=0)
    assert dict(tuning.compare(before, [after, after, after]).verdicts) == {
        "forked_workers": "too few days", "repeated_typechecks": "too few days", "queue_bypass": "too few days"}
    three = [_day(f"2026-12-0{i}", passes=50, typecheck_overlaps=3) for i in (4, 5, 6)]
    assert tuning.compare(before * 2, three).before.typecheck_overlaps == 12, "the earlier span counted twice"


def test_a_file_that_is_there_and_cannot_be_read_is_unread_not_empty() -> None:
    """X13: a tuning.json the panel cannot read (no permission, a folder, a link, not JSON,
    another schema, too large) is unknown, ``None``; only no file at all is ``()``. Read as
    empty, the next save would write today's counters over weeks of days."""
    folder = _tmp()
    try:
        path = folder / "tuning.json"
        assert tuning.load(str(path)) == (), "no file: nothing kept yet"
        good = json.dumps({"schema": "bswap.tuning/1", "days": [{"day": FIXED_DAY, "passes": 3}]})
        unreadable = {
            "not JSON": "{not json",
            "another schema": json.dumps({"schema": "bswap.tuning/2", "days": []}),
            "days not a list": json.dumps({"schema": "bswap.tuning/1", "days": "x"}),
            "too large": json.dumps({"schema": "bswap.tuning/1", "days": [], "pad": "x" * 300_000}),
        }
        for why, text in unreadable.items():
            path.write_text(text, encoding="utf-8")
            assert tuning.load(str(path)) is None, why
        path.write_text(good, encoding="utf-8")
        os.chmod(path, 0)
        try:
            assert tuning.load(str(path)) is None, "no permission"
        finally:
            os.chmod(path, 0o600)
        assert tuning.load(str(path)) == (_day(FIXED_DAY, passes=3),), "control: the same file, readable"
        path.unlink()
        os.symlink(folder / "elsewhere.json", path)
        assert tuning.load(str(path)) is None, "a link is not followed and not read as no file"
        path.unlink()
        path.mkdir()
        assert tuning.load(str(path)) is None, "a folder"
        path.rmdir()
    finally:
        _clean(folder)


HISTORY_DAY = "2026-12-04"  # the day before FIXED_DAY: a synthetic day, no clock is read


def test_observe_never_writes_over_a_file_it_could_not_read() -> None:
    """X13: the panel's own tuner starts from nothing when tuning.json cannot be read, and the
    worker's save does not write over it; once the file reads, its days are taken in (this
    session's counts added to them) and saving goes on."""
    folder = _tmp()
    saved = (tuning.WIDGET_HOME, tuning._DEFAULT)
    try:
        tuning.WIDGET_HOME = folder  # type: ignore[assignment]
        tuning._DEFAULT = None
        path = folder / "tuning.json"
        history = {"schema": "bswap.tuning/1", "days": [
            {"day": HISTORY_DAY, "passes": 900, "workers_most": 8, "workers_bytes": GIB},
            {"day": FIXED_DAY, "passes": 40, "workers_most": 2}]}
        path.write_text(json.dumps(history), encoding="utf-8")
        os.chmod(path, 0)
        try:
            days = tuning.observe(_snap(("node processChild.js", 5, 2 * GIB)), None, now=NOON)
            assert [d.day for d in days] == [FIXED_DAY] and days[-1].passes == 1, days
            try:
                tuning.save(days)
            except OSError:
                pass
            else:
                raise AssertionError("saved over a file that was never read")
        finally:
            os.chmod(path, 0o600)
        assert json.loads(path.read_text(encoding="utf-8")) == history, "the unread file was changed"
        days = tuning.observe(_snap(("node processChild.js", 3, GIB)), None, now=NOON + 10)
        assert [d.day for d in days] == [HISTORY_DAY, FIXED_DAY], days
        assert days[0].passes == 900 and (days[1].passes, days[1].workers_most) == (42, 5), days
        tuning.save(days)
        assert [d.day for d in tuning.load(str(path)) or ()] == [HISTORY_DAY, FIXED_DAY]
        path.unlink()
        tuning._DEFAULT = None
        days = tuning.observe(_snap(("node processChild.js", 1, GIB)), None, now=NOON)
        tuning.save(days)
        assert tuning.load(str(path)) == days, "no file: the first save writes one"
    finally:
        tuning.WIDGET_HOME, tuning._DEFAULT = saved  # type: ignore[misc]
        _clean(folder)


# ---------------------------------------------------------------------------
# runner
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
