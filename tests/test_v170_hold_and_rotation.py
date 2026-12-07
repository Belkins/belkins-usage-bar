"""v1.7.0 engine fixes: the usage-API 429 hold, its wake-ups, and the Codex
live-session guard.

Covers:
  1. ``accounts.py`` active-stale follower hold:
     - the hold ends two hours after the active account's reading first went
       429-blind below its switch line (logged once), the time is kept across
       a limit-hit bypass tick and forgotten on recovery or on another active
       account; the engine's own stale-reading failover resumes after it;
     - which readings count as 429-blind (error text, the 300 s age line, an
       adopted reading), which count as over the switch line (5h, 7d,
       rejected), the fleet fallback's dialog-off count, the post-tick reset,
       the policy raise while holding and the bypass policy;
     - an alias holding an address never reaches the hold's log lines;
     - the two hand-copied claude-swap constants, when claude-swap imports.
  2. ``app.py`` worker: a session that stays rate-limited wakes the switch
     again every 300 s while the hold applies, and never without it; a stop
     written before the panel saw the active account become active does not count
     against it, whoever moved the login (the job, the engine's own tick, a
     manual switch), and after a restart it wakes once and is not repeated.
  3. ``codex_accounts.py`` live-session guard: the active seat's alias is
     compared raw or trimmed, the trimmed form alone reaches the decision; the
     review's surviving Codex rotation cases (settings, idle sessions, home
     paths, the worker-thread probe, disabled and 401 seats, the threshold).

Run directly::

    CC_USAGE_WIDGET_NO_REVEAL=1 ~/.local/share/uv/tools/claude-swap/bin/python tests/test_v170_hold_and_rotation.py
"""

from __future__ import annotations

import contextlib
import dataclasses
import datetime as dt
import logging
import os
import sys
import tempfile
import threading
import traceback
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")

from cc_usage_widget import accounts as accounts_mod  # noqa: E402
from cc_usage_widget import app as app_mod  # noqa: E402
from cc_usage_widget import codex_accounts as cx_mod  # noqa: E402
from cc_usage_widget import fleet as fleet_mod  # noqa: E402
from cc_usage_widget.contracts import SETTINGS_DEFAULTS, normalize_settings  # noqa: E402

import test_fable_ui_alerts as fua  # noqa: E402
import test_track1_seamless_rotation as t1  # noqa: E402

T0 = t1.BASE_NOW


class _NeedsClaudeSwap(Exception):
    """A test that cannot run without the optional dependency.

    Never swallowed: the runner prints one ``skip`` line per test and the
    summary counts them, so a machine that has quietly lost claude-swap reads
    as ``N passed, 1 skipped`` and never as ``N+1 passed``.
    """


# ---------------------------------------------------------------------------
# Hold harness: a pure-Python engine double that records each tick's policy
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class _Policy:
    threshold: float = 85.0
    weekly_threshold: float | None = 88.0
    interval_seconds: float = 30.0
    cooldown_seconds: float = 120.0
    hysteresis_pct: float = 10.0
    unhealthy_ticks: int = 3
    model: str | None = "all"


def _usage(fh: float = 20.0, sd: float = 76.0, fable: float = 83.0) -> dict[str, Any]:
    return {
        "five_hour": {"pct": fh},
        "seven_day": {"pct": sd},
        "scoped": [{"name": "Fable", "pct": fable}],
    }


class _Entry:
    def __init__(
        self,
        *,
        last_good: Any = None,
        age_s: Any = 450.0,
        last_error: str | None = "http-429",
        sentinel: str | None = None,
        held: bool = False,
    ) -> None:
        self.last_good = _usage() if last_good is None else last_good
        self.age_s = age_s
        self.last_error = last_error
        self.sentinel = sentinel
        self.trust_extended = True
        self._held = held

    def held(self, _now: float) -> bool:
        return self._held

    def decision_value(self) -> Any:
        return self.sentinel if self.sentinel is not None else self.last_good


def _clean_entry() -> _Entry:
    return _Entry(age_s=5.0, last_error=None)


class _Switcher:
    def __init__(self, entries: dict[str, Any]) -> None:
        self.active = "3"
        self.entries = entries

    def current_account_number(self) -> str:
        return self.active

    def usage_entries_by_account(self, *, fetch: set[str] = frozenset()) -> dict[str, Any]:
        return dict(self.entries)

    def account_policies(self) -> dict[str, Any]:
        return {}

    def switchable_account_numbers(self) -> list[str]:
        return ["3", "10"]


class _Engine:
    """Fails over after ``settings.unhealthy_ticks`` blind ticks, like the real one."""

    def __init__(self, sw: _Switcher, *, can_switch: bool = True, on_tick: Any = None) -> None:
        self.switcher = sw
        self.settings = _Policy()
        self._models = ("all",)
        self._unhealthy_ticks = 0
        self.on_event: Any = None
        self.can_switch = can_switch
        self.on_tick = on_tick
        self.policies: list[Any] = []

    def stop(self) -> None:
        pass

    def tick(self) -> Any:
        self.policies.append(self.settings)
        if callable(self.on_tick):
            self.on_tick(self)
        entry = self.switcher.entries[self.switcher.active]
        err = str(entry.last_error or "")
        blind = (
            entry.sentinel is None
            and (err == "http-429" or err.startswith("http-429,") or err.startswith("http-429 "))
            and (entry.age_s is None or entry.age_s > 300.0)
        )
        if not blind:
            return SimpleNamespace(name="NO_ACTION")
        self._unhealthy_ticks += 1
        if self._unhealthy_ticks < self.settings.unhealthy_ticks or not self.can_switch:
            return SimpleNamespace(name="NO_ACTION")
        prev = self.switcher.active
        self.switcher.active = "10" if prev == "3" else "3"
        ev = SimpleNamespace(
            kind="switch",
            dry_run=False,
            to_ref={"number": int(self.switcher.active), "email": "ana@example.test"},
            human=lambda: "Switched (active-stale)",
        )
        if callable(self.on_event):
            self.on_event(ev)
        return SimpleNamespace(name="SWITCHED")


@contextlib.contextmanager
def _no_registry() -> Iterator[None]:
    """An empty sessions folder: followers come from the fleet rows handed in."""
    with tempfile.TemporaryDirectory() as empty, t1._sessions_dir(Path(empty)):
        yield


