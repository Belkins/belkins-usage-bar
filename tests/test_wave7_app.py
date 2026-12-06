"""Wave 7's app lane (SPEC-CAPACITY 19.5, 19.6, and the worker half of 19.1 to 19.4).

What each test defends:

===  =====================================================================  ==============================================================================
 1   each Capacity pass publishes the MCP cost; a failed build is no object   :func:`test_the_mcp_cost_is_built_each_pass_and_a_failed_build_publishes_none`
 2   the tuning counters fold every pass, are written once a minute          :func:`test_the_tuning_counters_fold_each_pass_and_are_saved_once_a_minute`
 3   proven Codex sessions reach vendors.build, once per pass                :func:`test_the_proven_codex_sessions_reach_the_vendor_lines`
3a   a codex or settings wake drops the kept aliases and login time         :func:`test_the_codex_aliases_are_read_again_after_a_codex_or_settings_wake`
3b   the fold, the MCP cost and the Codex rows read the newest sample        :func:`test_the_fold_the_mcp_cost_and_the_codex_rows_read_the_newest_sample`
 4   a missing module publishes nothing; a test's worker reads nothing       :func:`test_a_missing_module_publishes_nothing`
 5   containers: only when asked, strict payload, once a minute, not critical :func:`test_the_containers_are_read_only_when_asked_and_never_while_critical`
 6   app_open: the container VM offer's bundle, running now, through the seam :func:`test_app_open_opens_only_an_offered_running_app_through_the_seam`
 7   the theme's two new actions reach the worker                           :func:`test_the_two_new_theme_actions_reach_the_worker`
 8   a session name that is a path reaches no surface                       :func:`test_a_path_like_session_name_reaches_no_row_tooltip_sentence_or_json`
 9   the two failure memories keep at most 256, the oldest dropped          :func:`test_the_failure_memories_keep_at_most_256_entries`
10   the title-fit gate measures once in 2 s on the icon-only/compact paths  :func:`test_the_title_fit_gate_measures_once_in_two_seconds_on_every_path`
11   only the shown tab is built; another is built once, when shown          :func:`test_only_the_shown_tab_is_built_and_another_is_built_once_when_shown`
12   a tab switched to in an open menu draws what a full build drew          :func:`test_a_tab_switched_to_in_an_open_menu_draws_what_it_drew_before`
===  =====================================================================  ==============================================================================

Every module the worker calls here is a stand-in that records its calls; nothing opens an app,
and a file a worker writes goes to a temporary folder (the checkout's root is compared before and
after). Names are synthetic.

Run directly::

    CC_USAGE_WIDGET_NO_REVEAL=1 ~/.local/share/uv/tools/claude-swap/bin/python tests/test_wave7_app.py
"""

from __future__ import annotations

import io
import os
import re
import sys
import traceback
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")

from cc_usage_widget import app as app_mod  # noqa: E402
from cc_usage_widget import capacity, card_base, control, menubar, needs, themes  # noqa: E402
from cc_usage_widget.themes import belkins as belkins_theme  # noqa: E402

import test_capacity_ui as base  # noqa: E402

NOW = base.NOW


@contextmanager
def _logged() -> Iterator[list[str]]:
    lines: list[str] = []
    real = app_mod._log
    app_mod._log = lambda line: lines.append(line)  # type: ignore[assignment]
    try:
        yield lines
    finally:
        app_mod._log = real  # type: ignore[assignment]


class _Monitor:
    def __init__(self, snap: Any) -> None:
        self.snap = snap

    def refresh(self, sessions: Any = (), *, force: bool = False) -> Any:
        return self.snap


class _Clock:
    def __init__(self, at: float = 1000.0) -> None:
        self.at = at

    def __call__(self) -> float:
        return self.at


def _worker(cap: Any, modules: dict[str, Any]) -> tuple[Any, list[Any], _Clock]:
    published: list[Any] = []
    worker = app_mod.BackgroundWorker(publish=published.append,
                                      snapshot=base._snapshot(None), sources=(), capacity=_Monitor(cap))
    worker._queue_reader = lambda: None
    worker._apps_reader = lambda: ()
    worker._apps_table = object()
    worker._wave7_loader = lambda name: modules.get(name)
    clock = _Clock()
    worker._capacity_monotonic = clock
    return worker, published, clock


class _Mcp:
    """A stand-in ``mcp`` module: ``build`` records its inputs and returns the next cost."""

    def __init__(self, *costs: Any) -> None:
        self.costs = list(costs)
        self.calls: list[tuple[Any, Any, Any]] = []

    def build(self, capacity_: Any, sessions: Any, calls: Any, *, now: float) -> Any:
        self.calls.append((capacity_, sessions, calls))
        cost = self.costs.pop(0) if self.costs else None
        if isinstance(cost, BaseException):
            raise cost
        return cost


def _cost(*kinds: tuple[str, int, int | None]) -> Any:
    return SimpleNamespace(
        sessions=sum(k[1] for k in kinds), sentence=f"MCP servers: {len(kinds)}",
        kinds=tuple(SimpleNamespace(label=k[0], sessions=k[1], procs=k[1], called_sessions=k[2], calls=k[2],
                                    footprint=100, text=f"{k[0]} · {k[1]} sessions", tip="") for k in kinds))


# ---------------------------------------------------------------------------
# 1-4: what each Capacity pass builds
# ---------------------------------------------------------------------------


def test_the_mcp_cost_is_built_each_pass_and_a_failed_build_publishes_none() -> None:
    """The Memory page draws what the MCP servers hold from ``snapshot.mcp``. Each pass builds it
    from that pass's reading and the day's tool calls; a change in what is drawn publishes (an open
    panel redraws), a figure alone does not; and a build that raised leaves NO cost, never the one
    of an earlier pass, which would show servers that may have gone (SPEC-CAPACITY 19.1)."""
    cap = base._cap()
    first, same, other = _cost(("server.py", 3, 1)), _cost(("server.py", 3, 1)), _cost(("server.py", 4, 1))
    mod = _Mcp(first, same, other, ValueError("/work/orbit/secret"), ValueError("again"))
    worker, published, _clock = _worker(cap, {"mcp": mod})
    worker._attribution_on = True
    asked: list[Any] = []
    # The store's two-day reader (Y8 of the wave 7 fix round): today and yesterday, by the time.
    # The one-day reader answers something else, so a worker that still asks it is seen.
    worker._attribution = SimpleNamespace(
        mcp_calls_recent=lambda now: asked.append(now) or {"sid-1": {"server": 2}},
        mcp_calls=lambda day: {"sid-1": {"server": 1}})
    try:
        with _logged() as lines:
            worker._run_capacity_job()
            assert published[-1].mcp is first and mod.calls[0][0] is cap, published[-1].mcp
            assert mod.calls[0][2] == {"sid-1": {"server": 2}}, "the two days' tool calls did not reach mcp.build"
            assert asked and isinstance(asked[0], float), asked
            count = len(published)
            worker._run_capacity_job()
            assert len(published) == count, "a cost that draws the same rebuilt the menu"
            assert worker._snapshot.mcp is same, "the newest cost is not the one stored"
            worker._run_capacity_job()
            assert len(published) == count + 1 and published[-1].mcp is other, "a new session count was not drawn"
            worker._run_capacity_job()
            assert published[-1].mcp is None, "a failed build published the cost of an earlier pass"
            worker._run_capacity_job()
        assert [line for line in lines if "mcp" in line] == ["mcp build failed: ValueError"], lines
        assert not any("/work" in line for line in lines), lines
        # Cost by project off: no counts at all, never the store's.
        worker._attribution_on = False
        mod.costs = [first]
        worker._run_capacity_job()
        assert mod.calls[-1][2] is None, mod.calls[-1]
    finally:
        worker.stop(timeout=2.0)


class _Tuning:
    def __init__(self, fail_save: bool = False) -> None:
        self.observed: list[Any] = []
        self.saved: list[Any] = []
        self.fail_save = fail_save
        self.findings: tuple[Any, ...] = ()

    def observe(self, snapshot: Any, queue: Any, *, now: float) -> tuple[Any, ...]:
        self.observed.append((snapshot, queue))
        return ("day",) * len(self.observed)

    def save(self, days: Any, path: Any = None) -> str:
        if self.fail_save:
            raise OSError("/home/pat/.data/tuning.json")
        self.saved.append(days)
        return ""

    def report(self, days: Any) -> Any:
        return SimpleNamespace(days=tuple(days), findings=self.findings, schema="bswap.tuning/1")


