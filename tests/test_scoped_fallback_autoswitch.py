"""Regression tests for fleet-wide scoped-window exhaustion -> 5h/7d fallback.

Reproduces the live 2026-12-03 failure where every Ultra seat had ``Fable=100%``
while 5 standby seats had 38-45% free ``7d`` quota and active slot #10 hit
``7d=100%``: previously ``AutoSwitchEngine`` (with ``model="all"``) computed
``headroom=0%`` on every seat, emitted ``AllExhaustedEvent``, and refused to
rotate; ``harvest_best_slot`` / ``switch_best`` / ``bswap best`` also returned
``None``.

Covers:
  1. ``fleet_exhausted_scoped_models`` across live, expired, partial, active-with-room,
     true-all-exhausted, Team/Fable-Guard, and multi-scoped fleets.
  2. ``harvest_best_slot(..., allow_scoped_fallback=...)`` strict default vs
     general-pool fallback preserving Fable Guard, perishable urgency, and org affinity.
  3. ``SwapAccountSource.switch_best`` fallback selection & event reporting.
  4. Full real ``claude_swap.autoswitch.AutoSwitchEngine`` lifecycle (when installed):
     at-limit 7d failover, healthy 30s stay, proactive 88% 7d switch, automatic
     Fable-reset recovery back to ``model="all"``, and true all-exhausted handling.
  5. Post-tick boundary retry when escalation discovers the last seat hit 100% Fable.
  6. Manual grace window (``_snapshot_active_at_limit``) & Thinking Guard during
     general-pool fallback.
  7. Bare-Python CI path (no ``claude_swap`` dependency).

Run directly::

    CC_USAGE_WIDGET_NO_REVEAL=1 python3 tests/test_scoped_fallback_autoswitch.py
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import os
import sys
import tempfile
import threading
import time
import traceback
from collections import deque
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")

from cc_usage_widget import accounts as accounts_mod  # noqa: E402
from cc_usage_widget import fleet  # noqa: E402
from cc_usage_widget.contracts import ALERT_ALL_EXHAUSTED, AccountRow  # noqa: E402


def _iso(epoch: float) -> str:
    return dt.datetime.fromtimestamp(epoch, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _row(
    slot: int,
    alias: str,
    *,
    is_active: bool = False,
    five_hour_pct: float | None = None,
    seven_day_pct: float | None = 55.0,
    scoped_windows: tuple[tuple[str, float], ...] = (("Fable", 100.0),),
    seven_day_resets_at: str | None = None,
    scoped_resets_at: tuple[tuple[str, str], ...] = (),
    expired_windows: tuple[str, ...] = (),
    plan_type: str | None = "claude_max_20x",
    disabled: bool = False,
    switchable: bool = True,
    attention_note: str = "",
    plan_expired: bool = False,
) -> AccountRow:
    return AccountRow(
        slot=slot,
        alias=alias,
        email=f"{alias}@example.com",
        is_active=is_active,
        five_hour_pct=five_hour_pct,
        seven_day_pct=seven_day_pct,
        scoped_windows=scoped_windows,
        seven_day_resets_at=seven_day_resets_at,
        scoped_resets_at=scoped_resets_at,
        expired_windows=expired_windows,
        plan_type=plan_type,
        disabled=disabled,
        switchable=switchable,
        attention_note=attention_note,
        plan_expired=plan_expired,
    )


def _live_screenshot_rows(now: float) -> list[AccountRow]:
    """Exact replica of the 2026-12-03 screenshot fleet."""
    reset_3d = _iso(now + 86 * 3600.0)
    reset_fable_10h = _iso(now + 10 * 3600.0)
    return [
        _row(1, "main", disabled=True, switchable=False, attention_note="re-login needed", scoped_windows=(), seven_day_pct=None),
        _row(2, "vlad", seven_day_pct=58.0, seven_day_resets_at=reset_3d, scoped_windows=(("Fable", 100.0),), scoped_resets_at=(("Fable", reset_fable_10h),)),
        _row(3, "podol", seven_day_pct=55.0, seven_day_resets_at=reset_3d, scoped_windows=(("Fable", 100.0),), scoped_resets_at=(("Fable", reset_fable_10h),)),
        _row(4, "work1", seven_day_pct=21.0, seven_day_resets_at=reset_3d, scoped_windows=(), plan_type="claude_team"),
        _row(5, "calloway", seven_day_pct=60.0, seven_day_resets_at=reset_3d, scoped_windows=(("Fable", 100.0),), scoped_resets_at=(("Fable", reset_fable_10h),)),
        _row(6, "dmitry", attention_note="re-login needed", scoped_windows=(), seven_day_pct=None),
        _row(7, "sm.ana", seven_day_pct=62.0, seven_day_resets_at=reset_3d, scoped_windows=(("Fable", 100.0),), scoped_resets_at=(("Fable", reset_fable_10h),)),
        _row(8, "maximoff", attention_note="re-login needed", scoped_windows=(), seven_day_pct=None),
        _row(9, "d.yag", seven_day_pct=55.0, seven_day_resets_at=reset_3d, scoped_windows=(("Fable", 100.0),), scoped_resets_at=(("Fable", reset_fable_10h),)),
        _row(10, "ana", is_active=True, five_hour_pct=10.0, seven_day_pct=100.0, seven_day_resets_at=reset_3d, scoped_windows=(("Fable", 100.0),), scoped_resets_at=(("Fable", reset_fable_10h),)),
    ]


@contextmanager
def _sessions_dir(path: Path) -> Iterator[None]:
    prev = os.environ.get(fleet.SESSIONS_DIR_ENV)
    os.environ[fleet.SESSIONS_DIR_ENV] = str(path)
    try:
        yield
    finally:
        if prev is None:
            os.environ.pop(fleet.SESSIONS_DIR_ENV, None)
        else:
            os.environ[fleet.SESSIONS_DIR_ENV] = prev


# ---------------------------------------------------------------------------
# 1. fleet_exhausted_scoped_models
# ---------------------------------------------------------------------------


def test_fleet_exhausted_scoped_models_detection() -> None:
    now = 1_796_295_000.0
    rows = _live_screenshot_rows(now)

    # All 6 Ultra seats have Fable=100% while #2/#3/#5/#7/#9 have 7d=55..62%;
    # Team seat #4 is ignored by Fable Guard -> Fable is universally exhausted!
    assert accounts_mod.fleet_exhausted_scoped_models(rows, models=("all",)) == ("Fable",)
    assert accounts_mod.fleet_exhausted_scoped_models(rows, models=("Fable",)) == ("Fable",)
    # Pure 5h/7d config has no scoped models to drop.
    assert accounts_mod.fleet_exhausted_scoped_models(rows, models=()) == ()

    # One Ultra seat with Fable < 100% -> NOT universally exhausted.
    partial = [
        dataclasses.replace(r, scoped_windows=(("Fable", 85.0),)) if r.slot == 2 else r
        for r in rows
    ]
    assert accounts_mod.fleet_exhausted_scoped_models(partial, models=("all",)) == ()

    # One Ultra seat whose Fable window expired -> NOT universally exhausted!
    reset_ready = [
        dataclasses.replace(r, expired_windows=("Fable",)) if r.slot == 2 else r
        for r in rows
    ]
    assert accounts_mod.fleet_exhausted_scoped_models(reset_ready, models=("all",)) == ()

    # Active seat still has 11% Fable left while candidates are at 100% -> keep Fable!
    active_has_room = [
        dataclasses.replace(r, seven_day_pct=92.0, scoped_windows=(("Fable", 89.0),))
        if r.slot == 10
        else r
        for r in rows
    ]
    assert accounts_mod.fleet_exhausted_scoped_models(active_has_room, models=("all",)) == ()

    # True all-exhausted: every Ultra seat is 7d=100% AND Fable=100% -> do NOT suppress!
    all_dead = [
        dataclasses.replace(r, seven_day_pct=100.0) if r.slot in (2, 3, 5, 7, 9, 10) else r
        for r in rows
    ]
    assert accounts_mod.fleet_exhausted_scoped_models(all_dead, models=("all",)) == ()

    # Multi-scoped fleet: Fable=100% everywhere, Opus=40% on #3 -> only Fable exhausted.
    multi = [
        dataclasses.replace(
            r,
            scoped_windows=(("Fable", 100.0), ("Opus", 40.0 if r.slot == 3 else 95.0)),
        )
        if r.slot in (2, 3, 5, 7, 9, 10)
        else r
        for r in rows
    ]
    assert accounts_mod.fleet_exhausted_scoped_models(multi, models=("all",)) == ("Fable",)


# ---------------------------------------------------------------------------
# 2. harvest_best_slot two-pass fallback
# ---------------------------------------------------------------------------


def test_harvest_best_slot_two_pass_scoped_fallback() -> None:
    now = 1_796_295_000.0
    rows = _live_screenshot_rows(now)

    # Strict default (allow_scoped_fallback=False) preserves existing contract -> None.
    assert accounts_mod.harvest_best_slot(rows, models=("all",), now=now) is None

    # With allow_scoped_fallback=True: picks #3 (7d=55%, Ultra), skips #4 Team and #10 (7d=100%).
    pick = accounts_mod.harvest_best_slot(
        rows,
        models=("all",),
        now=now,
        require_fable_if_fleet_has_it=True,
        allow_scoped_fallback=True,
    )
    assert pick is not None and pick.slot in (3, 9), f"expected #3 or #9, got {pick}"
    assert pick.slot != 4 and pick.slot != 10

    # Perishable 7d reset bonus works during Pass 2 fallback: #7 expiring in 12h beats #3 (86h).
    rows_perish = [
        dataclasses.replace(r, seven_day_resets_at=_iso(now + 12 * 3600.0)) if r.slot == 7 else r
        for r in rows
    ]
    pick_perish = accounts_mod.harvest_best_slot(
        rows_perish,
        models=("all",),
        now=now,
        require_fable_if_fleet_has_it=True,
        allow_scoped_fallback=True,
    )
    assert pick_perish is not None and pick_perish.slot == 7, pick_perish

    # Same-org affinity works during Pass 2 fallback.
    identities = {
        10: ("ana@example.com", "org-a"),
        2: ("vlad@example.com", "org-a"),
        3: ("podol@example.com", "org-b"),
        9: ("d.yag@example.com", "org-b"),
    }
    pick_org = accounts_mod.harvest_best_slot(
        rows,
        identities=identities,
        prefer_org="org-a",
        models=("all",),
        now=now,
        require_fable_if_fleet_has_it=True,
        allow_scoped_fallback=True,
    )
    assert pick_org is not None and pick_org.slot == 2, pick_org

    # When EVERY Ultra seat is also 7d=100%, fallback STILL returns None (and never picks #4 Team!).
    all_dead = [
        dataclasses.replace(r, seven_day_pct=100.0) if r.slot in (2, 3, 5, 7, 9, 10) else r
        for r in rows
    ]
    assert (
        accounts_mod.harvest_best_slot(
            all_dead,
            models=("all",),
            now=now,
            require_fable_if_fleet_has_it=True,
            allow_scoped_fallback=True,
        )
        is None
    )


# ---------------------------------------------------------------------------
# 3. SwapAccountSource.switch_best fallback
# ---------------------------------------------------------------------------


def test_switch_best_harvest_uses_5h_7d_fallback_when_fable_exhausted() -> None:
    now = 1_796_295_000.0
    rows = tuple(_live_screenshot_rows(now))

    class _FakeRealSwitcher:
        def __init__(self, claude_cfg: Path) -> None:
            self._claude_cfg = claude_cfg
            self.switched_to: list[str] = []

        def _get_claude_config_path(self) -> Path:
            return self._claude_cfg

        def switch_to(self, identifier: str, json_output: bool = True) -> dict[str, Any]:
            self.switched_to.append(str(identifier))
            return {"switched": True, "to": {"number": int(identifier)}}

    _FakeRealSwitcher.__module__ = "claude_swap.switcher"

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        claude_cfg = root / ".claude.json"
        claude_cfg.write_text("{}", encoding="utf-8")
        sw = _FakeRealSwitcher(claude_cfg)
        backend = SimpleNamespace(
            switcher=sw,
            backup_dir=root,
            snapshot_source=None,
            load_policy=lambda _d: SimpleNamespace(model="all"),
        )
        src = accounts_mod.SwapAccountSource.__new__(accounts_mod.SwapAccountSource)
        src._lock = threading.Lock()
        src._event_lock = threading.Lock()
        src._log = accounts_mod.LOGGER
        src._backend = backend
        src._settings_obj = {"belkins_fable_guard": True}
        src._snapshot = None
        src._rows_cache = rows
        src._sentinels = {}
        src._event_log = deque(maxlen=20)
        src._alias_by_slot = {r.slot: r.alias for r in rows}
        src._wall = lambda: now
        src._last_error = None
        src._expect_active = None
        src._external_alert = None
        src._handoff_armed = False
        src._guard_hold_started_at = 0.0
        src._bypass_guard_once = False
        src._scoped_fallback_excluded = ()
        src._identities_cache = (None, {})
        src._refresh_after_switch = lambda: None  # type: ignore[method-assign]
        src._backend_or_none = lambda: backend  # type: ignore[method-assign]

        ok = src.switch_best()
        assert ok is True
        assert sw.switched_to == ["3"], sw.switched_to
        assert any("5h/7d fallback" in line for line in src._event_log), list(src._event_log)


# ---------------------------------------------------------------------------
# 4. Real AutoSwitchEngine full lifecycle + 5. Boundary tick retry
# ---------------------------------------------------------------------------


def _make_fake_engine_switcher(
    *,
    usage_by_slot: dict[str, dict[str, Any]],
    active_slot: str,
    switchable: list[str],
    now_ref: list[float],
    backup_dir: Path,
    on_fetch: Any = None,
) -> Any:
    from claude_swap.models import AccountPolicy
    from claude_swap.usage_store import UsageEntry

    class _FakeSwitcher:
        def __init__(self) -> None:
            self.backup_dir = backup_dir
            self.active = active_slot
            self.switchable = list(switchable)
            self.usage = usage_by_slot
            self.switches: list[tuple[str, str]] = []
            self.poll_inputs: list[tuple[float, float | None, tuple[str, ...]]] = []

        def set_poll_policy_inputs(
            self, threshold: float, weekly_threshold: float | None, models: tuple[str, ...]
        ) -> None:
            self.poll_inputs.append((threshold, weekly_threshold, tuple(models)))

        def clear_poll_policy_inputs(self) -> None:
            pass

        def current_account_number(self) -> str:
            return self.active

        def account_email(self, num: str) -> str:
            return f"slot{num}@example.com"

        def account_kind_for(self, _num: str) -> str:
            return "oauth"

        def account_policies(self) -> dict[str, AccountPolicy]:
            return {}

        def switchable_account_numbers(self) -> list[str]:
            return list(self.switchable)

        def disabled_account_numbers(self) -> list[str]:
            return []

        def live_session_pids_for(self, _num: str, _email: str) -> list[int]:
            return []

        def has_live_login(self) -> bool:
            return True

        def read_account_credentials(self, _num: str, _email: str) -> str:
            future_ms = int((now_ref[0] + 7200.0) * 1000)
            return json.dumps(
                {"claudeAiOauth": {"accessToken": "tok", "refreshToken": "rt", "expiresAt": future_ms}}
            )

        def usage_entries_by_account(
            self, *, fetch: set[str] = frozenset(), scheduled: bool = True
        ) -> dict[str, UsageEntry]:
            if fetch and callable(on_fetch):
                on_fetch(self, fetch)
            out: dict[str, UsageEntry] = {}
            for num, data in self.usage.items():
                out[num] = UsageEntry(
                    last_good=data,
                    fetched_at=now_ref[0],
                    age_s=5.0,
                    sentinel=None,
                    last_error=None,
                    consecutive_failures=0,
                    trust_extended=True,
                )
            return out

        def switch_to(self, target: str, json_output: bool = True) -> dict[str, Any]:
            prev = self.active
            self.active = str(target)
            self.switches.append((prev, self.active))
            return {
                "switched": True,
                "from": {"number": int(prev), "email": self.account_email(prev)},
                "to": {"number": int(self.active), "email": self.account_email(self.active)},
                "warnings": [],
            }

    return _FakeSwitcher()


def _attach_engine_to_source(
    engine: Any,
    *,
    rows: tuple[AccountRow, ...],
    now_ref: list[float],
    settings: dict[str, Any] | None = None,
) -> accounts_mod.SwapAccountSource:
    src = accounts_mod.SwapAccountSource.__new__(accounts_mod.SwapAccountSource)
    src._lock = threading.Lock()
    src._event_lock = threading.Lock()
    src._log = accounts_mod.LOGGER
    src._settings_obj = settings if settings is not None else {"belkins_fable_guard": True, "belkins_thinking_guard": False}
    src._backend = None
    src._engine = engine
    src._engine_policy_mtime = None
    src._next_tick_at = 0.0
    src._manual_hold_until = 0.0
    src._handoff_armed = False
    src._guard_hold_started_at = 0.0
    src._bypass_guard_once = False
    src._scoped_fallback_excluded = ()
    src._snapshot = None
    src._rows_cache = rows
    src._sentinels = {}
    src._events = []
    src._event_log = deque(maxlen=40)
    src._alert = None
    src._external_alert = None
    src._expect_active = None
    src._last_error = None
    src._last_exhausted_key = None
    src._last_exhausted_warn_at = 0.0
    src._last_no_target_key = None
    src._alias_by_slot = {r.slot: r.alias for r in rows}
    src._wall = lambda: now_ref[0]
    src._policy_models_cache = ("all",)
    src.autoswitch_enabled = lambda: True  # type: ignore[method-assign]
    src._ensure_engine = lambda: engine  # type: ignore[method-assign]
    src._backend_or_none = lambda: None  # type: ignore[method-assign]
    src._refresh_after_switch = lambda: None  # type: ignore[method-assign]
    engine.on_event = src._on_engine_event
    return src


def test_evaluate_autoswitch_real_engine_full_lifecycle() -> None:
    try:
        from claude_swap.autoswitch import AutoSwitchEngine
        from claude_swap.settings import AutoSwitchSettings
    except ImportError:
        return  # Covered by CI-safe test below when claude_swap is absent.

    now_ref = [1_796_295_000.0]
    reset_7d = _iso(now_ref[0] + 86 * 3600.0)
    reset_fable = _iso(now_ref[0] + 10 * 3600.0)

    def _u(sd: float, fable: float, fh: float | None = None, f_reset: str = reset_fable) -> dict[str, Any]:
        d: dict[str, Any] = {
            "seven_day": {"pct": sd, "resets_at": reset_7d},
            "scoped": [{"name": "Fable", "pct": fable, "resets_at": f_reset}],
        }
        if fh is not None:
            d["five_hour"] = {"pct": fh, "resets_at": _iso(now_ref[0] + 3 * 3600.0)}
        return d

    with tempfile.TemporaryDirectory() as tmp:
        bdir = Path(tmp)
        usage_map = {
            "2": _u(58.0, 100.0),
            "3": _u(55.0, 100.0),
            "5": _u(60.0, 100.0),
            "7": _u(62.0, 100.0),
            "9": _u(55.0, 100.0),
            "10": _u(100.0, 100.0, fh=10.0),
        }
        sw = _make_fake_engine_switcher(
            usage_by_slot=usage_map,
            active_slot="10",
            switchable=["2", "3", "5", "7", "9", "10"],
            now_ref=now_ref,
            backup_dir=bdir,
        )
        policy = AutoSwitchSettings(
            threshold=85.0,
            weekly_threshold=88.0,
            cooldown_seconds=120.0,
            hysteresis_pct=10.0,
            model="all",
            interval_seconds=30.0,
        )
        engine = AutoSwitchEngine(
            sw,
            policy,
            lambda _ev: None,
            state_path=bdir / "autoswitch_state.json",
            clock=lambda: now_ref[0],
        )
        rows = tuple(_live_screenshot_rows(now_ref[0]))
        src = _attach_engine_to_source(engine, rows=rows, now_ref=now_ref)

        # Phase 1: Active #10 is 7d=100%, Fable=100%; standby #3/#9 have 7d=55%.
        # Must immediately switch 10 -> 3 (at-limit) instead of emitting AllExhaustedEvent!
        switched = src.evaluate_autoswitch()
        assert switched == "podol", f"expected switch to #3 podol, got {switched!r}"
        assert sw.active == "3"
        assert sw.switches[-1] == ("10", "3")
        assert src.scoped_fallback_models() == ("Fable",)
        assert src._alert is None, src._alert
        # Engine models and settings restored cleanly after tick!
        assert engine._models == ("all",)
        assert engine.settings.model == "all"

        # Phase 2: Active #3 at 7d=55% (< 88%) during Fable exhaustion -> stays put on normal 30s cadence!
        now_ref[0] += 300.0
        src._next_tick_at = 0.0
        switched2 = src.evaluate_autoswitch()
        assert switched2 is None
        assert sw.active == "3"
        assert src._alert is None
        rem = src.next_tick_in()
        assert rem is not None and rem <= 45.0, f"expected ~30s cadence, got {rem}"

        # Phase 3: Active #3 burns up to 7d=89% (>= 88% weekly threshold) while Fable=100% fleet-wide.
        # Must proactively switch 3 -> 9 (7d=55%) BEFORE hitting 100%!
        usage_map["3"] = _u(89.0, 100.0)
        now_ref[0] += 300.0
        src._next_tick_at = 0.0
        switched3 = src.evaluate_autoswitch()
        assert switched3 == "d.yag", f"expected proactive switch to #9 d.yag, got {switched3!r}"
        assert sw.active == "9"
        assert src.scoped_fallback_models() == ("Fable",)

        # Phase 4: Fable resets on #2 at 21:00 UTC -> fallback auto-disengages, model="all" restored,
        # Active #9 (Fable=100%) immediately switches 9 -> 2 (Fable=0%)!
        now_ref[0] += 11 * 3600.0
        usage_map["2"] = _u(58.0, 0.0, f_reset=_iso(now_ref[0] + 7 * 86400.0))
        for k in ("3", "5", "7", "9", "10"):
            usage_map[k]["scoped"][0]["resets_at"] = _iso(now_ref[0] + 24 * 3600.0)
        src._next_tick_at = 0.0
        switched4 = src.evaluate_autoswitch()
        assert switched4 == "vlad", f"expected recovery switch to #2 vlad, got {switched4!r}"
        assert sw.active == "2"
        assert src.scoped_fallback_models() == ()

        # Phase 5: True all-exhausted (EVERY seat has BOTH 7d=100% AND Fable=100%).
        for k in usage_map:
            usage_map[k] = _u(100.0, 100.0, f_reset=_iso(now_ref[0] + 5 * 3600.0))
        now_ref[0] += 300.0
        src._next_tick_at = 0.0
        switched5 = src.evaluate_autoswitch()
        assert switched5 is None
        assert src.scoped_fallback_models() == ()
        alert5 = src._alert
        assert alert5 is not None and alert5[0] == ALERT_ALL_EXHAUSTED, alert5


def test_boundary_tick_post_escalation_fallback_retry() -> None:
    try:
        from claude_swap.autoswitch import AutoSwitchEngine
        from claude_swap.settings import AutoSwitchSettings
    except ImportError:
        return

    now_ref = [1_796_295_000.0]
    reset_7d = _iso(now_ref[0] + 86 * 3600.0)
    reset_fable = _iso(now_ref[0] + 10 * 3600.0)

    def _u(sd: float, fable: float) -> dict[str, Any]:
        return {
            "seven_day": {"pct": sd, "resets_at": reset_7d},
            "scoped": [{"name": "Fable", "pct": fable, "resets_at": reset_fable}],
        }

    # Pre-tick store thinks #3 still has Fable=95%; escalation fetch discovers #3 just hit 100%!
    usage_map = {
        "3": _u(55.0, 95.0),
        "10": _u(100.0, 100.0),
    }

    def _on_fetch(_sw: Any, fetch: set[str]) -> None:
        if "3" in fetch:
            usage_map["3"]["scoped"][0]["pct"] = 100.0

    with tempfile.TemporaryDirectory() as tmp:
        bdir = Path(tmp)
        sw = _make_fake_engine_switcher(
            usage_by_slot=usage_map,
            active_slot="10",
            switchable=["3", "10"],
            now_ref=now_ref,
            backup_dir=bdir,
            on_fetch=_on_fetch,
        )
        policy = AutoSwitchSettings(
            threshold=85.0,
            weekly_threshold=88.0,
            cooldown_seconds=120.0,
            hysteresis_pct=10.0,
            model="all",
            interval_seconds=30.0,
        )
        engine = AutoSwitchEngine(
            sw,
            policy,
            lambda _ev: None,
            state_path=bdir / "autoswitch_state.json",
            clock=lambda: now_ref[0],
        )
        rows = (
            _row(3, "podol", seven_day_pct=55.0, scoped_windows=(("Fable", 95.0),)),
            _row(10, "ana", is_active=True, seven_day_pct=100.0, scoped_windows=(("Fable", 100.0),)),
        )
        src = _attach_engine_to_source(engine, rows=rows, now_ref=now_ref)

        switched = src.evaluate_autoswitch()
        assert switched == "podol", f"boundary retry should switch 10 -> 3 immediately, got {switched!r}"
        assert sw.active == "3"
        assert src.scoped_fallback_models() == ("Fable",)
        assert src._alert is None, src._alert


# ---------------------------------------------------------------------------
# 6. Manual hold & Thinking Guard respect scoped fallback
# ---------------------------------------------------------------------------


def test_manual_hold_and_thinking_guard_respect_scoped_fallback() -> None:
    now = 1_796_295_000.0
    future_fable = _iso(now + 10 * 3600.0)
    future_7d = _iso(now + 80 * 3600.0)

    snap_5 = SimpleNamespace(
        active_number="5",
        accounts=(
            SimpleNamespace(
                number="5",
                usage=SimpleNamespace(
                    last_good={
                        "seven_day": {"pct": 60.0, "resets_at": future_7d},
                        "scoped": [{"name": "Fable", "pct": 100.0, "resets_at": future_fable}],
                    }
                ),
            ),
        ),
    )
    # Without exclusion, Fable=100% reads as at-limit; with Fable excluded, 7d=60% is NOT at-limit!
    assert accounts_mod._snapshot_active_at_limit(snap_5, now=now) is True
    assert accounts_mod._snapshot_active_at_limit(snap_5, now=now, exclude_scoped=("Fable",)) is False

    # Active at 7d=100% + Fable=100% STILL reads as at-limit even with Fable excluded!
    snap_10 = SimpleNamespace(
        active_number="10",
        accounts=(
            SimpleNamespace(
                number="10",
                usage=SimpleNamespace(
                    last_good={
                        "seven_day": {"pct": 100.0, "resets_at": future_7d},
                        "scoped": [{"name": "Fable", "pct": 100.0, "resets_at": future_fable}],
                    }
                ),
            ),
        ),
    )
    assert accounts_mod._snapshot_active_at_limit(snap_10, now=now, exclude_scoped=("Fable",)) is True

    # Thinking Guard holds a busy turn at 7d=89% while Fable=100% is excluded,
    # instead of treating wk_max=100% as immediate release.
    @dataclasses.dataclass(frozen=True)
    class _FakePolicy:
        threshold: float = 85.0
        weekly_threshold: float | None = 88.0
        model: str | None = "all"

    with tempfile.TemporaryDirectory() as tmp:
        sdir = Path(tmp) / "sessions"
        sdir.mkdir()
        (sdir / "99999.json").write_text(
            json.dumps(
                {
                    "pid": os.getpid(),
                    "sessionId": "sess-1",
                    "cwd": tmp,
                    "name": "tab-1",
                    "status": "busy",
                    "kind": "interactive",
                    "startedAt": int(time.time() * 1000),
                }
            ),
            encoding="utf-8",
        )
        with _sessions_dir(sdir):
            src = accounts_mod.SwapAccountSource.__new__(accounts_mod.SwapAccountSource)
            src._lock = threading.Lock()
            src._log = accounts_mod.LOGGER
            src._settings_obj = {"belkins_thinking_guard": True}
            src._sentinels = {}
            src._guard_hold_started_at = 0.0
            src._handoff_armed = False
            src._bypass_guard_once = False
            src._fable_burn = {}
            src._rows_cache = (
                _row(5, "calloway", is_active=True, five_hour_pct=20.0, seven_day_pct=89.0, scoped_windows=(("Fable", 100.0),)),
            )
            src._snapshot = None
            engine = SimpleNamespace(settings=_FakePolicy())

            pol = src._thinking_guard_policy(engine, engine.settings, exclude_scoped=("Fable",))
            assert pol is not None and pol.weekly_threshold > 89.0, pol
            assert src._handoff_armed is True

            # Local limit-hit wakeup STILL bypasses Thinking Guard immediately.
            src._bypass_guard_once = True
            pol_bypass = src._thinking_guard_policy(engine, engine.settings, exclude_scoped=("Fable",))
            assert pol_bypass is None or pol_bypass.weekly_threshold <= 88.0, pol_bypass
            assert src._handoff_armed is False


# ---------------------------------------------------------------------------
# 7. CI-safe fallback without real claude_swap installed
# ---------------------------------------------------------------------------


def test_ci_rows_only_scoped_fallback_override() -> None:
    now_ref = [1_796_295_000.0]
    rows = tuple(_live_screenshot_rows(now_ref[0]))

    @dataclasses.dataclass(frozen=True)
    class _Policy:
        threshold: float = 85.0
        weekly_threshold: float | None = 88.0
        model: str | None = "all"
        interval_seconds: float = 30.0

    seen_models: list[tuple[tuple[str, ...], str | None]] = []

    class _MinimalEngine:
        def __init__(self) -> None:
            self.settings = _Policy()
            self._models = ("all",)
            self._model_check_done = False
            self.switcher = SimpleNamespace()
            self.on_event = lambda _ev: None

        def tick(self) -> int:
            seen_models.append((tuple(self._models), self.settings.model))
            return 2

    engine = _MinimalEngine()
    src = _attach_engine_to_source(engine, rows=rows, now_ref=now_ref)
    src.evaluate_autoswitch()

    assert seen_models == [((), None)], seen_models
    assert engine._models == ("all",)
    assert engine.settings.model == "all"
    assert src.scoped_fallback_models() == ("Fable",)


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


def main() -> int:
    tests = [
        test_fleet_exhausted_scoped_models_detection,
        test_harvest_best_slot_two_pass_scoped_fallback,
        test_switch_best_harvest_uses_5h_7d_fallback_when_fable_exhausted,
        test_evaluate_autoswitch_real_engine_full_lifecycle,
        test_boundary_tick_post_escalation_fallback_retry,
        test_manual_hold_and_thinking_guard_respect_scoped_fallback,
        test_ci_rows_only_scoped_fallback_override,
    ]
    failed = 0
    for fn in tests:
        try:
            fn()
            print(f"PASS {fn.__name__}")
        except Exception:
            failed += 1
            print(f"FAIL {fn.__name__}")
            traceback.print_exc()
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