def _hold(
    name: str,
    entries: dict[str, Any] | None = None,
    *,
    settings: dict[str, Any] | None = None,
    followers: int = 8,
    can_switch: bool = True,
    on_tick: Any = None,
    alias_3: str = "podol",
) -> SimpleNamespace:
    now_ref = [T0]
    sw = _Switcher(entries if entries is not None else {"3": _Entry(), "10": _clean_entry()})
    engine = _Engine(sw, can_switch=can_switch, on_tick=on_tick)
    logger = logging.getLogger(f"test.v170.{name}")
    logger.handlers.clear()
    logger.propagate = False
    handler = t1._ListLogHandler()
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    rows = (
        t1._claude_row(3, "podol", is_active=True),
        t1._claude_row(10, "ana", fh=10.0, sd=20.0, fable=15.0),
    )
    src = t1._attach_engine_source(
        engine,
        rows=rows,
        now_ref=now_ref,
        settings=normalize_settings({"belkins_thinking_guard": False, **(settings or {})}),
        logger=logger,
    )
    src._alias_by_slot = {3: alias_3, 10: "ana"}
    if followers:
        src.note_fleet_sessions(
            [fleet_mod.SessionRow(pid=5000 + i, cwd=f"/work/p{i}", pinned=False) for i in range(followers)]
        )
    return SimpleNamespace(src=src, sw=sw, engine=engine, now=now_ref, logs=handler.records)


def _tick(h: SimpleNamespace, at: float) -> Any:
    h.now[0] = at
    h.src._next_tick_at = 0.0
    return h.src.evaluate_autoswitch()


def _cap_logs(h: SimpleNamespace) -> list[str]:
    return [m for m in h.logs if "(cap)" in m]


# ---------------------------------------------------------------------------
# 1. The hold's time cap (E1) and the address rule of its log lines (E6)
# ---------------------------------------------------------------------------


def test_hold_cap_ends_hold_two_hours_after_blind_start_and_failover_resumes() -> None:
    """Why: with no cap, a 429 that never clears kept every session on an account
    whose frozen reading hid real exhaustion. Two hours is claude-swap's own
    ceiling for trusting a rate-limited reading."""
    h = _hold("cap")
    with _no_registry():
        assert _tick(h, T0) is None
        assert h.src.active_stale_held_followers() == 8
        assert h.engine.policies[-1].unhealthy_ticks >= 9999, "the hold raises the engine's line"
        for at in (T0 + 3600.0, T0 + 7199.0):
            assert _tick(h, at) is None
            assert h.src.active_stale_held_followers() == 8, at
            assert h.sw.active == "3"
        assert _cap_logs(h) == []

        # Exactly two hours after the reading first went blind: no hold, no bypass.
        assert _tick(h, T0 + 7200.0) is None
        assert h.src.active_stale_held_followers() == 0
        assert h.engine.policies[-1].unhealthy_ticks == 3, "the engine's own line is back"
        assert h.engine.policies[-1].cooldown_seconds == 120.0, "the cap is not a bypass"
        assert _cap_logs(h) == [
            "accounts: active-stale hold on podol ended after 120 min (cap); normal failover resumes"
        ], h.logs

        # The engine's own stale failover now builds up: third blind tick switches.
        assert _tick(h, T0 + 7235.0) is None
        assert h.src.active_stale_held_followers() == 0
        assert _tick(h, T0 + 7270.0) == "ana"
        assert h.sw.active == "10"
        assert len(_cap_logs(h)) == 1, "logged once per episode"


def test_hold_cap_clock_survives_bypass_and_restarts_on_recovery_or_other_account() -> None:
    """Why: a limit-hit wake that finds no landing must not restart the two hours,
    while a reading that recovered, or another account, is a new episode."""
    # a. A bypass tick that cannot switch keeps the start time.
    h = _hold("cap_bypass", can_switch=False)
    with _no_registry():
        _tick(h, T0)
        assert h.src.active_stale_held_followers() == 8
        h.src.notify_local_limit_hit("rate_limit")
        assert _tick(h, T0 + 3600.0) is None
        assert h.engine.policies[-1].unhealthy_ticks == 1, "the wake is a bypass tick"
        assert h.src.active_stale_held_followers() == 0
        _tick(h, T0 + 3635.0)
        assert h.src.active_stale_held_followers() == 8, "the hold comes back after the bypass"
        _tick(h, T0 + 7200.0)
        assert h.src.active_stale_held_followers() == 0, "two hours from the first blind tick"
        assert len(_cap_logs(h)) == 1

    # b. A recovered reading forgets the time; a new blind episode starts over.
    h = _hold("cap_recover")
    with _no_registry():
        _tick(h, T0)
        h.sw.entries["3"] = _clean_entry()
        _tick(h, T0 + 3600.0)
        assert h.src.active_stale_held_followers() == 0
        h.sw.entries["3"] = _Entry()
        _tick(h, T0 + 3635.0)
        assert h.src.active_stale_held_followers() == 8
        _tick(h, T0 + 7200.0)
        assert h.src.active_stale_held_followers() == 8, "the new episode began at T0+3635"
        assert _cap_logs(h) == []
        _tick(h, T0 + 3635.0 + 7200.0)
        assert h.src.active_stale_held_followers() == 0
        assert len(_cap_logs(h)) == 1

    # c. Another active account starts its own clock.
    h = _hold("cap_other", {"3": _Entry(), "10": _Entry()})
    with _no_registry():
        _tick(h, T0)
        h.sw.active = "10"
        _tick(h, T0 + 3600.0)
        assert h.src.active_stale_held_followers() == 8
        _tick(h, T0 + 7200.0)
        assert h.src.active_stale_held_followers() == 8, "#10 went blind at T0+3600"
        assert _cap_logs(h) == []
        assert any("holding active-stale switch on ana" in m for m in h.logs), h.logs

    # d. A reading at or over its switch line forgets the time too.
    h = _hold("cap_overline")
    with _no_registry():
        _tick(h, T0)
        h.sw.entries["3"] = _Entry(last_good=_usage(fh=90.0))
        _tick(h, T0 + 3600.0)
        assert h.src.active_stale_held_followers() == 0
        h.sw.entries["3"] = _Entry()
        h.engine._unhealthy_ticks = 0
        _tick(h, T0 + 3635.0)
        _tick(h, T0 + 7200.0)
        assert h.src.active_stale_held_followers() == 8
        assert _cap_logs(h) == []


def test_hold_cap_clock_forgotten_when_the_engine_stops() -> None:
    """Why: while auto-switch is off nothing watches the reading; a 429 episode
    met after it is turned back on is a new one and gets its full two hours,
    instead of a cap counted from a start time three hours old."""
    h = _hold("cap_stop")
    with _no_registry():
        _tick(h, T0)
        assert h.src.active_stale_held_followers() == 8
        h.src.autoswitch_enabled = lambda: False  # type: ignore[method-assign]
        assert _tick(h, T0 + 1200.0) is None, "auto-switch off stops the engine"
        assert h.src._engine is None
        h.src.autoswitch_enabled = lambda: True  # type: ignore[method-assign]

        restart = T0 + 3 * 3600.0
        assert _tick(h, restart) is None
        assert h.src.active_stale_held_followers() == 8, "a fresh episode is held"
        assert h.engine.policies[-1].unhealthy_ticks >= 9999
        assert h.sw.active == "3"
        assert _cap_logs(h) == [], h.logs
        _tick(h, restart + 7199.0)
        assert h.src.active_stale_held_followers() == 8
        _tick(h, restart + 7200.0)
        assert h.src.active_stale_held_followers() == 0, "two hours from the restart"
        assert _cap_logs(h) == [
            "accounts: active-stale hold on podol ended after 120 min (cap); normal failover resumes"
        ], h.logs