def test_the_tuning_counters_fold_each_pass_and_are_saved_once_a_minute() -> None:
    """Every Capacity pass is folded into the day's counters (the habits are measured per pass)
    and the report rides on the snapshot; the file is written at most once a minute, since a
    pass comes every 10 s. A finding that appears publishes; a write that fails is one line by
    type (its message holds the path) and the report still stands (SPEC-CAPACITY 19.2)."""
    cap = base._cap()
    mod = _Tuning()
    worker, published, clock = _worker(cap, {"tuning": mod})
    try:
        worker._run_capacity_job()
        assert len(mod.observed) == 1 and mod.observed[0][0] is cap and len(mod.saved) == 1
        clock.at += 30.0
        worker._run_capacity_job()
        assert len(mod.observed) == 2 and len(mod.saved) == 1, "written twice inside a minute"
        clock.at += 31.0
        count = len(published)
        mod.findings = (SimpleNamespace(key="forked_workers", text="Test workers: up to 8 at once", tip=""),)
        worker._run_capacity_job()
        assert len(mod.saved) == 2, "not written again after a minute"
        assert len(published) == count + 1 and published[-1].tuning.findings == mod.findings, "a finding was not drawn"
        mod.fail_save = True
        clock.at += 61.0
        with _logged() as lines:
            worker._run_capacity_job()
            clock.at += 61.0
            worker._run_capacity_job()
        assert lines == ["tuning.json write failed: OSError"], lines
        assert worker._snapshot.tuning is not None, "a failed write dropped the report"
    finally:
        worker.stop(timeout=2.0)