def test_hold_log_lines_never_carry_an_address_alias() -> None:
    """Why: claude-swap validates an alias only when it writes one; the registry
    it reads back is not re-checked, so an address can reach the panel's log."""
    h = _hold("addr", alias_3="person@corp.test")
    with _no_registry():
        _tick(h, T0)
        _tick(h, T0 + 7200.0)
    joined = "\n".join(h.logs)
    assert "@" not in joined and "corp.test" not in joined, joined
    assert any("holding active-stale switch on #3 (usage-API 429)" in m for m in h.logs), h.logs
    assert _cap_logs(h) == [
        "accounts: active-stale hold on #3 ended after 120 min (cap); normal failover resumes"
    ], h.logs


def test_hold_constants_match_claude_swap() -> None:
    """Why: both lines are hand copies of the runtime's; an upgrade that moves one
    would make the panel hold when the engine does not fail over, or the reverse."""
    try:
        from claude_swap import usage_store
    except ImportError:
        raise _NeedsClaudeSwap("claude_swap is not installed") from None
    assert accounts_mod._ACTIVE_STALE_OK_S == usage_store.STALE_OK_S
    assert accounts_mod._ACTIVE_STALE_HOLD_MAX_S == usage_store.RATE_LIMIT_TRUST_MAX_AGE_S


# ---------------------------------------------------------------------------
# 2. What the hold holds on (the review's surviving accounts.py bugs)
# ---------------------------------------------------------------------------


def test_429_blind_reading_only_for_a_real_429_past_300s_and_not_adopted() -> None:
    blind = accounts_mod._entry_is_429_blind
    assert blind(_Entry(last_error="http-429", age_s=480.0), T0)
    assert blind(_Entry(last_error="HTTP-429", age_s=480.0), T0)
    assert blind(_Entry(last_error="http-429, retry-after 60", age_s=480.0), T0)
    assert blind(_Entry(last_error="http-429 too many requests", age_s=480.0), T0)
    assert blind(_Entry(last_error="http-429", age_s=None), T0)
    for err in ("http-500", "http-503", "http-4290", "http-401", "timeout"):
        assert not blind(_Entry(last_error=err, age_s=480.0), T0), err
    # The age line is the engine's 300 s: at or under it the reading still counts.
    assert not blind(_Entry(age_s=299.0), T0)
    assert not blind(_Entry(age_s=300.0), T0)
    assert blind(_Entry(age_s=301.0), T0)
    # A reading held by an adopted value is not blind.
    assert not blind(_Entry(held=True), T0)
    no_fn = SimpleNamespace(sentinel=None, last_error="http-429", age_s=480.0, held_until=T0 + 60.0)
    assert not blind(no_fn, T0)
    no_fn.held_until = T0 - 60.0
    assert blind(no_fn, T0)

    # Through the tick: an http-500 reading never holds the login.
    h = _hold("http500", {"3": _Entry(last_error="http-500"), "10": _clean_entry()})
    with _no_registry():
        _tick(h, T0)
    assert h.src.active_stale_held_followers() == 0
    assert h.engine.policies[-1].unhealthy_ticks == 3