def test_the_proven_codex_sessions_reach_the_vendor_lines() -> None:
    """The vendor line's submenu lists the Codex sessions that can be proven (SPEC-CAPACITY 19.4).
    They are read once per Capacity pass with the kept process table, the homes' aliases and the
    time the default login last changed (X19), through ``read_checked``, and handed to
    ``vendors.build`` as ``codex_rows``; a read that failed leaves no row and is one log line per
    failing streak, by the error's type alone (Y20 of the wave 7 fix round)."""
    from cc_usage_widget import vendors

    cap = base._cap()
    rows = (SimpleNamespace(text="orbit-7c · pat · 4f2a91c0", tip="proven"),)
    reads: list[tuple[Any, Any, Any, Any]] = []
    answers: list[Any] = [(rows, ""), ((), "PermissionError"), ((), "PermissionError"), RuntimeError("/work/x"),
                          (rows, ""), ((), "OSError")]

    def read_checked(table: Any, capacity_: Any, accounts: Any, *, now: float,
                     default_login_at: Any = None) -> Any:
        reads.append((table, capacity_, accounts, default_login_at))
        answer = answers.pop(0) if answers else ((), "")
        if isinstance(answer, BaseException):
            raise answer
        return answer

    def read(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("the worker called read(), which hides the error read_checked names")

    handed: list[Any] = []
    real_build = vendors.build

    def build(capacity_: Any, snapshot: Any, *, now: float, codex_rows: Any = ()) -> Any:
        handed.append(tuple(codex_rows))
        return (SimpleNamespace(key="codex", text="Codex", tip="", count=1, noun="process", footprint=1, usd=None,
                                usd_note="", rows=tuple(codex_rows)),) if codex_rows else ()

    modules = {"codex_sessions": SimpleNamespace(read=read, read_checked=read_checked),
               "codex_accounts": SimpleNamespace(home_aliases=lambda: {"/work/.codex": "pat"},
                                                 default_login_changed_at=lambda: 1234.5)}
    worker, published, _clock = _worker(cap, modules)
    worker._capacity_read_at = None
    vendors.build = build  # type: ignore[assignment]
    try:
        worker._run_capacity_job()
        assert reads and reads[0][0] is worker._apps_table and reads[0][1] is cap, reads
        assert reads[0][2] == {"/work/.codex": "pat"} and reads[0][3] == 1234.5, reads
        assert rows in handed, handed
        assert published[-1].vendors and published[-1].vendors[0].rows == rows, "the rows did not reach the line"
        with _logged() as lines:
            worker._run_capacity_job()
            assert worker._codex_rows == () and published[-1].vendors == (), "a failed read left old rows"
            worker._run_capacity_job()  # the same streak: no second line
            worker._run_capacity_job()  # a raising stand-in: still the same streak
            worker._run_capacity_job()  # recovered
            worker._run_capacity_job()  # a new streak
        assert lines == ["codex sessions read failed: PermissionError", "codex sessions read failed: OSError"], lines
    finally:
        vendors.build = real_build  # type: ignore[assignment]
        worker.stop(timeout=2.0)


def test_a_codex_auto_switch_drops_the_kept_aliases_and_a_refused_one_keeps_them() -> None:
    """The auto-switch rewrites the default home's login file, as the explicit switch does, and
    nothing wakes the panel for it: the switch itself drops the kept alias and login time, so a
    row on the default home is judged by the new login at the next pass and not five minutes
    later. A switch that was refused changed nothing and keeps them."""
    from cc_usage_widget.contracts import SETTINGS_DEFAULTS, VENDOR_CODEX, AccountRow

    worker, _published, _clock = _worker(base._cap(), {})
    worker._settings = lambda: {**SETTINGS_DEFAULTS, "codex_autoswitch_enabled": True,  # type: ignore[assignment]
                                "codex_tracking_enabled": True}
    active = AccountRow(slot=-1, alias="main-codex", email="main@example.com", vendor=VENDOR_CODEX, is_active=True,
                        seven_day_pct=100.0)
    spare = AccountRow(slot=-2, alias="spare", email="spare@example.com", vendor=VENDOR_CODEX, is_active=False,
                       seven_day_pct=5.0)
    kept = (0.0, {"/work/.codex": "main-codex"}, 100.0)
    asked: list[str] = []
    answers = iter([(True, "switched"), (False, "refused")])

    def switch(target: str, **_kw: Any) -> tuple[bool, str]:
        asked.append(target)
        return next(answers)

    real_switch, real_best = app_mod.safe_switch_codex_auth, app_mod.best_codex_row
    app_mod.safe_switch_codex_auth = switch  # type: ignore[assignment]
    app_mod.best_codex_row = lambda rows: spare  # type: ignore[assignment]
    try:
        worker._codex_aliases = kept
        worker._maybe_autoswitch_codex((active, spare))
        assert asked == ["spare"] and worker._codex_aliases is None, (asked, worker._codex_aliases)
        worker._codex_aliases = kept
        worker._last_codex_autoswitch_at = -1e9  # past the 30 s pause between two tries
        worker._maybe_autoswitch_codex((active, spare))
        assert asked == ["spare", "spare"] and worker._codex_aliases == kept, "a refused switch dropped the aliases"
    finally:
        app_mod.safe_switch_codex_auth, app_mod.best_codex_row = real_switch, real_best  # type: ignore[assignment]


def test_the_codex_aliases_are_read_again_after_a_codex_or_settings_wake() -> None:
    """The homes' aliases and the default login's time are kept five minutes (reading them walks
    the registry). A probe renamed an account and the panel kept the old alias for those five
    minutes (Y5 of the wave 7 fix round). A wake for the Codex accounts (what every ``bswap codex``
    change sends), a settings wake and a change of a setting drop them, so the next pass reads
    them again, both together (Y20); a wake for anything else keeps them, and five minutes stays
    the bound for a change nobody announced."""
    alias = {"name": "pat"}
    login = {"at": 100.0}
    asked: list[tuple[Any, Any]] = []

    def read_checked(table: Any, capacity_: Any, accounts: Any, *, now: float,
                     default_login_at: Any = None) -> Any:
        asked.append((dict(accounts), default_login_at))
        return (), ""

    modules = {"codex_sessions": SimpleNamespace(read_checked=read_checked),
               "codex_accounts": SimpleNamespace(home_aliases=lambda: {"/work/.codex": alias["name"]},
                                                 default_login_changed_at=lambda: login["at"])}
    worker, _published, clock = _worker(base._cap(), modules)
    worker._run_accounts_job = lambda **_k: None  # type: ignore[assignment]
    worker._force_sources_due = lambda: None  # type: ignore[assignment]
    worker._collect_quota_rows = lambda: ()  # type: ignore[assignment]
    worker._maybe_autoswitch_codex = lambda quota: quota  # type: ignore[assignment]
    worker._maybe_record_quota_samples = lambda *_a: None  # type: ignore[assignment]
    worker._reload_disk_settings = lambda: None  # type: ignore[assignment]
    worker._resolve_settings_store = lambda: None  # type: ignore[assignment]
    worker._ownership_env_fields = lambda: {}  # type: ignore[assignment]
    worker._set_setting = lambda key, value: None  # type: ignore[assignment]
    try:
        worker._run_capacity_job()
        assert asked[-1] == ({"/work/.codex": "pat"}, 100.0), asked
        alias["name"], login["at"] = "pat-renamed", 200.0
        clock.at += 10.0
        worker._run_capacity_job()
        assert asked[-1] == ({"/work/.codex": "pat"}, 100.0), "kept for five minutes: nothing announced the rename"
        worker._handle_command((app_mod._CMD_EXTERNAL_WAKE, ("antigravity",)))
        worker._run_capacity_job()
        assert asked[-1][0] == {"/work/.codex": "pat"}, "a wake for something else dropped the aliases"
        worker._handle_command((app_mod._CMD_EXTERNAL_WAKE, ("codex",)))
        worker._run_capacity_job()
        assert asked[-1] == ({"/work/.codex": "pat-renamed"}, 200.0), "the codex wake kept the old alias"
        for wake in (("settings",), ("settings", "accounts")):
            alias["name"], login["at"] = f"pat-{wake[0]}", login["at"] + 1.0
            worker._handle_command((app_mod._CMD_EXTERNAL_WAKE, wake))
            worker._run_capacity_job()
            assert asked[-1] == ({"/work/.codex": f"pat-{wake[0]}"}, login["at"]), (wake, asked[-1])
        alias["name"] = "pat-set"
        worker._handle_command((app_mod._CMD_SET_SETTING, ("codex_tracking_enabled", True)))
        worker._run_capacity_job()
        assert asked[-1][0] == {"/work/.codex": "pat-set"}, "a change of a setting kept the old alias"
        # The panel's own switch rewrites the default home's login file: no wake announces it,
        # so the command itself drops the kept alias and time.
        alias["name"], login["at"] = "pat-switched", login["at"] + 1.0
        worker._switch_codex = lambda target: None  # type: ignore[assignment]
        worker._handle_command((app_mod._CMD_SWITCH_CODEX, "pat"))
        worker._run_capacity_job()
        assert asked[-1] == ({"/work/.codex": "pat-switched"}, login["at"]), "the panel's own switch kept the old alias"
        alias["name"] = "pat-late"
        clock.at += 301.0
        worker._run_capacity_job()
        assert asked[-1][0] == {"/work/.codex": "pat-late"}, "five minutes is no longer the bound"
    finally:
        worker.stop(timeout=2.0)


class _LatestMonitor:
    """A monitor as the real one answers: ``refresh`` hands back the sample it published while
    nothing a person can see changed, ``latest`` the newest sample a pass answered (X10)."""

    def __init__(self, *samples: Any) -> None:
        self.samples = list(samples)
        self.published: Any = None
        self.newest: Any = None

    def refresh(self, sessions: Any = (), *, force: bool = False) -> Any:
        sample = self.samples.pop(0)
        self.newest = sample
        if self.published is None or sample.display_key() != self.published.display_key():
            self.published = sample
        return self.published

    def latest(self) -> Any:
        return self.newest


def test_the_fold_the_mcp_cost_and_the_codex_rows_read_the_newest_sample() -> None:
    """``refresh`` hands back the published sample while its display key holds, and that key
    leaves out the developer-tool counts and each session's children: the tuning fold counted a
    pass minutes old, and the MCP cost and the Codex rows read children that had gone (Y10 of
    the wave 7 fix round). They read ``latest()``; what is published, and when, is unchanged."""
    first = base._cap()
    second = replace(first, dev_counts=(("vitest", 8, 1),), sampled_at=first.sampled_at + 10.0)
    assert first.display_key() == second.display_key() and first.dev_counts != second.dev_counts
    tuner = _Tuning()
    mcp_mod = _Mcp()
    codex_seen: list[Any] = []
    modules = {"tuning": tuner, "mcp": mcp_mod,
               "codex_sessions": SimpleNamespace(read_checked=lambda _t, cap, _a, **_k: codex_seen.append(cap)
                                                 or ((), "")),
               "codex_accounts": SimpleNamespace(home_aliases=dict, default_login_changed_at=lambda: None)}
    worker, published, _clock = _worker(first, modules)
    worker._capacity = _LatestMonitor(first, second)
    try:
        worker._run_capacity_job()
        worker._run_capacity_job()
        assert [o[0] for o in tuner.observed] == [first, second], "the fold saw the published sample again"
        assert tuner.observed[1][0].dev_counts == (("vitest", 8, 1),)
        assert [c[0] for c in mcp_mod.calls] == [first, second] and codex_seen == [first, second], codex_seen
        # The capacity drawn is still the published sample: only the readers moved.
        assert worker._snapshot.capacity is first and published[-1].capacity is first, "the published sample moved"
    finally:
        worker.stop(timeout=2.0)


def test_a_missing_module_publishes_nothing() -> None:
    """The three engines come from other lanes: until one is installed its field stays ``None``
    and nothing is logged. A worker a test builds without wiring reads none of them, so no test
    folds counters into a real ``tuning.json`` or reads a real Codex process."""
    cap = base._cap()
    worker, published, _clock = _worker(cap, {})
    try:
        with _logged() as lines:
            worker._run_capacity_job()
            worker._handle_command((app_mod._CMD_CONTAINERS_READ, None))
        assert published[-1].mcp is None and published[-1].tuning is None and published[-1].containers is None
        assert not [line for line in lines if re.search(r"mcp|tuning|container|codex", line)], lines
        worker._wave7_loader = None
        assert worker._capacity_auto_wire is False and worker._wave7("tuning") is None
    finally:
        worker.stop(timeout=2.0)
    assert app_mod._import_optional("no_such_module_w7") is None


CHECKOUT = Path(__file__).resolve().parents[1]
"""The checkout's root: ``WIDGET_HOME`` under a test, where room.json, tuning.json and the
Antigravity snapshot land when a wired worker is not pointed elsewhere."""


def _checkout_files() -> set[str]:
    """The checkout root's entries, ignored files included (room.json is git-ignored)."""
    return {entry.name for entry in CHECKOUT.iterdir()}


class _Seen(dict):  # type: ignore[type-arg]
    """What the recorders received, by reader; :attr:`sysctl` the sysctl names the live table was
    asked (kept apart: the kinds of core are asked on every engine's first pass, by design)."""

    def __init__(self, **readers: list[Any]) -> None:
        super().__init__(**readers)
        self.sysctl: list[str] = []


@contextmanager
def _real_wave7_seams(home: Path) -> Iterator[_Seen]:
    """The real ``tuning`` module writing into *home*, its queue-runs reader and the Codex and
    container reads replaced by recorders, and the live table's sysctl readers too: whatever a
    planted bug lets through is recorded, and nothing of this Mac's queue, Codex processes,
    containers or kinds of core is read (Y3 of the wave 7 fix round)."""
    from cc_usage_widget import codex_sessions, containers, heavy_queue, procs, tuning

    seen = _Seen(runs=[], codex=[], containers=[])
    asked = seen.sysctl
    saved = (tuning.WIDGET_HOME, tuning._DEFAULT, heavy_queue.read_runs, codex_sessions.read,
             codex_sessions.read_checked, containers.read, procs.LibprocTable._sysctl_int,
             procs.LibprocTable._sysctl_str)
    tuning.WIDGET_HOME = home  # type: ignore[misc]
    tuning._DEFAULT = None
    heavy_queue.read_runs = lambda *a, **k: seen["runs"].append(a)  # type: ignore[assignment]
    codex_sessions.read = lambda *a, **k: seen["codex"].append(a) or ()  # type: ignore[assignment]
    codex_sessions.read_checked = lambda *a, **k: seen["codex"].append(a) or ((), "")  # type: ignore[assignment]
    containers.read = lambda *a, **k: seen["containers"].append(a)  # type: ignore[assignment]
    procs.LibprocTable._sysctl_int = lambda _self, name: asked.append(name)  # type: ignore[assignment]
    procs.LibprocTable._sysctl_str = lambda _self, name: asked.append(name)  # type: ignore[assignment]
    try:
        yield seen
    finally:
        (tuning.WIDGET_HOME, tuning._DEFAULT, heavy_queue.read_runs, codex_sessions.read,  # type: ignore[misc]
         codex_sessions.read_checked, containers.read, procs.LibprocTable._sysctl_int,
         procs.LibprocTable._sysctl_str) = saved


def test_a_worker_a_test_wires_folds_no_real_counters_and_writes_no_tuning_json() -> None:
    """The wave-7 join found a ``tuning.json`` holding the real heavy-check queue's totals in the
    checkout: ``test_panel_update_ui`` wires a worker (``_wire_sources``) and runs a real pass, and
    the wired flag alone let the real tuning module fold this Mac's counters and save them under
    ``WIDGET_HOME``, which under a test is the checkout. The work that reads the Mac or writes a
    file runs only beside a monitor over the live process table and never under the test switch;
    a test hands its own ``_wave7_loader``.

    The test itself wrote into the checkout until Y3 of the wave 7 fix round: its worker exported
    room.json to ``WIDGET_HOME`` and its live table asked this Mac's sysctl for the kinds of core
    under the test switch. Every file the worker writes now goes to the temporary folder, the
    engine's readers beyond the process list are recorders, and the checkout's root is the same
    after the passes as before."""
    import tempfile

    from cc_usage_widget import procs
    from cc_usage_widget.contracts import SETTINGS_DEFAULTS, normalize_settings

    runners: list[Any] = []

    def recording_runner(argv: Any, timeout: float) -> str:
        runners.append(tuple(argv)[:1])
        return ""

    def wired(monitor: Any = None) -> Any:
        worker = app_mod.BackgroundWorker(
            publish=lambda _s: None, sources=(), capacity=monitor,
            snapshot=app_mod.UiSnapshot(settings=normalize_settings({**SETTINGS_DEFAULTS,
                                                                     "update_check_enabled": False})))
        # The queue a pass reads, as installed: the tuning fold then asks for its runs.
        worker._queue_reader = lambda: SimpleNamespace(installed=True, running=0, waiting=0, read_at=NOW, slots=2)
        worker._apps_reader = lambda: ()
        # Every file the worker writes, in the temporary folder; the monitor it builds over the
        # live table with recording readers for ps, top and launchd (sysctl: the seams above).
        worker._room_path = str(home / "room.json")
        worker._build_antigravity_monitor = lambda: None  # type: ignore[assignment]
        worker._build_capacity_monitor = lambda: capacity.CapacityMonitor(  # type: ignore[assignment]
            settings=worker._settings, table=procs.LibprocTable(), foreign_runner=recording_runner,
            system_big_runner=recording_runner, launchd_jobs=lambda: runners.append(("launchd",)) or None)
        return worker

    home = Path(tempfile.mkdtemp(prefix="w7-tuning-"))
    before = _checkout_files()
    with _real_wave7_seams(home) as seen:
        # 1. As test_panel_update_ui does: wired, then a real pass over the live table.
        worker = wired()
        try:
            worker._wire_sources()
            worker._run_capacity_job()
            assert worker._capacity is not None and procs.reads_live_processes(worker._capacity._table)
            worker._handle_command((app_mod._CMD_CONTAINERS_READ, None))
        finally:
            worker.stop(timeout=2.0)
        assert not (home / "tuning.json").exists(), "a test's wired worker wrote tuning.json"
        assert seen == {"runs": [], "codex": [], "containers": []}, seen
        assert (home / "room.json").exists(), "the room was not written where the test pointed it"
        assert seen.sysctl, "the live table's sysctl readers are not the recorders"
        assert _checkout_files() == before, sorted(_checkout_files() ^ before)
        # 2. Out of the test switch, a stand-in monitor with the wired flag set (test_room's way).
        switch = os.environ.pop(app_mod._NO_REVEAL_ENV, None)
        try:
            worker = wired(_Monitor(base._cap()))
            worker._capacity_auto_wire = True
            try:
                worker._run_capacity_job()
                worker._handle_command((app_mod._CMD_CONTAINERS_READ, None))
                assert worker._wave7_reads_this_mac() is False
                # The control: beside the live table and out of the switch, the gate opens.
                worker._capacity = SimpleNamespace(_table=procs.LibprocTable())
                assert worker._wave7_reads_this_mac() is True
            finally:
                worker.stop(timeout=2.0)
        finally:
            if switch is not None:
                os.environ[app_mod._NO_REVEAL_ENV] = switch
        assert not (home / "tuning.json").exists(), "a stand-in monitor's worker wrote tuning.json"
        assert seen == {"runs": [], "codex": [], "containers": []}, seen
        assert worker._wave7_reads_this_mac() is False, "the test switch did not close the gate"
    assert _checkout_files() == before, f"the test left {sorted(_checkout_files() ^ before)} in the checkout"


def test_one_pass_with_the_real_wave7_modules_reaches_every_surface() -> None:
    """Each lane tested its side against stand-ins of the others. One worker pass with the REAL
    capacity, mcp, tuning, codex_sessions, vendors and containers modules over a fixture
    process table (two Claude Code sessions each running an MCP server, a Codex command line
    holding one rollout file open, developer tools): every wave-7 field is the real type with
    the fixture's facts, and the snapshot goes through the Belkins widget's every tab and the
    JSON writers without an exception. Only the container tool's command line is a stand-in,
    and tuning.json is written in a temporary folder."""
    import tempfile
    import time as _time

    from cc_usage_widget import codex_sessions, containers, mcp, tuning, vendors
    from cc_usage_widget.contracts import SETTINGS_DEFAULTS, normalize_settings
    from cc_usage_widget.procs import HostSample, StaticTable

    uid, t0 = os.getuid(), _time.time()
    pat_home = "/work/codex-accounts/acct-pat"
    thread = "019aec3b-7d21-7f10-9a4e-5c0b8e2f6a11"
    rollout = f"{pat_home}/sessions/2026/12/05/rollout-2026-12-05T09-41-07-{thread}.jsonl"

    def proc(ppid: int, mb: int, argv: tuple[str, ...], path: str, *, age: float, cwd: str = "/work/orbit",
             **over: Any) -> dict[str, Any]:
        row = dict(ppid=ppid, uid=uid, ruid=uid, argv=argv, path=path, cwd=cwd, start_us=int((t0 - age) * 1e6),
                   footprint=mb * base.MIB, resident=mb * base.MIB // 2)
        row.update(over)
        return row

    claude, node = "/opt/tools/claude/versions/2.1.336", "/opt/node/bin/node"
    rows = {
        1: {"ppid": 0, "uid": 0, "comm": "launchd"},
        400: proc(1, 4, ("-zsh",), "/bin/zsh", age=9000.0, tdev=0x1000005, comm="zsh"),
        100: proc(400, 400, ("claude",), claude, age=900.0, tdev=0x10000005),
        101: proc(100, 120, ("node", "/srv/tools/server.mjs"), node, age=898.0),
        200: proc(400, 380, ("claude",), claude, age=600.0, cwd="/work/pat-notes", tdev=0x10000006),
        201: proc(200, 110, ("node", "/srv/tools/server.mjs"), node, age=599.0, cwd="/work/pat-notes"),
        300: proc(400, 300, ("codex",), "/opt/tools/bin/codex", age=7500.0, cwd="/work/orbit-7c", comm="codex",
                  env={"CODEX_HOME": pat_home}, open=[rollout, "/dev/null"]),
        500: proc(400, 200, ("node", "/work/orbit/node_modules/.bin/vitest"), node, age=30.0),
    }
    host = HostSample(ram_total=48 * base.GIB, free=4 * base.GIB, purgeable=base.GIB, inactive=8 * base.GIB,
                      file_backed=5 * base.GIB, compressor_occupied=2 * base.GIB, compressor_stored=6 * base.GIB,
                      swap_used=0, swap_total=0, pressure="normal", load1=4.0, load5=3.5, load15=3.25, ncpu=18,
                      cpu_idle_ticks=500, cpu_total_ticks=1000, thermal="nominal", disk_free=600 * base.GIB,
                      disk_total=1800 * base.GIB)
    table = StaticTable(rows, host)
    settings = normalize_settings(dict(SETTINGS_DEFAULTS))
    monitor = capacity.CapacityMonitor(settings=lambda: settings, table=table)

    def runner(argv: Any, timeout: float) -> str:
        assert argv[0] == "/opt/example/docker" and timeout <= 4.0, argv
        return '"orbit-db"\t812MiB / 2GiB\n"pat-cache"\t300MiB / 1GiB\n'

    modules = {"mcp": mcp, "tuning": tuning, "codex_sessions": codex_sessions,
               "codex_accounts": SimpleNamespace(home_aliases=lambda: {pat_home: "pat"}),
               "containers": SimpleNamespace(read=lambda **kw: containers.read(runner, docker="/opt/example/docker",
                                                                               **kw))}
    home = Path(tempfile.mkdtemp(prefix="w7-join-"))
    published: list[Any] = []
    worker = app_mod.BackgroundWorker(publish=published.append, sources=(), capacity=monitor,
                                      snapshot=app_mod.UiSnapshot(settings=settings))
    worker._apps_table, worker._apps_reader, worker._queue_reader = table, (lambda: ()), (lambda: None)
    worker._wave7_loader = modules.get
    saved = (tuning.WIDGET_HOME, tuning._DEFAULT)
    tuning.WIDGET_HOME, tuning._DEFAULT = home, None  # type: ignore[misc]
    try:
        with _logged() as lines:
            worker._run_capacity_job(force=True)
            worker._handle_command((app_mod._CMD_CONTAINERS_READ, None))
        snap = worker._snapshot
    finally:
        tuning.WIDGET_HOME, tuning._DEFAULT = saved  # type: ignore[misc]
        worker.stop(timeout=2.0)
    assert not [line for line in lines if "failed" in line], lines
    assert isinstance(snap.mcp, mcp.McpCost) and snap.mcp.sessions == 2, snap.mcp
    assert snap.mcp.sentence.startswith("MCP servers: ") and [k.label for k in snap.mcp.kinds], snap.mcp
    assert all("server.mjs" in k.label for k in snap.mcp.kinds), [k.label for k in snap.mcp.kinds]
    assert isinstance(snap.tuning, tuning.TuningReport) and (home / "tuning.json").exists(), snap.tuning
    codex = next(v for v in snap.vendors if v.key == "codex")
    assert [(r.thread, r.account, r.place) for r in codex.rows] == [(thread[:13], "pat", "orbit-7c")], codex.rows
    assert isinstance(snap.containers, containers.ContainerRead) and snap.containers.ok, snap.containers
    assert [r[0] for r in snap.containers.rows] == ["orbit-db", "pat-cache"], snap.containers.rows
    # The same snapshot through every tab and every JSON writer.
    with base._belkins_sandbox():
        blocks = belkins_theme.every_tab(belkins_theme.build(snap, _time.time(), themes.ThemeActions()))
    assert any(b.key == "mac-mem-mcp" for b in blocks) and any(b.key == "belkins-mac-vendor-0" for b in blocks)
    import json

    for doc in (control.to_json(snap.control), vendors.to_json(snap.vendors), mcp.to_json(snap.mcp)):
        json.dumps(doc)


# ---------------------------------------------------------------------------
# 5-7: the two new commands
# ---------------------------------------------------------------------------


def test_the_containers_are_read_only_when_asked_and_never_while_critical() -> None:
    """A read runs the container tool's command line, so it happens only when the person opens the
    page, at most once a minute, never while memory is critical (a process start is the last
    thing a full Mac needs), and only for the command with no payload. The VM's size from the
    Capacity reading goes with it, and a read that raised publishes ``None`` (SPEC-CAPACITY 19.3)."""
    calls: list[dict[str, Any]] = []
    answers: list[Any] = []

    def read(runner: Any = None, *, vm_bytes: Any = None, timeout: float = 4.0, now: Any = None) -> Any:
        calls.append({"vm_bytes": vm_bytes})
        answer = answers.pop(0) if answers else SimpleNamespace(ok=True, rows=())
        if isinstance(answer, BaseException):
            raise answer
        return answer

    vm = capacity.ToolGroup(key="container_vm", label="VM", footprint=4 * base.GIB, procs=1, cpu_pct=0.0,
                            products=("Docker Desktop",))
    cap = replace(base._cap(), tools=tuple(base._cap().tools) + (vm,))
    worker, published, clock = _worker(cap, {"containers": SimpleNamespace(read=read)})
    try:
        worker._run_capacity_job()
        count = len(published)
        assert calls == [], "a Capacity pass read the containers"
        with _logged() as lines:
            for bad in ((), "", 0, False, ("x",), {"now": 1}):
                worker._handle_command((app_mod._CMD_CONTAINERS_READ, bad))
        assert calls == [] and len(lines) == 6 and all("malformed" in line for line in lines), lines
        worker._handle_command((app_mod._CMD_CONTAINERS_READ, None))
        assert len(calls) == 1 and len(published) == count + 1 and published[-1].containers is not None
        assert calls[0]["vm_bytes"] == 4 * base.GIB, calls
        clock.at += 59.0
        worker._handle_command((app_mod._CMD_CONTAINERS_READ, None))
        assert len(calls) == 1, "two reads inside a minute"
        clock.at += 2.0
        answers.append(RuntimeError("container orbit-db"))
        with _logged() as lines:
            worker._handle_command((app_mod._CMD_CONTAINERS_READ, None))
        assert len(calls) == 2 and published[-1].containers is None, "a failed read kept an old one"
        assert lines == ["containers read failed: RuntimeError"], lines
        clock.at += 61.0
        worker._snapshot = replace(worker._snapshot, capacity=replace(cap, state=capacity.STATE_CRITICAL))
        worker._handle_command((app_mod._CMD_CONTAINERS_READ, None))
        assert len(calls) == 2, "the containers were read while memory was critical"
        # Two container products in the VM group (Y9 of the wave 7 fix round): the figure holds
        # both VMs, one daemon's containers are compared with it, so no figure goes and no
        # advice is made. Only containers.vm_bytes_for says what one product's VM holds.
        two = replace(vm, products=("Docker Desktop", "OrbStack"))
        worker._snapshot = replace(worker._snapshot, capacity=replace(cap, tools=tuple(base._cap().tools) + (two,)))
        clock.at += 61.0
        worker._handle_command((app_mod._CMD_CONTAINERS_READ, None))
        assert len(calls) == 3 and calls[-1]["vm_bytes"] is None, calls
    finally:
        worker.stop(timeout=2.0)


def test_app_open_opens_only_an_offered_running_app_through_the_seam() -> None:
    """``Open`` on the container row opens the container app by its bundle id, through the opener
    Restart uses. Only an app a published offer names, only while it is running when listed
    again, and only for a payload that is one bundle id; under the test switch with no seam,
    nothing opens."""
    from cc_usage_widget import apps

    opened: list[str] = []
    worker, _published, _clock = _worker(base._cap(), {})
    offer = SimpleNamespace(bundle_id="com.example.vm", pid=4242, title="VM", key="container_vm")
    # An editor offered for Quit only: its offer is published, but Open is drawn on the container
    # VM's row alone, so its bundle id is no app to open (Y2 of the wave 7 fix round).
    editor = SimpleNamespace(bundle_id="com.example.editor", pid=4444, title="Editor", key="app:Editor",
                             can_quit=True, can_restart=False)
    worker._snapshot = replace(worker._snapshot, apps=(editor, offer))
    # All three are running; the VM and the editor are offered.
    running = tuple(apps.RunningApp(bundle_id=bundle, name=bundle.rsplit(".", 1)[-1], pid=pid, launched_at=5.0,
                                    bundle_path=f"/Applications/{pid}.app")
                    for bundle, pid in (("com.example.vm", 4242), ("com.example.other", 4343),
                                        ("com.example.editor", 4444)))
    worker._apps_reader = lambda: running
    try:
        with _logged() as lines:
            worker._handle_command((app_mod._CMD_APP_OPEN, "com.example.vm"))
        assert opened == [] and lines == ["app open: nothing opened (test switch)"], lines
        worker._apps_opener = lambda bundle: opened.append(bundle) or True
        with _logged() as lines:
            for bad in (None, ("com.example.vm", 4242, 5.0), "/Applications/VM.app", "", 7):
                worker._handle_command((app_mod._CMD_APP_OPEN, bad))
        assert opened == [], "a malformed payload opened something"
        assert lines == ["apps: ignored a malformed app_open command"] * 5, lines
        with _logged() as lines:
            worker._handle_command((app_mod._CMD_APP_OPEN, "com.example.other"))
            worker._handle_command((app_mod._CMD_APP_OPEN, "com.example.editor"))
        assert opened == [], "an app with no Open entry was opened"
        assert lines == ["app open: refused (not the container app)"] * 2, lines
        worker._handle_command((app_mod._CMD_APP_OPEN, "com.example.vm"))
        assert opened == ["com.example.vm"], opened
        # The container app just quit: the listing read right before the open does not hold it.
        worker._apps_reader = lambda: running[1:]
        with _logged() as lines:
            worker._handle_command((app_mod._CMD_APP_OPEN, "com.example.vm"))
        assert opened == ["com.example.vm"], "an app that is not running now was opened"
        assert lines == ["app open: refused (not running now)"], lines
    finally:
        worker.stop(timeout=2.0)


def test_the_two_new_theme_actions_reach_the_worker() -> None:
    """The view lane calls ``ThemeActions.containers_read()`` and ``app_open(offer)``; the app turns
    them into the two worker commands, and the offer becomes its bundle id alone."""
    assert themes.ThemeActions().containers_read() is None and themes.ThemeActions().app_open(None) is None
    app = app_mod.CCUsageWidgetApp()
    sent: list[tuple[str, Any]] = []
    app._worker.submit = lambda name, payload=None: sent.append((name, payload))  # type: ignore[assignment]
    app._after_menu = lambda work: work()  # type: ignore[assignment]
    try:
        acts = app._theme_actions(app.snapshot())
        acts.containers_read()
        acts.app_open(SimpleNamespace(bundle_id="com.example.vm", pid=7))
        acts.app_open(SimpleNamespace(bundle_id="/Applications/VM.app"))
        assert sent == [(app_mod._CMD_CONTAINERS_READ, None), (app_mod._CMD_APP_OPEN, "com.example.vm")], sent
    finally:
        app._worker.stop(timeout=2.0)


# ---------------------------------------------------------------------------
# 8: names that are paths
# ---------------------------------------------------------------------------


def test_a_path_like_session_name_reaches_no_row_tooltip_sentence_or_json() -> None:
    """A session's name comes from Claude Code and can be a folder path. ``control.safe_name`` gives
    the place instead for a name with a slash or a backslash or one starting with ``~``, and every
    reader takes the name through it: the row, its tooltip, the room's JSON, the needs-you
    sentence, its tooltip and its JSON (SPEC-CAPACITY 19.6). Any other name is kept as written."""
    assert control.safe_name("/work/orbit/secret", "orbit") == "orbit"
    assert control.safe_name("~/orbit", "orbit") == "orbit"
    assert control.safe_name("C:\\work\\orbit", "orbit") == "orbit"
    assert control.safe_name("  ~pat", "orbit") == "orbit"
    assert control.safe_name("", "orbit") == "orbit" and control.safe_name(None, "orbit") == "orbit"
    assert control.safe_name("fix the login · v2", "orbit") == "fix the login · v2"
    assert control.safe_name("pat's  task ~ draft", "orbit") == "pat's  task ~ draft"

    secret = "/Users/pat/work/orbit-secret"
    row = SimpleNamespace(pid=501, session_id="sid-1", name=secret, cwd="/work/orbit-7c", status="waiting",
                          status_since=NOW - 600.0, slot=1, entrypoint="cli", proc_start=NOW - 900.0)
    room = control.build((row,), None, None, None, account_of=lambda slot: "pat", now=NOW, settings={})
    line = room.sessions[0]
    assert line.name == line.place == "orbit-7c", line
    forged = replace(line, name=secret)
    surfaces = [control.row_tip(forged, at=NOW), " ".join(control.row_cells(forged, at=NOW)),
                repr(control.to_json(replace(room, sessions=(forged,))))]
    built = needs.build(SimpleNamespace(sessions=(forged,)), (), (), now=NOW)
    surfaces += [built.sentence, repr(needs.to_json(built))] + [str(item.tip) for item in built.items]
    assert built.items, "the waiting session should need the person"
    for text in surfaces:
        assert "pat/work" not in text and "orbit-secret" not in text, text
    kept = replace(line, name="fix the login · v2")
    assert control.row_tip(kept, at=NOW).splitlines()[0] == "fix the login · v2"


CANARY = "/synthetic"
PATH_NAME = "/synthetic/private_folder/x"


def _path_named_room() -> Any:
    """A session named like a path and its copy (the same name, its parent the first), through
    the real join (``control.build``), the copy's parent resolved by session id."""
    parent = SimpleNamespace(pid=501, session_id="sid-parent", name=PATH_NAME, cwd="/work/orbit-7c",
                             status="waiting", status_since=NOW - 600.0, slot=1, entrypoint="cli",
                             proc_start=NOW - 900.0, parent_session_id="")
    child = SimpleNamespace(pid=502, session_id="sid-child", name=PATH_NAME, cwd="/work/orbit-7d", status="idle",
                            status_since=NOW - 7200.0, slot=1, entrypoint="cli", proc_start=NOW - 800.0,
                            parent_session_id="sid-parent")
    return (parent, child), control.build((parent, child), None, None, None, account_of=lambda slot: "pat",
                                          now=NOW, settings={})


def test_a_session_named_like_a_path_and_its_copy_reach_no_surface() -> None:
    """A second reader of wave 6 passed a name that is a path through the join and the JSON:
    the copy's parent carried the whole path. Every route, end to end: the row cells, the
    tooltip, the facts, the room's JSON (name and parent), needs-you's items and JSON, the Open
    folder log lines and menu notes on success and on each refusal, the End sheet and its log
    line, and the notifications built from the fleet rows the worker keeps (SPEC-CAPACITY 19.6)."""
    from cc_usage_widget import fleet, notify

    rows, room = _path_named_room()
    lines = tuple(room.sessions)
    assert len(lines) == 2 and {line.place for line in lines} == {"orbit-7c", "orbit-7d"}, lines
    copy = next(line for line in lines if line.session_id == "sid-child")
    assert copy.parent == "orbit-7c", "the copy's parent is not the parent's place"
    surfaces: list[str] = [repr(control.to_json(room))]
    for line in lines:
        surfaces += [" ".join(control.row_cells(line, at=NOW)), control.row_tip(line, at=NOW),
                     repr(control.session_facts(line, at=NOW)), " ".join(themes.session_end_sheet(line, at=NOW))]
        # A line made elsewhere with the raw name still shows no path on the readers here.
        forged = replace(line, name=PATH_NAME, parent=PATH_NAME if line.parent else "")
        surfaces += [" ".join(control.row_cells(forged, at=NOW)), control.row_tip(forged, at=NOW),
                     repr(control.session_facts(forged, at=NOW)), " ".join(themes.session_end_sheet(forged, at=NOW)),
                     repr(control.to_json(replace(room, sessions=(forged,))))]
    built = needs.build(room, (), (), now=NOW)
    assert built.items, "the waiting session should need the person"
    surfaces += [built.sentence, repr(needs.to_json(built))] + [repr(item) for item in built.items]

    # Open folder: success and each refusal, the log and the menu's note.
    worker, _published, _clock = _worker(base._cap(), {})
    asks: list[Any] = []
    worker._snapshot = replace(worker._snapshot, control=room)
    worker._ask_desktop = lambda kind, payload: asks.append(payload)  # type: ignore[assignment]
    target = next(line for line in lines if line.session_id == "sid-parent")
    def _with(row: Any, **kw: Any) -> Any:
        return SimpleNamespace(**{**vars(row), **kw})

    fresh = _with(rows[0], proc_start=target.start_us / 1_000_000.0)
    readers: list[Any] = [lambda: [fresh], lambda: (_ for _ in ()).throw(OSError(PATH_NAME)), lambda: [],
                          lambda: [_with(fresh, session_id="sid-other")], lambda: [_with(fresh, cwd="")]]
    try:
        with _logged() as logged:
            forged_room = replace(room, sessions=tuple(replace(line, name=PATH_NAME) for line in lines))
            for drawn in (room, forged_room):  # the room's own rows, and rows made elsewhere
                worker._snapshot = replace(worker._snapshot, control=drawn)
                for reader in readers:
                    worker._session_folder_reader = reader
                    worker._session_open_folder(target.pid, target.start_us, "sid-parent")
                    surfaces += list(worker._snapshot.wiring_errors)
            # End: refused (the registry no longer lists it), told in the menu; the sheet is above.
            worker._session_end_reader = lambda: ((), None)
            worker._session_end_killer = lambda *a: asks.append(("killed", a))
            for drawn in (room, forged_room):
                worker._snapshot = replace(worker._snapshot, control=drawn)
                worker._session_end(target.pid, target.start_us)
                surfaces += list(worker._snapshot.wiring_errors)
        assert len(asks) == 2 and [a[1] for a in asks] == ["orbit-7c", "orbit-7c"], asks
        built_f = needs.build(forged_room, (), (), now=NOW)
        assert built_f.items
        surfaces += [built_f.sentence, repr(needs.to_json(built_f))] + [repr(item) for item in built_f.items]
        assert any("showing the folder of session orbit-7c" in line for line in logged), logged
        surfaces += logged
    finally:
        worker.stop(timeout=2.0)
    app = app_mod.CCUsageWidgetApp()
    try:
        app._confirm_cb = lambda *a: False  # type: ignore[assignment]
        with _logged() as logged:
            app._on_session_end(target)
        surfaces += logged
    finally:
        app._worker.stop(timeout=2.0)

    # Notifications read the fleet rows the worker keeps: a pinned session on a hot slot.
    fleet_rows = (fleet.SessionRow(pid=11, cwd="/work/orbit-7c", name=PATH_NAME, slot=3, pinned=True),)
    real_collect = fleet.collect
    fleet.collect = lambda **_k: fleet.FleetSnapshot(sessions=fleet_rows)  # type: ignore[assignment]
    worker, _published, _clock = _worker(base._cap(), {})
    try:
        kept = worker._collect_fleet((), None).sessions
    finally:
        fleet.collect = real_collect  # type: ignore[assignment]
        worker.stop(timeout=2.0)
    assert [s.name for s in kept] == ["orbit-7c"], kept
    import test_ownership_phase2 as own

    hot = own._row(3, "team", five_hour_pct=20.0, seven_day_pct=90.0)
    events = [e for e in notify.detect(None, SimpleNamespace(accounts=(hot,), sessions=kept), threshold=95.0)
              if e.kind == "pinned-threshold"]
    assert events and "orbit-7c" in events[0].message, events
    surfaces += [f"{e.title} {e.subtitle} {e.message}" for e in events]

    leaks = [text for text in surfaces if CANARY in str(text)]
    assert not leaks, leaks


# ---------------------------------------------------------------------------
# 9-10: bookkeeping
# ---------------------------------------------------------------------------


def test_the_failure_memories_keep_at_most_256_entries() -> None:
    """A failure message can carry a changing figure, so each is a new key: a panel up for weeks
    must not keep them all. Both memories hold 256, and drop the OLDEST, so a failure that keeps
    recurring is still muted while one from long ago is forgotten (SPEC-CAPACITY 19.5)."""
    app_mod._forget_failures()
    with _logged():
        for i in range(257):
            app_mod._describe(ValueError(f"figure {i}"), "w7-bound")
    keys = [key for key in app_mod._SEEN_FAILURES if key[0] == "w7-bound"]
    assert len(app_mod._SEEN_FAILURES) == 256 and len(keys) == 256, len(app_mod._SEEN_FAILURES)
    assert ("w7-bound", "ValueError", "figure 0") not in app_mod._SEEN_FAILURES
    assert ("w7-bound", "ValueError", "figure 256") in app_mod._SEEN_FAILURES
    app_mod._forget_failures("w7-bound")

    card_base._DRAW_ERRORS.clear()
    real, sys.stderr = sys.stderr, io.StringIO()
    try:
        for i in range(257):
            card_base._log_once(f"draw:row-{i}:ValueError", "x")
    finally:
        sys.stderr = real
    assert len(card_base._DRAW_ERRORS) == 256, len(card_base._DRAW_ERRORS)
    assert "draw:row-0:ValueError" not in card_base._DRAW_ERRORS and "draw:row-256:ValueError" in card_base._DRAW_ERRORS
    card_base._DRAW_ERRORS.clear()


class _Window:
    def respondsToSelector_(self, _sel: str) -> bool:
        return True

    def windowNumber(self) -> int:
        return 77


class _Item:
    def __init__(self) -> None:
        self.reads = 0

    def respondsToSelector_(self, _sel: str) -> bool:
        return True

    def button(self) -> Any:
        self.reads += 1
        return SimpleNamespace(respondsToSelector_=lambda _s: True, window=lambda: _Window())


def test_the_title_fit_gate_measures_once_in_two_seconds_on_every_path() -> None:
    """The gate exists so the status item is measured at most once in 2 s. On the icon-only path
    (and the compact path in its settling window) the check returned before stamping the gate,
    so every repaint tick measured again. Two ticks under 2 s apart: one measure, on each path."""
    app = app_mod.CCUsageWidgetApp()
    item = _Item()
    counts = {"others": 0}
    real_mono, real_others, real_hidden = app_mod.time.monotonic, menubar.onscreen_other_count, menubar.own_window_hidden
    clock = [5000.0]
    try:
        app._nsapp = SimpleNamespace(nsstatusitem=item)
        app.rebuild_menu = lambda *_a, **_k: None  # type: ignore[assignment]
        app_mod.time.monotonic = lambda: clock[0]

        def others(_wn: Any = None, win: Any = None) -> int:
            counts["others"] += 1
            return 9

        menubar.onscreen_other_count = others  # type: ignore[assignment]
        menubar.own_window_hidden = lambda _wn, win=None: True  # type: ignore[assignment]
        for path in ("icon_only", "compact"):
            item.reads, counts["others"] = 0, 0
            app._title_fit_checked_at = 0.0
            app._auto_icon_only = path == "icon_only"
            app._auto_compact = path == "compact"
            app._compact_trigger_others = 3
            app._compact_trigger_title_len = 0
            app._auto_compact_since = clock[0] - (100.0 if path == "icon_only" else 5.0)
            app._check_title_fits()
            clock[0] += 1.5
            app._check_title_fits()
            assert item.reads == 1, (path, item.reads)
            assert counts["others"] == (1 if path == "icon_only" else 0), (path, counts)
            clock[0] += 3.0
            app._check_title_fits()
            assert item.reads == 2, f"{path}: the gate stayed shut past 2 s"
            clock[0] += 100.0
    finally:
        app_mod.time.monotonic = real_mono
        menubar.onscreen_other_count = real_others  # type: ignore[assignment]
        menubar.own_window_hidden = real_hidden  # type: ignore[assignment]
        app._worker.stop(timeout=2.0)


# ---------------------------------------------------------------------------
# 11-12: build only the shown tab
# ---------------------------------------------------------------------------


def _rich() -> Any:
    import test_ui_excellence as uix

    snap = uix._rich_snapshot(hub_view="luxury", with_update=False, with_agy=True)
    return replace(snap, settings={**snap.settings, "menu_theme": "belkins"})


@contextmanager
def _tab(tab_id: str) -> Iterator[None]:
    before = belkins_theme.get_active_tab()
    belkins_theme.set_active_tab(tab_id)
    try:
        yield
    finally:
        belkins_theme.set_active_tab(before)


def test_only_the_shown_tab_is_built_and_another_is_built_once_when_shown() -> None:
    """A rebuild of the whole menu happens on every publish; building all eight tabs to show one
    cost most of it (SPEC-CAPACITY 19.5). The shown tab is built now, each other one stays an
    anchor until it is shown, and then is built once. The bar's Mac count comes from the
    snapshot, so it is drawn while the Mac tab is not built."""
    snap = _rich()
    made: dict[str, int] = {"mac": 0, "config": 0}
    real_mac, real_cfg = belkins_theme._mac_tab_blocks, belkins_theme._config_card

    def mac(*a: Any, **k: Any) -> Any:
        made["mac"] += 1
        return real_mac(*a, **k)

    def cfg(*a: Any, **k: Any) -> Any:
        made["config"] += 1
        return real_cfg(*a, **k)

    belkins_theme._mac_tab_blocks, belkins_theme._config_card = mac, cfg  # type: ignore[assignment]
    try:
        with _tab("party"):
            blocks = belkins_theme.build(snap, NOW, themes.ThemeActions())
            raw = list.__iter__(blocks)
            anchors = [b for b in raw if hasattr(b, "lazy_tab")]
            assert made == {"mac": 0, "config": 0}, made
            assert sorted(a.lazy_tab for a in anchors) == sorted(
                ["mac", "claude", "codex", "antigravity", "dex", "shop", "config"]), anchors
            assert all(a.height == 0.0 and not a.is_visible() for a in anchors)
            shown = [b.key for b in blocks]
            assert any(k.startswith("belkins-hub") for k in shown) and "belkins-tab-bar" in shown
        with _tab("mac"):
            assert any(b.tab == "mac" for b in blocks) and made["mac"] == 1
            assert any(b.tab == "mac" for b in blocks) and made["mac"] == 1, "a shown tab was built twice"
        assert made["config"] == 0, "a tab never shown was built"
    finally:
        belkins_theme._mac_tab_blocks, belkins_theme._config_card = real_mac, real_cfg  # type: ignore[assignment]


def _shown_keys(menu: Any) -> list[tuple[str, float]]:
    out = []
    for native in menu.itemArray():
        view = native.view()
        block = getattr(view, "block", None)
        if block is not None and not native.isHidden():
            out.append((block.key, block.height))
    return out


def test_a_tab_switched_to_in_an_open_menu_draws_what_it_drew_before() -> None:
    """In the open menu a tab click only shows and hides items. With the other tabs left unbuilt,
    the click must bring the tab's items in: for every tab, the items shown after the switch are
    those, in order and height, that a build made with that tab shown draws (the old full build
    drew the same blocks, and showed them by the same switch)."""
    if not card_base.available():
        print("note: AppKit is not available; the open-menu path is not exercised")
        return
    from AppKit import NSMenu

    snap = _rich()
    for tab_id, _label in belkins_theme.ALL_TABS:
        with _tab(tab_id):
            expected = [(b.key, b.height) for b in belkins_theme.build(snap, NOW, themes.ThemeActions())
                        if b.is_visible is None or b.is_visible()]
        with _tab("party" if tab_id != "party" else "mac"):
            blocks = themes.build_blocks("belkins", snap, NOW, themes.ThemeActions())
            items = card_base.menu_items_for(blocks)
            menu = NSMenu.alloc().init()
            for item in items:
                menu.addItem_(item._menuitem)
            belkins_theme.set_active_tab(tab_id)
            card_base._sync_menu_visibility(menu)
            got = _shown_keys(menu)
            app_mod._retire_natives(app_mod._menu_natives(items))
        assert got == expected and expected, (tab_id, got[:4], expected[:4])


# ---------------------------------------------------------------------------
# 13-15: the containers of the Memory page in an open menu (SPEC-CAPACITY 19.3, the join)
# ---------------------------------------------------------------------------


def _mem_menu(snap: Any, actions: Any) -> tuple[Any, list[Any], Any]:
    """An offscreen ``NSMenu`` made as a rebuild makes it, on the Mac tab's Memory page: the menu,
    its items, and the container row's native item."""
    from AppKit import NSMenu

    blocks = themes.build_blocks("belkins", snap, NOW, actions)
    items = card_base.menu_items_for(blocks)
    app_mod._attach_block_submenus(blocks, items)
    menu = NSMenu.alloc().init()
    for item in items:
        menu.addItem_(item._menuitem)
    vm = [n for n in menu.itemArray() if callable(getattr(getattr(n.view(), "block", None), "live_rows", None))]
    assert len(vm) == 1, "exactly the container row carries live rows"
    return menu, items, vm[0]


def _titles(sub: Any) -> list[str]:
    return [str(n.title()).strip() for n in sub.itemArray()]


def _menu_state(menu: Any, skip: Any) -> list[tuple[Any, ...]]:
    out = []
    for n in menu.itemArray():
        if n is skip:
            continue
        sub = n.submenu()
        out.append((id(n), str(n.title()), bool(n.isHidden()), id(sub) if sub is not None else None,
                    tuple(_titles(sub)) if sub is not None else ()))
    return out


def test_a_read_that_ends_while_the_menu_is_open_fills_the_same_submenu() -> None:
    """While the menu is open nothing is rebuilt, so the read the opening asked for (about 2 s
    later) was seen only at the next opening. A publish that comes while the menu tracks makes
    the container row's rows again from the newest snapshot and replaces the items of the SAME
    submenu in place, touching no other item; a ``live_rows`` that raises changes nothing."""
    if not card_base.available():
        print("note: AppKit is not available; the open-menu path is not exercised")
        return
    import test_wave7_view as wv

    with base._belkins_sandbox():
        try:
            belkins_theme.set_mac_page("memory")
            belkins_theme.set_active_tab("mac")
            acts = wv._Rec().actions()
            menu, items, vm = _mem_menu(wv._mem_snap(), acts)
            sub = vm.submenu()
            assert _titles(sub)[0] == "Containers not read yet", _titles(sub)
            before = _menu_state(menu, vm)
            newest = wv._mem_snap(containers=wv.READ)
            assert app_mod._live_fill_submenus(menu, newest) == 1
            assert vm.submenu() is sub, "the open submenu was replaced, not filled"
            got = _titles(sub)
            assert got[0].startswith("orbit-db") and got[-2:] == [f"read {themes.wt_clock(NOW)}",
                                                                   "Open Container VM"], got
            assert _menu_state(menu, vm) == before, "the live fill touched another item"
            # The same rows again: nothing is replaced.
            assert app_mod._live_fill_submenus(menu, newest) == 0 and _titles(sub) == got
            # A live_rows that raises: the submenu stays, one line by type.
            block = vm.view().block
            real = block.live_rows
            block.live_rows = lambda _s: (_ for _ in ()).throw(RuntimeError("/work/orbit"))
            app_mod._LIVE_ROWS_FAILED.clear()
            with _logged() as lines:
                for _publish in range(3):  # the fill runs at every publish while the menu is open
                    assert app_mod._live_fill_submenus(menu, wv._mem_snap(containers=wv.FAILED)) == 0
            assert _titles(sub) == got and lines == ["live submenu rows failed: RuntimeError"], lines
            block.live_rows = real
            app_mod._retire_natives(app_mod._menu_natives(items))
        finally:
            belkins_theme.set_mac_page("overview")


def test_a_publish_while_the_menu_tracks_runs_the_live_fill() -> None:
    """The branch of the main-thread repaint that only re-queued the rebuild while the menu
    tracks now also fills the open menu's live submenus, from the newest snapshot."""
    if not card_base.available():
        print("note: AppKit is not available; the run loop is not exercised")
        return
    from Foundation import NSDate, NSRunLoop

    app = app_mod.CCUsageWidgetApp()
    seen: list[tuple[Any, Any]] = []
    marker = object()
    real = app_mod._live_fill_submenus
    app_mod._live_fill_submenus = lambda menu, snap: seen.append((menu, snap)) or 0  # type: ignore[assignment]
    try:
        app._running = True
        app._is_menu_tracking = lambda: True  # type: ignore[assignment]
        app._status_nsmenu = lambda: marker  # type: ignore[assignment]
        app._schedule_main_repaint()
        NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.3))
        assert seen and all(m is marker and s is app.snapshot() for m, s in seen), seen
    finally:
        app._running = False
        app_mod._live_fill_submenus = real  # type: ignore[assignment]
        app._worker.stop(timeout=2.0)


def test_the_menu_delegate_is_set_once_and_counts_an_opening() -> None:
    """The page stays on Memory between openings, so an opening of the menu is an opening of the
    page: the status menu gets a delegate once, kept on the app, only when it has none, and its
    ``menuWillOpen_`` reaches ``themes.menu_opened`` for the theme shown; a failure there is one
    line by type and never reaches AppKit."""
    if not card_base.available():
        print("note: AppKit is not available; the delegate is not exercised")
        return
    import test_wave7_view as wv

    app = app_mod.CCUsageWidgetApp()
    try:
        app.rebuild_menu(_rich())
        menu = app._status_nsmenu()
        delegate = menu.delegate()
        assert delegate is not None and delegate is app._menu_delegate, "the rebuild set no delegate"
        app.rebuild_menu(_rich())
        assert menu.delegate() is delegate, "a second rebuild made another delegate"
        rec = wv._Rec()
        with base._belkins_sandbox():
            try:
                belkins_theme.set_mac_page("memory")
                belkins_theme.set_active_tab("mac")
                belkins_theme.build(wv._mem_snap(containers=wv.READ), NOW, rec.actions())
                rec.reads = 0  # the tab shown with the page chosen was an opening of its own
                app._menu_layout_shown = "belkins"
                delegate.menuWillOpen_(menu)
                assert rec.reads == 1, rec.reads
                belkins_theme.set_mac_page("overview")
                delegate.menuWillOpen_(menu)
                assert rec.reads == 1, "an opening on the overview asked for a read"
                real = belkins_theme.menu_opened
                belkins_theme.menu_opened = lambda: (_ for _ in ()).throw(RuntimeError("/work/orbit"))
                try:
                    with _logged() as lines:
                        delegate.menuWillOpen_(menu)
                finally:
                    belkins_theme.menu_opened = real
                assert lines == ["menu open hook failed: RuntimeError"], lines
            finally:
                belkins_theme.set_mac_page("overview")
    finally:
        app._worker.stop(timeout=2.0)
    # A menu that already has a delegate keeps it.
    from AppKit import NSMenu

    other = app_mod.CCUsageWidgetApp()
    try:
        theirs = app_mod._menu_delegate_class().alloc().init()
        nsmenu = NSMenu.alloc().init()
        nsmenu.setDelegate_(theirs)
        other._status_nsmenu = lambda: nsmenu  # type: ignore[assignment]
        other.__dict__.pop("_menu_delegate", None)  # the app's own first rebuild set one on its menu
        other._install_menu_delegate()
        assert nsmenu.delegate() is theirs and other.__dict__.get("_menu_delegate") is None
    finally:
        other._worker.stop(timeout=2.0)


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


def _tests() -> list[tuple[str, Any]]:
    items = [(name, obj) for name, obj in globals().items() if name.startswith("test_") and callable(obj)]
    return sorted(items, key=lambda pair: pair[1].__code__.co_firstlineno)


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
        print(f"ERROR: {len(orphans)} test(s) never collected: " + ", ".join(orphans))
    return 1 if (failures or orphans) else 0


if __name__ == "__main__":
    raise SystemExit(main())