def test_over_switch_line_reading_is_not_held() -> None:
    over = accounts_mod._entry_over_switch_line
    kw: dict[str, Any] = {
        "five_line": 85.0,
        "weekly_line": 88.0,
        "models": ("all",),
        "exclude_scoped": (),
        "now": T0,
    }
    assert not over(_Entry(last_good=_usage(fh=20.0, sd=76.0, fable=83.0)), **kw)
    assert over(_Entry(last_good=_usage(fh=86.0, sd=20.0, fable=10.0)), **kw)
    assert over(_Entry(last_good=_usage(fh=20.0, sd=89.0, fable=10.0)), **kw)
    assert over(_Entry(last_good=_usage(fh=20.0, sd=20.0, fable=89.0)), **kw)
    future = dt.datetime.fromtimestamp(T0 + 3600.0, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    past = dt.datetime.fromtimestamp(T0 - 3600.0, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    rejected = {**_usage(fh=20.0, sd=20.0, fable=10.0), "rejected": {"resets_at": future}}
    assert over(_Entry(last_good=rejected), **kw)
    stale_rejected = {**_usage(fh=20.0, sd=20.0, fable=10.0), "rejected": {"resets_at": past}}
    assert not over(_Entry(last_good=stale_rejected), **kw)

    # Through the tick: each over-line 429 reading takes the normal route, not the hold.
    for label, value in (
        ("5h", _usage(fh=86.0, sd=20.0, fable=10.0)),
        ("7d", _usage(fh=20.0, sd=90.0, fable=10.0)),
        ("rejected", rejected),
    ):
        h = _hold(f"over_{label}", {"3": _Entry(last_good=value), "10": _clean_entry()})
        with _no_registry():
            _tick(h, T0)
        assert h.src.active_stale_held_followers() == 0, label
        assert h.engine.policies[-1].unhealthy_ticks == 3, label


def test_fleet_fallback_counts_only_followers_dialog_off_does_not_protect() -> None:
    """Why: with an empty registry the fleet rows decide whether to hold; a
    protected follower must not count, an unprotected one must."""
    rows = [
        SimpleNamespace(pid=7001, version="2.1.337", pinned=False, entrypoint="cli"),
        SimpleNamespace(pid=7002, version="2.1.337", pinned=False, entrypoint="cli"),
        SimpleNamespace(pid=7003, version="2.1.337", pinned=False, entrypoint="cli"),
        SimpleNamespace(pid=7004, version="2.1.337", pinned=False, entrypoint="sdk-py"),
        SimpleNamespace(pid=7005, version="2.1.337", pinned=True, entrypoint="cli"),
    ]
    h = _hold("fallback", settings={"account_dialog_off": True}, followers=0)
    h.src._env_value_reader = lambda pid, key: (
        "1" if (pid == 7001 and key == accounts_mod.DIALOG_OFF_ENV) else None
    )
    h.src.note_fleet_sessions(rows)
    with _no_registry():
        assert h.src._unprotected_live_followers(h.src._settings_obj) == 2
        _tick(h, T0)
        assert h.src.active_stale_held_followers() == 2
        h.src._env_value_reader = lambda pid, key: "1" if key == accounts_mod.DIALOG_OFF_ENV else None
        assert h.src._unprotected_live_followers(h.src._settings_obj) == 0


def test_held_count_clears_in_the_tick_that_refreshed_the_reading() -> None:
    """Why: the panel's 'holding switch' line must go as soon as the 429 clears,
    not one tick later."""
    calls = [0]

    def _recover_on_second(engine: _Engine) -> None:
        calls[0] += 1
        if calls[0] == 2:
            engine.switcher.entries["3"] = _clean_entry()

    h = _hold("post_tick", on_tick=_recover_on_second)
    with _no_registry():
        _tick(h, T0)
        assert h.src.active_stale_held_followers() == 8
        _tick(h, T0 + 35.0)
        assert h.engine.policies[-1].unhealthy_ticks >= 9999, "this tick began held"
        assert h.src.active_stale_held_followers() == 0


def test_limit_hit_bypass_tick_fails_over_at_once_without_cooldown() -> None:
    """Why: a session that really hit its limit must leave the account on the very
    next tick, even right after another switch."""
    h = _hold("bypass")
    with _no_registry():
        _tick(h, T0)
        h.src.notify_local_limit_hit("rate_limit")
        assert _tick(h, T0 + 5.0) == "ana"
    bypass_policy = h.engine.policies[-1]
    assert bypass_policy.unhealthy_ticks == 1
    assert bypass_policy.cooldown_seconds == 0.0
    assert h.src.active_stale_held_followers() == 0


# ---------------------------------------------------------------------------
# 3. The worker's repeated wake (E2)
# ---------------------------------------------------------------------------


class _HoldAccounts(fua._FakeAccounts):
    def __init__(self, rows: list[Any], *, held: Any = 3) -> None:
        super().__init__(rows, autoswitch=True)
        self.held = held
        self.switch_on_wake = False
        self.pre_switch_name_only = False

    def active_stale_held_followers(self) -> int:
        if isinstance(self.held, Exception):
            raise self.held
        return self.held

    def evaluate_autoswitch(self) -> str | None:
        self.eval_calls += 1
        if self.pre_switch_name_only:
            self.pre_switch_name_only = False
            return "ana"
        if self._armed_for_switch:
            self._armed_for_switch = False
            if self.switch_on_wake:
                self._activate_slot(7)
                return "ana"
        return None


def _new_worker(accounts: _HoldAccounts, at: float) -> tuple[Any, list[float], list[Any]]:
    """A worker whose two clocks (the 300 s one and the wall) read ``clock[0]``."""
    published: list[Any] = []
    worker = app_mod.BackgroundWorker(
        publish=published.append,
        snapshot=app_mod.UiSnapshot(settings=dict(SETTINGS_DEFAULTS)),
        accounts=accounts,  # type: ignore[arg-type]
        sources=(),
    )
    clock = [at]
    worker._limit_hit_monotonic = lambda: clock[0]
    worker._limit_hit_wall = lambda: clock[0]
    return worker, clock, published


def _wake_worker(accounts: _HoldAccounts) -> tuple[Any, list[float], list[Any]]:
    """A worker that already saw the active account once, at 900.0 with nobody
    limited; the session it shows from then on stopped at 950.0, so on that account."""
    worker, clock, published = _new_worker(accounts, 900.0)
    worker._collect_fleet = lambda _rows, _active: fleet_mod.FleetSnapshot(sessions=())  # type: ignore[method-assign]
    worker._run_accounts_job(force=False)
    assert accounts.notify_calls == []
    accounts.eval_calls = 0
    published.clear()
    worker._collect_fleet = lambda _rows, _active: fleet_mod.FleetSnapshot(  # type: ignore[method-assign]
        sessions=(_limited(501, "sess-aaa"),),
    )
    return worker, clock, published


@contextlib.contextmanager
def _captured_app_log() -> Iterator[list[str]]:
    lines: list[str] = []
    orig = app_mod._log
    app_mod._log = lines.append  # type: ignore[assignment]
    try:
        yield lines
    finally:
        app_mod._log = orig  # type: ignore[assignment]


def _pass(worker: Any, clock: list[float], at: float) -> None:
    clock[0] = at
    worker._run_accounts_job(force=False)


def test_limited_session_rewakes_switch_every_300s_while_hold_applies() -> None:
    """Why: a wake that found no landing used to be the last one for that session,
    so an account freed later could not be used while the hold lasted."""
    accounts = _HoldAccounts([fua._arow(2, "main", is_active=True), fua._arow(7, "ana")])
    worker, clock, published = _wake_worker(accounts)
    with _captured_app_log() as logs:
        _pass(worker, clock, 1000.0)  # first sight: immediate wake
        assert accounts.notify_calls == ["rate_limit"]
        assert accounts.eval_calls == 2
        _pass(worker, clock, 1299.0)
        assert accounts.notify_calls == ["rate_limit"], "299 s is too soon"
        assert accounts.eval_calls == 3
        _pass(worker, clock, 1300.0)
        assert accounts.notify_calls == ["rate_limit", "rate_limit"], "300 s: wake again"
        assert accounts.eval_calls == 5
        _pass(worker, clock, 1599.0)
        assert accounts.notify_calls == ["rate_limit", "rate_limit"], "300 s from the LAST wake"
        accounts.switch_on_wake = True
        _pass(worker, clock, 1600.0)
        assert accounts.notify_calls == ["rate_limit"] * 3
    assert "autoswitch (local limit-hit, repeat) -> ana" in logs, logs
    assert published[-1].active is not None and published[-1].active.slot == 7


def test_limited_session_never_rewakes_without_hold_autoswitch_or_after_a_switch() -> None:
    """Why: with no hold the first wake is the engine's whole answer; repeating it
    would bypass the grace and guard timers every five minutes."""
    accounts = _HoldAccounts([fua._arow(2, "main", is_active=True), fua._arow(7, "ana")], held=0)
    worker, clock, _published = _wake_worker(accounts)
    with _captured_app_log():
        _pass(worker, clock, 1000.0)
        for at in (1400.0, 2000.0, 3000.0):
            _pass(worker, clock, at)
        assert accounts.notify_calls == ["rate_limit"], "no hold: no repeat"

        accounts.held = 3
        accounts._autoswitch = False
        evals = accounts.eval_calls
        _pass(worker, clock, 4000.0)
        assert accounts.notify_calls == ["rate_limit"], "auto-switch off: no repeat"
        assert accounts.eval_calls == evals

        accounts._autoswitch = True
        accounts.pre_switch_name_only = True
        _pass(worker, clock, 5000.0)
        assert accounts.notify_calls == ["rate_limit"], "the pass already switched: no repeat"

        accounts.held = RuntimeError("reader failed")
        _pass(worker, clock, 6000.0)
        assert accounts.notify_calls == ["rate_limit"], "an unreadable hold is no hold"

        accounts.held = 3
        _pass(worker, clock, 7000.0)
        assert accounts.notify_calls == ["rate_limit", "rate_limit"], "the control: it does repeat"


class _SlotHoldAccounts(_HoldAccounts):
    """Held count as the real reader gives it: per active slot, 0 right after a
    wake's bypass tick, back above 0 on the next ordinary tick while the hold
    applies there. ``wake_to`` is where a wake lands (None: no landing);
    ``tick_to`` lists where the next ordinary ticks switch to."""

    def __init__(self, rows: list[Any], *, held_by_slot: dict[int, int]) -> None:
        super().__init__(rows, held=0)
        self.held_by_slot = dict(held_by_slot)
        self.after_bypass = False
        self.wake_to: int | None = None
        self.tick_to: list[int] = []

    def active_stale_held_followers(self) -> int:
        active = self.active()
        if self.after_bypass or active is None:
            return 0
        return self.held_by_slot.get(active.slot, 0)

    def _switch(self, slot: int) -> str:
        self._activate_slot(slot)
        return next(r.alias for r in self._rows if r.slot == slot)

    def switch_to(self, slot_or_alias: str) -> bool:
        """The manual switch the panel's menu calls."""
        self._switch(next(r.slot for r in self._rows if slot_or_alias in (str(r.slot), r.alias)))
        return True

    def evaluate_autoswitch(self) -> str | None:
        self.eval_calls += 1
        if self._armed_for_switch:
            self._armed_for_switch = False
            self.after_bypass = True
            if self.wake_to is not None:
                slot, self.wake_to = self.wake_to, None
                return self._switch(slot)
            return None
        self.after_bypass = False
        if self.tick_to:
            return self._switch(self.tick_to.pop(0))
        return None


def _slot_worker(
    accounts: _SlotHoldAccounts, sessions: list[Any]
) -> tuple[Any, list[float]]:
    worker, clock, _published = _wake_worker(accounts)
    worker._collect_fleet = lambda _rows, _active: fleet_mod.FleetSnapshot(  # type: ignore[method-assign]
        sessions=tuple(sessions),
    )
    return worker, clock


def _limited(pid: int, sid: str, limited: bool = True, since: float | None = 950.0) -> Any:
    """A session; when *limited*, stopped at a limit by a record written at *since*."""
    sess = fua._fake_session(pid, f"/Users/dev/p{pid}", session_id=sid, hit_rate_limit=limited)
    sess.limit_since = since if limited else None
    return sess


def _three_slots() -> _SlotHoldAccounts:
    """#2 active; the hold applies on every slot (each 429-blind, followers live)."""
    return _SlotHoldAccounts(
        [fua._arow(2, "main", is_active=True), fua._arow(7, "ana"), fua._arow(9, "bo")],
        held_by_slot={2: 3, 7: 3, 9: 3},
    )


def test_wake_that_switched_never_repeats_on_the_new_held_account() -> None:
    """Why: the reviewer's case. Sessions that stopped on the old account stay
    flagged until their owner types again; on the new account, also held, a
    repeat would move the login every five minutes under live followers."""
    accounts = _three_slots()
    accounts.wake_to = 7
    worker, clock = _slot_worker(accounts, [_limited(501, "sess-aaa"), _limited(502, "sess-bbb")])
    with _captured_app_log() as logs:
        _pass(worker, clock, 1000.0)
        assert accounts.notify_calls == ["rate_limit"], "first sight wakes at once"
        assert accounts.active().slot == 7
        for at in (1300.0, 1600.0, 1900.0):
            _pass(worker, clock, at)
            assert accounts.active_stale_held_followers() == 3, "the hold applies on #7"
            assert accounts.notify_calls == ["rate_limit"], at
        assert accounts.active().slot == 7
    assert not any("repeat" in line for line in logs), logs


def test_sessions_seen_on_a_pass_that_had_switched_never_wake_later() -> None:
    """Why: a pass whose own tick moved the login marks the flagged sessions
    seen without a wake; on the new held account they must stay quiet."""
    accounts = _three_slots()
    # A stop with no time: the date rule cannot place it, so only this rule keeps it quiet.
    worker, clock = _slot_worker(accounts, [_limited(501, "sess-aaa", since=None)])
    accounts.tick_to = [7]
    with _captured_app_log():
        _pass(worker, clock, 1000.0)
        assert accounts.active().slot == 7
        assert accounts.notify_calls == [], "the pass had already switched"
        for at in (1060.0, 1300.0, 1600.0, 2000.0):
            _pass(worker, clock, at)
            assert accounts.active_stale_held_followers() == 3
        assert accounts.notify_calls == []


def test_recovered_wake_key_seen_again_after_a_switch_never_repeats() -> None:
    """Why: a session that recovered and stops again while the login is on
    another account stopped there; when the login comes back, that stop counts
    neither for a wake nor for a repeat on the account it returned to."""
    accounts = _three_slots()
    sessions = [_limited(501, "sess-aaa")]
    worker, clock = _slot_worker(accounts, sessions)
    with _captured_app_log():
        _pass(worker, clock, 1000.0)
        assert accounts.notify_calls == ["rate_limit"], "first wake, no landing"
        sessions[0] = _limited(501, "sess-aaa", limited=False)
        _pass(worker, clock, 1100.0)
        accounts.tick_to = [7]
        _pass(worker, clock, 1200.0)
        assert accounts.active().slot == 7
        accounts.tick_to = [2]
        sessions[0] = _limited(501, "sess-aaa", since=1240.0)
        _pass(worker, clock, 1250.0)
        assert accounts.active().slot == 2
        for at in (1600.0, 2000.0):
            _pass(worker, clock, at)
            assert accounts.active_stale_held_followers() == 3
        assert accounts.notify_calls == ["rate_limit"]


def test_no_landing_same_slot_repeats_at_300s_with_real_held_reader() -> None:
    """Why: the held count reads 0 right after each wake's bypass tick; the
    repeat must still come 300 s later, not before, while the login stays."""
    accounts = _three_slots()
    worker, clock = _slot_worker(accounts, [_limited(501, "sess-aaa")])
    with _captured_app_log() as logs:
        _pass(worker, clock, 1000.0)
        assert accounts.notify_calls == ["rate_limit"]
        assert accounts.active_stale_held_followers() == 0, "the bypass tick cleared it"
        _pass(worker, clock, 1299.0)
        assert accounts.active_stale_held_followers() == 3
        assert accounts.notify_calls == ["rate_limit"], "299 s is too soon"
        _pass(worker, clock, 1300.0)
        assert accounts.notify_calls == ["rate_limit"] * 2, "300 s: wake again"
        _pass(worker, clock, 1599.0)
        assert accounts.notify_calls == ["rate_limit"] * 2
        accounts.wake_to = 9
        _pass(worker, clock, 1600.0)
        assert accounts.notify_calls == ["rate_limit"] * 3
        assert accounts.active().slot == 9
    assert "autoswitch (local limit-hit, repeat) -> bo" in logs, logs


def test_new_limit_on_the_new_account_wakes_repeats_and_stops_on_recovery() -> None:
    """Why: a session that hits its limit on the account the login moved to is
    a fresh case: it wakes at once and repeats while it stays limited; once it
    recovers, sessions flagged on the old account must not keep the repeat alive."""
    accounts = _three_slots()
    accounts.wake_to = 7
    sessions = [_limited(501, "sess-aaa"), _limited(502, "sess-bbb", limited=False)]
    worker, clock = _slot_worker(accounts, sessions)
    with _captured_app_log():
        _pass(worker, clock, 1000.0)
        assert accounts.active().slot == 7
        _pass(worker, clock, 1060.0)
        assert accounts.notify_calls == ["rate_limit"]
        sessions[1] = _limited(502, "sess-bbb", since=1090.0)
        _pass(worker, clock, 1100.0)
        assert accounts.notify_calls == ["rate_limit"] * 2, "a new limit on #7 wakes at once"
        _pass(worker, clock, 1399.0)
        assert accounts.notify_calls == ["rate_limit"] * 2
        _pass(worker, clock, 1400.0)
        assert accounts.notify_calls == ["rate_limit"] * 3, "it repeats while limited"
        sessions[1] = _limited(502, "sess-bbb", limited=False)
        for at in (1700.0, 2000.0, 2400.0):
            _pass(worker, clock, at)
            assert accounts.active_stale_held_followers() == 3
        assert accounts.active().slot == 7
        assert accounts.notify_calls == ["rate_limit"] * 3, "sess-aaa alone never repeats"


def test_stop_written_before_the_engines_own_tick_moved_the_login_never_wakes_there() -> None:
    """Why: the second review's case. The engine's own tick runs between two UI
    passes, so the sessions that stopped on the old account are still flagged
    when the next pass looks. Their stops say nothing about the new account: a
    wake there moves the login again under live followers, every five minutes."""
    accounts = _three_slots()
    worker, clock = _slot_worker(
        accounts, [_limited(501, "sess-aaa", since=990.0), _limited(502, "sess-bbb", since=995.0)]
    )
    with _captured_app_log() as logs:
        accounts.tick_to = [7]
        clock[0] = 1000.0
        worker._run_autoswitch_tick()  # the engine-only path, between two UI passes
        assert accounts.active().slot == 7
        for at in (1010.0, 1310.0, 1610.0, 1910.0):
            _pass(worker, clock, at)
            assert accounts.active_stale_held_followers() == 3, "the hold applies on #7"
            assert accounts.notify_calls == [], at
        assert accounts.active().slot == 7
    assert not any("limit-hit" in line for line in logs), logs


def test_stop_written_before_a_manual_switch_never_wakes_the_account_picked() -> None:
    """Why: the same through the menu. A wake right after a manual pick clears
    the pick's 180 s grace and can move the login off the account just chosen."""
    accounts = _three_slots()
    worker, clock = _slot_worker(accounts, [_limited(501, "sess-aaa", since=990.0)])
    with _captured_app_log():
        clock[0] = 1000.0
        worker._switch_to("ana")  # the menu's path: the switch, then one accounts pass
        assert accounts.active().slot == 7
        assert accounts.notify_calls == [], "the pick is not answered with a wake"
        for at in (1300.0, 1600.0):
            _pass(worker, clock, at)
            assert accounts.active_stale_held_followers() == 3
            assert accounts.notify_calls == [], at


def test_stop_written_after_the_ticks_switch_counts_on_the_new_account() -> None:
    """Why: the other side of the rule. The tick's switch is noted when it
    happens, not at the next UI pass (up to five minutes later), so a session
    that stops on the new account in between still wakes the switch."""
    accounts = _three_slots()
    sessions: list[Any] = []
    worker, clock = _slot_worker(accounts, sessions)
    with _captured_app_log():
        accounts.tick_to = [7]
        clock[0] = 1000.0
        worker._run_autoswitch_tick()
        assert accounts.active().slot == 7
        sessions.append(_limited(503, "sess-ccc", since=1010.0))
        _pass(worker, clock, 1030.0)
        assert accounts.notify_calls == ["rate_limit"], "a stop on the new account wakes at once"
        _pass(worker, clock, 1330.0)
        assert accounts.notify_calls == ["rate_limit"] * 2, "and repeats while the hold applies"


def test_stop_written_after_the_wakes_own_switch_counts_on_the_new_account() -> None:
    """Why: a wake that moved the login notes the new account at that moment; a
    session that stops there before the next pass is a case of its own."""
    accounts = _three_slots()
    accounts.wake_to = 7
    sessions = [_limited(501, "sess-aaa")]
    worker, clock = _slot_worker(accounts, sessions)
    with _captured_app_log():
        _pass(worker, clock, 1000.0)
        assert accounts.notify_calls == ["rate_limit"]
        assert accounts.active().slot == 7
        sessions.append(_limited(502, "sess-bbb", since=1030.0))
        _pass(worker, clock, 1060.0)
        assert accounts.notify_calls == ["rate_limit"] * 2, "stopped on #7 after the switch"


def test_stop_older_than_the_panels_first_sight_wakes_once_and_never_repeats() -> None:
    """Why: after a restart nothing tells which account a flagged session
    stopped on. It still wakes the switch once, as it always did; repeating it
    every five minutes could keep moving the login off a held account with room."""
    accounts = _HoldAccounts([fua._arow(2, "main", is_active=True), fua._arow(7, "ana")])
    worker, clock, _published = _new_worker(accounts, 1000.0)
    sessions = [_limited(501, "sess-aaa", since=400.0)]
    worker._collect_fleet = lambda _rows, _active: fleet_mod.FleetSnapshot(  # type: ignore[method-assign]
        sessions=tuple(sessions),
    )
    with _captured_app_log():
        _pass(worker, clock, 1000.0)  # the worker's very first pass
        assert accounts.notify_calls == ["rate_limit"], "first sight still wakes"
        for at in (1300.0, 1600.0, 2200.0):
            _pass(worker, clock, at)
            assert accounts.notify_calls == ["rate_limit"], at
        # The control: a stop written after the first sight wakes, and repeats.
        sessions.append(_limited(502, "sess-bbb", since=2250.0))
        _pass(worker, clock, 2300.0)
        assert accounts.notify_calls == ["rate_limit"] * 2
        _pass(worker, clock, 2600.0)
        assert accounts.notify_calls == ["rate_limit"] * 3


def test_stop_with_no_time_wakes_once_and_never_repeats() -> None:
    """Why: a stop record without a time cannot be placed on an account; it
    keeps its one wake and gets no repeat."""
    accounts = _HoldAccounts([fua._arow(2, "main", is_active=True), fua._arow(7, "ana")])
    worker, clock, _published = _wake_worker(accounts)
    worker._collect_fleet = lambda _rows, _active: fleet_mod.FleetSnapshot(  # type: ignore[method-assign]
        sessions=(_limited(501, "sess-aaa", since=None),),
    )
    with _captured_app_log():
        _pass(worker, clock, 1000.0)
        assert accounts.notify_calls == ["rate_limit"]
        for at in (1300.0, 1600.0):
            _pass(worker, clock, at)
            assert accounts.notify_calls == ["rate_limit"], at


def test_unknown_active_account_does_not_restart_the_first_sight() -> None:
    """Why: a pass that cannot tell the active account (an unmanaged login, a
    failed read) must not make the next account look like the first one the
    panel ever saw, for which older stops still wake the switch."""
    accounts = _three_slots()
    worker, clock = _slot_worker(accounts, [_limited(501, "sess-aaa")])
    with _captured_app_log():
        _pass(worker, clock, 1000.0)
        assert accounts.notify_calls == ["rate_limit"], "stopped on #2: a wake"
        accounts._rows = [replace(r, is_active=False) for r in accounts._rows]
        _pass(worker, clock, 1100.0)
        assert accounts.active() is None
        woken = list(accounts.notify_calls)
        accounts._activate_slot(7)
        for at in (1200.0, 1500.0):
            _pass(worker, clock, at)
        assert accounts.notify_calls == woken, "the stop is older than #7's first sight"


def test_stop_made_on_no_known_account_never_counts_on_the_account_the_login_returns_to() -> None:
    """Why: the third review's case. While the login sits on an account that is
    not one of the slots, a session stops there. Back on the slot it left, the
    old time of that slot would place the stop on it and repeat a wake every
    five minutes on an account that has room."""
    accounts = _three_slots()
    sessions: list[Any] = []
    worker, clock = _slot_worker(accounts, sessions)
    with _captured_app_log():
        accounts._rows = [replace(r, is_active=False) for r in accounts._rows]
        _pass(worker, clock, 1000.0)  # the login is on no known account
        assert accounts.active() is None
        sessions.append(_limited(501, "sess-aaa", since=1050.0))
        _pass(worker, clock, 1100.0)
        assert accounts.notify_calls == ["rate_limit"], "on no known account a stop keeps its one wake"
        accounts._activate_slot(2)  # back on the slot it left
        for at in (1200.0, 1500.0, 1800.0):
            _pass(worker, clock, at)
            assert accounts.active_stale_held_followers() == 3, "the hold applies on #2"
            assert accounts.notify_calls == ["rate_limit"], at


# ---------------------------------------------------------------------------
# 4. Codex live-session guard (E3) and the review's surviving Codex cases
# ---------------------------------------------------------------------------


def _busy(account: str) -> SimpleNamespace:
    return SimpleNamespace(
        status="busy",
        account=account,
        tip=f"A Codex session in repo-a, signed in as {account}, on thread 019a.",
    )


def _eval(rows: Any, **kw: Any) -> Any:
    kw.setdefault("settings", {"codex_autoswitch_enabled": True})
    kw.setdefault("registry_path", None)
    kw.setdefault("state", cx_mod.CodexAutoSwitchState())
    kw.setdefault("now", T0)
    kw.setdefault("switch_fn", lambda target, **_kw: (True, "ok"))
    return cx_mod.evaluate_codex_autoswitch(rows, **kw)


def test_codex_live_session_guard_matches_active_alias_raw_or_trimmed() -> None:
    """Why: the active seat's alias was trimmed (cut at @, last path part, 48
    characters) and the session's was not, so a busy session on a seat named with
    an address was not seen and its login was replaced mid-turn."""
    for active_alias, session_account in (
        ("Jane@x.io", "jane@x.io"),  # raw form, case ignored
        ("Jane@x.io", "Jane"),  # trimmed form
        ("a" * 60, "a" * 60),  # raw form of a name past 48 characters
        ("a" * 60, "a" * 48),  # its trimmed form
        ("team/jane", "Team/Jane"),
        ("team/jane", "jane"),
        ("Jane@x.io · work", "work"),
    ):
        rows = (
            t1._codex_row(-1, active_alias, is_active=True, seven_day_pct=88.0),
            t1._codex_row(-2, "spare-cx", seven_day_pct=15.0),
        )
        d = _eval(rows, live_sessions=(_busy(session_account),))
        assert d.switched is False and d.reason == "live-session-hold", (active_alias, session_account, d)
        assert d.live_sessions_holding == 1
        assert d.from_alias == cx_mod._safe_codex_alias(rows[0])

    rows = (
        t1._codex_row(-1, "Jane@x.io", is_active=True, seven_day_pct=88.0),
        t1._codex_row(-2, "spare-cx", seven_day_pct=15.0),
    )
    held = _eval(rows, live_sessions=(_busy("jane@x.io"),))
    assert held.from_alias == "Jane", held
    assert "@" not in repr(held) and "x.io" not in repr(held), held
    moved = _eval(rows, live_sessions=(_busy("someone-else"),))
    assert moved.switched is True and moved.target_alias == "spare-cx", moved
    assert moved.from_alias == "Jane" and "@" not in repr(moved), moved

    # An unnamed active seat: a session signed in as another seat is not on it,
    # and a session that names no account and no other home still counts.
    unnamed = (
        t1._codex_row(-1, "", is_active=True, seven_day_pct=88.0),
        t1._codex_row(-2, "spare-cx", seven_day_pct=15.0),
    )
    assert _eval(unnamed, live_sessions=(_busy("other"),)).switched is True
    anon = SimpleNamespace(status="busy", account="", tip="A Codex session in repo-a.")
    assert _eval(unnamed, live_sessions=(anon,)).reason == "live-session-hold"


def test_codex_trim_helper_is_what_the_shown_alias_uses() -> None:
    for raw, shown in (
        ("person@corp.test", "person"),
        ("person@corp.test · work", "work"),
        ("person@corp.test · ", "person"),
        ("/Users/x/.codex-team", ".codex-team"),
        ("b" * 60, "b" * 48),
        ("plain", "plain"),
    ):
        assert cx_mod._trim_codex_alias(raw) == shown, raw
        assert cx_mod._safe_codex_alias(t1._codex_row(-1, raw)) == shown, raw
    assert cx_mod._safe_codex_alias(t1._codex_row(-3, "")) == "codex-3"


def test_codex_address_alias_never_reaches_summary_or_decision() -> None:
    rows = (
        t1._codex_row(-1, "person@corp.test", is_active=True, seven_day_pct=99.0),
        t1._codex_row(-2, "spare@corp.test", seven_day_pct=15.0),
    )
    summary = cx_mod.codex_autoswitch_summary(rows, settings={"codex_autoswitch_enabled": True}, now=T0)
    assert summary["active_alias"] == "person", summary
    assert summary["best_candidate"] == "spare", summary
    d = _eval(rows, live_sessions=())
    assert d.switched is True, d
    assert d.from_alias == "person" and d.target_alias == "spare", d
    assert "@" not in repr(d) and "corp.test" not in repr(d)


def test_codex_rotation_off_unless_setting_says_on() -> None:
    rows = (
        t1._codex_row(-1, "active-cx", is_active=True, seven_day_pct=99.0),
        t1._codex_row(-2, "spare-cx", seven_day_pct=15.0),
    )
    for settings in ({}, None, {"codex_autoswitch_enabled": False}, {"notification_threshold_pct": 50}):
        d = _eval(rows, settings=settings, live_sessions=())
        assert d.switched is False and d.reason == "disabled", (settings, d)


def test_codex_idle_session_does_not_block_rotation() -> None:
    rows = (
        t1._codex_row(-1, "active-cx", is_active=True, seven_day_pct=88.0),
        t1._codex_row(-2, "spare-cx", seven_day_pct=15.0),
    )
    idle = SimpleNamespace(status="idle", is_default_home=True)
    resting = SimpleNamespace(status="", busy=False, is_default_home=True)
    for sess in (idle, resting):
        d = _eval(rows, live_sessions=(sess,))
        assert d.switched is True and d.target_alias == "spare-cx", (sess, d)
    busy = SimpleNamespace(status="busy", is_default_home=True)
    assert _eval(rows, live_sessions=(busy,)).reason == "live-session-hold"


def test_codex_session_on_default_home_path_or_its_link_blocks_rotation() -> None:
    rows = (
        t1._codex_row(-1, "active-cx", is_active=True, seven_day_pct=88.0),
        t1._codex_row(-2, "spare-cx", seven_day_pct=15.0),
    )
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp) / ".codex"
        home.mkdir()
        link = Path(tmp) / "codex-link"
        os.symlink(home, link)
        auth = home / "auth.json"
        for codex_home in (str(home), str(home) + "/", str(link)):
            sess = SimpleNamespace(status="busy", codex_home=codex_home)
            d = _eval(rows, auth_path=auth, live_sessions=(sess,))
            assert d.reason == "live-session-hold", (codex_home, d)
        other = SimpleNamespace(status="busy", codex_home=str(Path(tmp) / "other-home"))
        assert _eval(rows, auth_path=auth, live_sessions=(other,)).switched is True


def test_codex_worker_thread_on_default_home_runs_the_process_probe() -> None:
    """Why: the panel evaluates on its worker thread, often with no session rows;
    the process probe is then the only thing between a rotation and a busy session."""
    rows = (
        t1._codex_row(-1, "active-cx", is_active=True, seven_day_pct=88.0),
        t1._codex_row(-2, "spare-cx", seven_day_pct=15.0),
    )
    probed: list[Path] = []
    results: list[Any] = []
    with tempfile.TemporaryDirectory() as tmp:
        fake_auth = Path(tmp) / ".codex" / "auth.json"
        orig_path = cx_mod.CODEX_AUTH_PATH
        orig_probe = cx_mod._probe_default_home_codex_processes
        cx_mod.CODEX_AUTH_PATH = fake_auth  # type: ignore[assignment]
        cx_mod._probe_default_home_codex_processes = lambda p: (probed.append(p), 1)[1]  # type: ignore[assignment]
        try:
            th = threading.Thread(target=lambda: results.append(_eval(rows, auth_path=fake_auth)))
            th.start()
            th.join(10.0)
            main_d = _eval(rows, auth_path=fake_auth)
        finally:
            cx_mod.CODEX_AUTH_PATH = orig_path  # type: ignore[assignment]
            cx_mod._probe_default_home_codex_processes = orig_probe  # type: ignore[assignment]
    assert results and results[0].reason == "live-session-hold", results
    assert results[0].live_sessions_holding == 1
    assert probed == [fake_auth], probed
    assert main_d.switched is True, "the main thread does not probe unless asked"


def test_codex_disabled_seat_is_never_a_target() -> None:
    soon = T0 + 3600.0
    rows = (
        t1._codex_row(-1, "active-cx", is_active=True, seven_day_pct=99.0),
        t1._codex_row(-2, "off-cx", seven_day_pct=1.0, five_hour_pct=1.0, soonest_reset_at=soon, disabled=True),
        t1._codex_row(-3, "spare-cx", seven_day_pct=40.0),
    )
    d = _eval(rows, live_sessions=())
    assert d.switched is True and d.target_alias == "spare-cx", d
    summary = cx_mod.codex_autoswitch_summary(rows, settings={"codex_autoswitch_enabled": True}, now=T0)
    assert summary["best_candidate"] == "spare-cx", summary
    only_off = rows[:2]
    d2 = _eval(only_off, live_sessions=())
    assert d2.switched is False and d2.reason == "no-viable-target", d2


def test_codex_active_seat_with_401_note_fails_over_as_relogin() -> None:
    rows = (
        t1._codex_row(
            -1,
            "active-cx",
            is_active=True,
            seven_day_pct=40.0,
            attention_kind="warn",
            attention_note="usage read refused (HTTP 401)",
        ),
        t1._codex_row(-2, "spare-cx", seven_day_pct=15.0),
    )
    d = _eval(rows, live_sessions=(SimpleNamespace(status="busy", is_default_home=True),))
    assert d.trigger == "relogin-failover", d
    assert d.switched is True and d.target_alias == "spare-cx", d
    summary = cx_mod.codex_autoswitch_summary(rows, settings={"codex_autoswitch_enabled": True}, now=T0)
    assert summary["relogin_count"] == 1, summary


def test_codex_proactive_rotation_never_picks_a_seat_already_over_threshold() -> None:
    """Why: moving to a seat that is itself past the line makes the next tick
    rotate again."""
    rows = (
        t1._codex_row(-1, "active-cx", is_active=True, seven_day_pct=98.0),
        t1._codex_row(-2, "spare-cx", seven_day_pct=86.0),
    )
    d = _eval(rows, live_sessions=())
    assert d.trigger == "proactive", d
    assert d.switched is False and d.reason == "no-viable-target", d
    under = (rows[0], replace(rows[1], seven_day_pct=84.0))
    assert _eval(under, live_sessions=()).target_alias == "spare-cx"


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


def _tests() -> list[tuple[str, Any]]:
    items = [
        (name, obj)
        for name, obj in globals().items()
        if name.startswith("test_") and callable(obj)
    ]
    return sorted(items, key=lambda pair: pair[1].__code__.co_firstlineno)


def main() -> int:
    failures: list[str] = []
    skipped: list[str] = []
    tests = _tests()
    for name, func in tests:
        try:
            func()
        except _NeedsClaudeSwap as exc:
            skipped.append(name)
            print(f"skip  {name}: {exc}")
        except Exception:
            failures.append(name)
            print(f"FAIL  {name}")
            print(traceback.format_exc().rstrip())
        else:
            print(f"pass  {name}")
    total = len(tests)
    passed = total - len(failures) - len(skipped)
    tail = f", {len(skipped)} skipped" if skipped else ""
    print(f"\n{passed} passed, {len(failures)} failed{tail}, out of {total}")
    if skipped:
        print("skipped (claude_swap not installed): " + ", ".join(skipped))
    if failures:
        print("failed: " + ", ".join(failures))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
