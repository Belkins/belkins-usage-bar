"""Unit tests for claude-swap v1.3.0 compatibility in ``cc_usage_widget.accounts``.

Covers every P0/P1/P2 adaptation for claude-swap v1.3.0:
  1. ``_TESTED_CLAUDE_SWAP_PREFIX`` accepting ``1.3.x`` with zero startup warnings
     and clean ``_import_backend`` wiring of ``oauth.window_reset_passed``,
     ``settings.settings_write_path``, and ``switcher.sentinel_note`` with
     ``claude_swap.menubar._rolled_weekly_window`` completely absent.
  2. ``oauth.window_reset_passed`` adoption in ``_build_row`` (plus ``_reset_passed``
     fallback on ``<1.3`` and non-dict ``Mapping`` safety).
  3. All 5 post-reset raw-percentage guards (``expired_windows`` /
     ``window_reset_passed``) now that v1.3 no longer rolls weekly pct to ``0%``:
       - ``harvest_best_slot`` (and ``_row_weekly_reset_label``)
       - ``_pace_ahead``
       - ``_snapshot_active_at_limit``
       - ``_record_fable_samples_from_snapshot`` & ``fable_burn_eta_minutes``
       - ``_thinking_guard_policy`` & ``_FableGuardSwitcher._order_candidates_for_tiebreak``
  4. 0-byte / whitespace-only ``settings.local.json`` (``touch settings.local.json``
     opt-in per upstream #494) handled cleanly on all read/write paths while still
     refusing genuinely corrupt JSON.
  5. ``switcher.sentinel_note(sentinel, slot)`` delegation for slot-targeted
     ``cswap login <N>`` remedies, with ``<1.3`` fallback.
  6. v1.3 blind/rate-limited autoswitch events: ``active-usage-stale``,
     ``no-verified-target`` (including ``read Nm ago`` episode dedupe),
     ``active-usage-refreshed``, and ``SwitchEvent(trigger="active-stale")``.

Run directly (works with both bare ``python3 -W error`` and the ``claude-swap`` venv)::

    CC_USAGE_WIDGET_NO_REVEAL=1 python3 -W error tests/test_cswap_v13_accounts.py
"""

from __future__ import annotations

import contextlib
import dataclasses
import datetime as dt
import importlib.metadata
import json
import logging
import os
import sys
import tempfile
import time
import traceback
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType, ModuleType, SimpleNamespace
from typing import Any, Iterator

os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cc_usage_widget import accounts as accounts_mod  # noqa: E402
from cc_usage_widget.contracts import ALERT_NO_TARGET, AccountRow  # noqa: E402


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


@contextlib.contextmanager
def _fake_modules(overrides: dict[str, ModuleType | None]) -> Iterator[None]:
    """Temporarily inject/block entries in ``sys.modules``."""
    saved: dict[str, Any] = {}
    missing = object()
    for name, mod in overrides.items():
        saved[name] = sys.modules.get(name, missing)
        sys.modules[name] = mod  # type: ignore[assignment]
    try:
        yield
    finally:
        for name, orig in saved.items():
            if orig is missing:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = orig


class _ListHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


def _iso_utc(epoch: float) -> str:
    return dt.datetime.fromtimestamp(epoch, tz=dt.timezone.utc).isoformat()


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _upstream_window_reset_passed(window: dict | None, now: float | None = None) -> bool:
    """Exact replica of claude-swap 1.3.0 ``oauth.window_reset_passed``."""
    if not isinstance(window, dict) or not window.get("resets_at"):
        return False
    now_utc = (
        dt.datetime.now(dt.timezone.utc)
        if now is None
        else dt.datetime.fromtimestamp(now, tz=dt.timezone.utc)
    )
    try:
        return dt.datetime.fromisoformat(window["resets_at"]) <= now_utc
    except (ValueError, TypeError):
        return False


def _snap_account(
    slot: int,
    *,
    alias: str = "",
    is_active: bool = False,
    last_good: dict[str, Any] | None = None,
    fetched_at: float | None = None,
    sentinel: str | None = None,
    last_error: str | None = None,
    consecutive_failures: int = 0,
) -> Any:
    return SimpleNamespace(
        number=str(slot),
        email=f"synthetic-{slot}@example.invalid",
        alias=alias or f"slot{slot}",
        is_active=is_active,
        switchable=True,
        disabled=False,
        org_name="",
        usage=SimpleNamespace(
            sentinel=sentinel,
            last_good=last_good,
            fetched_at=fetched_at,
            age_s=None,
            last_error=last_error,
            consecutive_failures=consecutive_failures,
        ),
    )


def _row(
    slot: int,
    alias: str,
    *,
    is_active: bool = False,
    five_hour_pct: float | None = 10.0,
    seven_day_pct: float | None = 20.0,
    scoped_windows: tuple[tuple[str, float], ...] = (("Fable", 20.0),),
    seven_day_resets_at: str | None = None,
    scoped_resets_at: tuple[tuple[str, str], ...] = (),
    expired_windows: tuple[str, ...] = (),
    plan_type: str | None = "claude_max_20x",
) -> AccountRow:
    return AccountRow(
        slot=slot,
        alias=alias,
        email=f"synthetic-{slot}@example.invalid",
        is_active=is_active,
        switchable=True,
        disabled=False,
        five_hour_pct=five_hour_pct,
        seven_day_pct=seven_day_pct,
        scoped_windows=scoped_windows,
        seven_day_resets_at=seven_day_resets_at,
        scoped_resets_at=scoped_resets_at,
        expired_windows=expired_windows,
        plan_type=plan_type,
    )


# ---------------------------------------------------------------------------
# 1. Version 1.3.x prefix & zero-warning _import_backend without _rolled_weekly_window
# ---------------------------------------------------------------------------


def test_v13_prefix_and_backend_import_zero_warnings() -> None:
    for ver in ("1.3.0", "1.3.1", "1.3.9"):
        assert ver.startswith(accounts_mod._TESTED_CLAUDE_SWAP_PREFIX), ver
    assert not "2.0.0".startswith(accounts_mod._TESTED_CLAUDE_SWAP_PREFIX)

    with tempfile.TemporaryDirectory() as tmp:
        bdir = Path(tmp)
        pkg = ModuleType("claude_swap")
        mod_auto = ModuleType("claude_swap.autoswitch")
        mod_auto.STATE_FILENAME = "autoswitch_state.json"  # type: ignore[attr-defined]
        mod_auto.AutoSwitchEngine = object  # type: ignore[attr-defined]
        mod_oauth = ModuleType("claude_swap.oauth")
        mod_oauth.fresh_reset_strings = lambda _w: None  # type: ignore[attr-defined]
        mod_oauth.window_reset_passed = _upstream_window_reset_passed  # type: ignore[attr-defined]
        mod_settings = ModuleType("claude_swap.settings")
        mod_settings.SETTINGS_SCHEMA_VERSION = 1  # type: ignore[attr-defined]
        mod_settings.atomic_write_json = _write_json  # type: ignore[attr-defined]
        mod_settings.load_settings = lambda _d: SimpleNamespace(threshold=85.0, strategy="best")  # type: ignore[attr-defined]
        mod_settings.settings_path = lambda d: Path(d) / "settings.json"  # type: ignore[attr-defined]
        mod_settings.settings_write_path = lambda d: Path(d) / "settings.local.json"  # type: ignore[attr-defined]
        mod_snap = ModuleType("claude_swap.snapshot_source")
        mod_snap.SnapshotSource = lambda sw: SimpleNamespace(switcher=sw)  # type: ignore[attr-defined]
        mod_sw = ModuleType("claude_swap.switcher")
        mod_sw.SENTINEL_NOTES = {  # type: ignore[attr-defined]
            "re-login needed": "re-login needed — refresh token dead; run: cswap login"
        }
        mod_sw.sentinel_note = (  # type: ignore[attr-defined]
            lambda s, n=None: (
                f"{mod_sw.SENTINEL_NOTES[s]} {n}"
                if s == "re-login needed" and n is not None
                else mod_sw.SENTINEL_NOTES.get(s, s)
            )
        )
        mod_sw.ClaudeAccountSwitcher = lambda: SimpleNamespace(backup_dir=bdir)  # type: ignore[attr-defined]
        # v1.3.0 menubar has NO `_rolled_weekly_window`!
        mod_mb = ModuleType("claude_swap.menubar")

        overrides: dict[str, ModuleType | None] = {
            "claude_swap": pkg,
            "claude_swap.autoswitch": mod_auto,
            "claude_swap.oauth": mod_oauth,
            "claude_swap.settings": mod_settings,
            "claude_swap.snapshot_source": mod_snap,
            "claude_swap.switcher": mod_sw,
            "claude_swap.menubar": mod_mb,
        }
        handler = _ListHandler()
        accounts_mod.LOGGER.addHandler(handler)
        orig_version = importlib.metadata.version
        try:
            with _fake_modules(overrides):
                importlib.metadata.version = lambda _name: "1.3.0"  # type: ignore[assignment]
                backend = accounts_mod._import_backend(SimpleNamespace(backup_dir=bdir))
                assert backend.window_reset_passed is _upstream_window_reset_passed
                assert backend.roll_weekly is accounts_mod._identity_roll
                assert backend.settings_write_path is not None
                assert backend.settings_write_path(bdir) == bdir / "settings.local.json"
                assert backend.sentinel_note is not None
                assert backend.sentinel_note("re-login needed", "2").endswith("cswap login 2")
                warns = [r.getMessage() for r in handler.records if r.levelno >= logging.WARNING]
                assert not warns, f"unexpected warning for claude-swap 1.3.0: {warns}"
        finally:
            importlib.metadata.version = orig_version
            accounts_mod.LOGGER.removeHandler(handler)

        # If real claude-swap 1.3.x is installed in this interpreter, verify zero live warnings too.
        try:
            real_ver = importlib.metadata.version("claude-swap")
        except importlib.metadata.PackageNotFoundError:
            real_ver = None
        if real_ver and real_ver.startswith("1.3."):
            live_handler = _ListHandler()
            accounts_mod.LOGGER.addHandler(live_handler)
            try:
                live_backend = accounts_mod._import_backend(SimpleNamespace(backup_dir=bdir))
                assert callable(live_backend.window_reset_passed)
                assert callable(live_backend.sentinel_note)
                assert callable(live_backend.settings_write_path)
                live_warns = [
                    r.getMessage() for r in live_handler.records if r.levelno >= logging.WARNING
                ]
                assert not live_warns, f"live claude-swap {real_ver} emitted warnings: {live_warns}"
            finally:
                accounts_mod.LOGGER.removeHandler(live_handler)


# ---------------------------------------------------------------------------
# 2. window_reset_passed adoption in _build_row & non-dict Mapping guard
# ---------------------------------------------------------------------------


def test_window_reset_passed_in_build_row_and_mapping_guard() -> None:
    now = time.time()
    past = _iso_utc(now - 3600.0)
    future = _iso_utc(now + 3600.0)

    calls: list[tuple[dict[str, Any], float | None]] = []

    def _spy_reset_passed(window: dict | None, ts: float | None = None) -> bool:
        if isinstance(window, dict):
            calls.append((window, ts))
        return _upstream_window_reset_passed(window, ts)

    backend = SimpleNamespace(
        roll_weekly=accounts_mod._identity_roll,
        window_reset_passed=_spy_reset_passed,
        fresh_reset_strings=lambda _w: None,
        sentinel_notes={},
    )

    # Non-dict Mapping (e.g. MappingProxyType) is converted to dict for upstream checker
    proxy_past: Mapping[str, Any] = MappingProxyType({"pct": 100.0, "resets_at": past})
    proxy_future: Mapping[str, Any] = MappingProxyType({"pct": 50.0, "resets_at": future})
    assert accounts_mod._window_reset_passed(proxy_past, now, backend) is True
    assert accounts_mod._window_reset_passed(proxy_future, now, backend) is False
    assert len(calls) == 2

    # Fallback when backend has no window_reset_passed (<1.3)
    assert accounts_mod._window_reset_passed({"pct": 100.0, "resets_at": past}, now, None) is True
    assert accounts_mod._window_reset_passed({"pct": 50.0, "resets_at": future}, now, None) is False

    # End-to-end _build_rows: expired weekly & Fable retain raw pct AND land in expired_windows
    src = accounts_mod.SwapAccountSource(settings={"autoswitch_enabled": False})
    src._backend = backend  # type: ignore[assignment]
    acc = _snap_account(
        1,
        alias="max-seat",
        is_active=True,
        fetched_at=now - 7200.0,
        last_good={
            "five_hour": {"pct": 12.0, "resets_at": future},
            "seven_day": {"pct": 100.0, "resets_at": past},
            "scoped": [{"name": "Fable", "pct": 100.0, "resets_at": past}],
        },
    )
    rows = src._build_rows(SimpleNamespace(active_number="1", accounts=(acc,)))
    assert len(rows) == 1
    row = rows[0]
    assert row.five_hour_pct == 12.0
    assert row.seven_day_pct == 100.0
    assert row.scoped_windows == (("Fable", 100.0),)
    assert "five_hour" not in row.expired_windows
    assert "seven_day" in row.expired_windows
    assert "Fable" in row.expired_windows


# ---------------------------------------------------------------------------
# 3. Post-reset raw-percentage guards (all 5 spots)
# ---------------------------------------------------------------------------


def test_harvest_best_slot_ignores_expired_100_pct_windows() -> None:
    now = time.time()
    future_40h = _iso_utc(now + 40 * 3600.0)
    past_2h = _iso_utc(now - 2 * 3600.0)

    # Case A: Slot 1 had 100% across all windows, all expired (window reset!)
    # Slot 2 is live at 96%. Slot 1 MUST NOT be excluded as >= 100%, and MUST win!
    reset_all = _row(
        1,
        "reset-seat",
        five_hour_pct=100.0,
        seven_day_pct=100.0,
        scoped_windows=(("Fable", 100.0),),
        seven_day_resets_at=past_2h,
        scoped_resets_at=(("Fable", past_2h),),
        expired_windows=("five_hour", "seven_day", "Fable"),
    )
    nearly_full = _row(
        2,
        "tight-seat",
        five_hour_pct=96.0,
        seven_day_pct=96.0,
        scoped_windows=(("Fable", 96.0),),
        seven_day_resets_at=future_40h,
        scoped_resets_at=(("Fable", future_40h),),
    )
    pick_a = accounts_mod.harvest_best_slot([nearly_full, reset_all], models=("all",), now=now)
    assert pick_a is not None and pick_a.slot == 1, pick_a

    # Case B: Only Fable expired (100% -> treated as 0%), 5h/7d live low -> beats live 80% peer
    fable_reset = _row(
        3,
        "fable-reset",
        five_hour_pct=10.0,
        seven_day_pct=15.0,
        scoped_windows=(("Fable", 100.0),),
        seven_day_resets_at=future_40h,
        scoped_resets_at=(("Fable", past_2h),),
        expired_windows=("Fable",),
    )
    mid_peer = _row(
        4,
        "mid-peer",
        five_hour_pct=70.0,
        seven_day_pct=80.0,
        scoped_windows=(("Fable", 80.0),),
    )
    pick_b = accounts_mod.harvest_best_slot([mid_peer, fable_reset], models=("all",), now=now)
    assert pick_b is not None and pick_b.slot == 3, pick_b

    # Case C: Live (non-expired) 100% Fable is STILL excluded!
    live_exhausted = _row(
        5,
        "live-full",
        five_hour_pct=5.0,
        seven_day_pct=10.0,
        scoped_windows=(("Fable", 100.0),),
        expired_windows=(),
    )
    pick_c = accounts_mod.harvest_best_slot([live_exhausted], models=("all",), now=now)
    assert pick_c is None, pick_c

    # _row_weekly_reset_label skips expired 7d reset and falls back to live Fable reset
    mixed_reset = _row(
        6,
        "mixed-reset",
        seven_day_resets_at=past_2h,
        scoped_resets_at=(("Fable", future_40h),),
        expired_windows=("seven_day",),
    )
    assert accounts_mod._row_weekly_reset_label(mixed_reset) == future_40h
    assert accounts_mod._row_weekly_reset_label(reset_all) is None


def test_pace_ahead_skips_expired_windows() -> None:
    now = time.time()
    past = _iso_utc(now - 3600.0)
    future = _iso_utc(now + 4 * 86400.0)

    pace_calls: list[dict[str, Any]] = []
    mod_pace = ModuleType("claude_swap.pace")

    def _fake_compute_pace(window: dict[str, Any], *, fetched_at: float) -> Any:
        pace_calls.append(dict(window))
        return SimpleNamespace(ahead=True)

    mod_pace.compute_pace = _fake_compute_pace  # type: ignore[attr-defined]
    pkg_cs = ModuleType("claude_swap")
    pkg_cs.pace = mod_pace  # type: ignore[attr-defined]
    entry = SimpleNamespace(fetched_at=now - 600.0)
    seven_past = {"pct": 95.0, "resets_at": past}
    fable_past = {"name": "Fable", "pct": 100.0, "resets_at": past}
    opus_future = {"name": "Opus", "pct": 70.0, "resets_at": future}

    with _fake_modules({"claude_swap": pkg_cs, "claude_swap.pace": mod_pace}):
        # Direct call with no expired_windows arg still skips past resets_at via _window_reset_passed!
        res = accounts_mod._pace_ahead(
            entry,
            seven_past,
            [("Fable", fable_past), ("Opus", opus_future)],
            now=now,
        )
        assert res == (("Opus", True),), res
        assert len(pace_calls) == 1 and pace_calls[0]["name"] == "Opus"

        # Explicit expired_windows also skips even if resets_at is absent/future
        pace_calls.clear()
        res2 = accounts_mod._pace_ahead(
            entry,
            {"pct": 90.0, "resets_at": future},
            [("Opus", opus_future)],
            now=now,
            expired_windows=("seven_day", "Opus"),
        )
        assert res2 == (), res2
        assert not pace_calls

        # End-to-end through _build_rows on v1.3 backend
        src = accounts_mod.SwapAccountSource(settings={"autoswitch_enabled": False})
        src._backend = SimpleNamespace(  # type: ignore[assignment]
            roll_weekly=accounts_mod._identity_roll,
            window_reset_passed=_upstream_window_reset_passed,
            fresh_reset_strings=lambda _w: None,
            sentinel_notes={},
        )
        acc = _snap_account(
            1,
            is_active=True,
            fetched_at=now - 600.0,
            last_good={
                "seven_day": seven_past,
                "scoped": [fable_past, opus_future],
            },
        )
        built = src._build_rows(SimpleNamespace(active_number="1", accounts=(acc,)))
        assert built[0].pace_ahead == (("Opus", True),), built[0].pace_ahead


def test_snapshot_active_at_limit_ignores_expired_windows() -> None:
    now = time.time()
    past = _iso_utc(now - 600.0)
    future = _iso_utc(now + 3600.0)

    snap_expired = SimpleNamespace(
        active_number="1",
        accounts=(
            _snap_account(
                1,
                is_active=True,
                last_good={
                    "five_hour": {"pct": 100.0, "resets_at": past},
                    "seven_day": {"pct": 99.5, "resets_at": past},
                    "scoped": [{"name": "Fable", "pct": 100.0, "resets_at": past}],
                },
            ),
        ),
    )
    assert accounts_mod._snapshot_active_at_limit(snap_expired, now=now) is False

    snap_live_fable = SimpleNamespace(
        active_number="1",
        accounts=(
            _snap_account(
                1,
                is_active=True,
                last_good={
                    "five_hour": {"pct": 10.0, "resets_at": future},
                    "seven_day": {"pct": 100.0, "resets_at": past},
                    "scoped": [{"name": "Fable", "pct": 99.2, "resets_at": future}],
                },
            ),
        ),
    )
    assert accounts_mod._snapshot_active_at_limit(snap_live_fable, now=now) is True

    # Bool pct must never be coerced to 1.0 or raise
    snap_bool = SimpleNamespace(
        active_number="1",
        accounts=(
            _snap_account(
                1,
                is_active=True,
                last_good={"five_hour": {"pct": True, "resets_at": future}},
            ),
        ),
    )
    assert accounts_mod._snapshot_active_at_limit(snap_bool, now=now) is False


def test_record_fable_samples_and_eta_skip_expired_windows() -> None:
    now = time.time()
    past = _iso_utc(now - 3600.0)
    future = _iso_utc(now + 5 * 86400.0)

    backend = SimpleNamespace(
        roll_weekly=accounts_mod._identity_roll,
        window_reset_passed=_upstream_window_reset_passed,
    )
    src = accounts_mod.SwapAccountSource(settings={"autoswitch_enabled": False})

    # Two live samples establish a known EWMA rate (10% over 1 min = 10.0 %/min)
    snap1 = SimpleNamespace(
        active_number="1",
        accounts=(
            _snap_account(
                1,
                is_active=True,
                fetched_at=now - 120.0,
                last_good={"scoped": [{"name": "Fable", "pct": 50.0, "resets_at": future}]},
            ),
        ),
    )
    snap2 = SimpleNamespace(
        active_number="1",
        accounts=(
            _snap_account(
                1,
                is_active=True,
                fetched_at=now - 60.0,
                last_good={"scoped": [{"name": "Fable", "pct": 60.0, "resets_at": future}]},
            ),
        ),
    )
    src._record_fable_samples_from_snapshot(snap1, now=now - 120.0, backend=backend)
    src._record_fable_samples_from_snapshot(snap2, now=now - 60.0, backend=backend)
    rate_before = src.fable_burn_rate_pct_per_min(1)
    assert rate_before is not None and abs(rate_before - 10.0) < 0.01, rate_before

    # Now an expired 100% Fable window arrives — MUST be skipped so burn velocity isn't corrupted!
    snap_expired = SimpleNamespace(
        active_number="1",
        accounts=(
            _snap_account(
                1,
                is_active=True,
                fetched_at=now,
                last_good={"scoped": [{"name": "Fable", "pct": 100.0, "resets_at": past}]},
            ),
        ),
    )
    src._record_fable_samples_from_snapshot(snap_expired, now=now, backend=backend)
    assert src.fable_burn_rate_pct_per_min(1) == rate_before
    assert src._fable_burn[1].last_pct == 60.0

    # fable_burn_eta_minutes uses _row_live_fable_pct on _rows_cache (doesn't read expired 100% as 0.0m ETA)
    expired_row = _row(
        1,
        "slot1",
        is_active=True,
        scoped_windows=(("Fable", 100.0),),
        expired_windows=("Fable",),
    )
    with src._lock:
        src._rows_cache = (expired_row,)
        src._snapshot = snap_expired
        src._rows_cache_snapshot = snap_expired
    # Falls back to last live sample (60%, remaining 40% / 10%/min = 4.0 min), NOT 0.0 min!
    eta = src.fable_burn_eta_minutes(1)
    assert eta == 4.0, eta


def test_thinking_guard_and_tiebreak_ignore_expired_windows() -> None:
    @dataclasses.dataclass
    class _Policy:
        threshold: float = 85.0
        weekly_threshold: float | None = 88.0

    with tempfile.TemporaryDirectory() as tmp:
        sess_dir = Path(tmp) / "sessions"
        sess_dir.mkdir()
        pid = os.getpid()
        (sess_dir / f"{pid}.json").write_text(
            json.dumps(
                {
                    "pid": pid,
                    "kind": "interactive",
                    "status": "busy",
                    "statusUpdatedAt": int(time.time() * 1000),
                }
            ),
            encoding="utf-8",
        )
        old_env = os.environ.get("CC_USAGE_WIDGET_SESSIONS_DIR")
        os.environ["CC_USAGE_WIDGET_SESSIONS_DIR"] = str(sess_dir)
        try:
            # 1) _thinking_guard_policy: active has 96%/97%/98% ALL EXPIRED -> treated as 0%
            #    so busy guard treats it as below-normal (NOT over_normal, NOT bailing out at >=94%)!
            src = accounts_mod.SwapAccountSource(settings={"belkins_thinking_guard": True})
            expired_active = _row(
                1,
                "active-reset",
                is_active=True,
                five_hour_pct=96.0,
                seven_day_pct=97.0,
                scoped_windows=(("Fable", 98.0),),
                expired_windows=("five_hour", "seven_day", "Fable"),
            )
            with src._lock:
                src._rows_cache = (expired_active,)
            eng = SimpleNamespace(settings=_Policy())
            guarded = src._thinking_guard_policy(eng, _Policy())
            # Below-normal busy session raises threshold to busy_5h_cap (93.0) without arming handoff
            assert guarded is not None and guarded.threshold == 93.0, guarded
            assert src.has_armed_handoff() is False

            # Contrast: same percentages NOT expired -> bails out (returns None, does not hold)
            live_high_active = _row(
                1,
                "active-hot",
                is_active=True,
                five_hour_pct=96.0,
                seven_day_pct=97.0,
                scoped_windows=(("Fable", 98.0),),
                expired_windows=(),
            )
            with src._lock:
                src._rows_cache = (live_high_active,)
            assert src._thinking_guard_policy(eng, _Policy()) is None
        finally:
            if old_env is None:
                os.environ.pop("CC_USAGE_WIDGET_SESSIONS_DIR", None)
            else:
                os.environ["CC_USAGE_WIDGET_SESSIONS_DIR"] = old_env

    # 2) _FableGuardSwitcher._order_candidates_for_tiebreak: same-org bonus applies when
    #    a candidate's high 5h/7d percentages are expired (so real usage is reset, <88%/<95%)
    src_tb = accounts_mod.SwapAccountSource(settings={"belkins_fable_guard": True})
    src_tb._identities_for_guard = lambda _b=None: {  # type: ignore[method-assign]
        1: ("a@example.invalid", "org-same"),
        2: ("b@example.invalid", "org-other"),
        3: ("c@example.invalid", "org-same"),
    }
    r1 = _row(1, "active", is_active=True, five_hour_pct=90.0, seven_day_pct=50.0)
    r2 = _row(2, "other-org", five_hour_pct=10.0, seven_day_pct=10.0)
    r3_expired = _row(
        3,
        "same-org-reset",
        five_hour_pct=95.0,
        seven_day_pct=99.0,
        scoped_windows=(("Fable", 100.0),),
        expired_windows=("five_hour", "seven_day", "Fable"),
    )
    guard = accounts_mod._FableGuardSwitcher(SimpleNamespace(), src_tb)
    ordered = guard._order_candidates_for_tiebreak(
        ["1", "2", "3"], {"1": r1, "2": r2, "3": r3_expired}, r1
    )
    assert ordered == ["1", "3", "2"], ordered


# ---------------------------------------------------------------------------
# 4. 0-byte & whitespace-only settings.local.json (#494)
# ---------------------------------------------------------------------------


def test_zero_byte_settings_local_json_reads_and_writes() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        bdir = Path(tmp)
        base_settings = bdir / "settings.json"
        local_settings = bdir / "settings.local.json"
        _write_json(
            base_settings,
            {"autoswitch": {"enabled": True, "threshold": 85.0, "strategy": "best"}},
        )
        # Upstream #494 opt-in: `touch settings.local.json` -> 0 bytes!
        local_settings.write_text("", encoding="utf-8")

        src = accounts_mod.SwapAccountSource(settings={"autoswitch_enabled": False})
        src._backend = SimpleNamespace(  # type: ignore[assignment]
            backup_dir=bdir,
            switcher=SimpleNamespace(clear_poll_policy_inputs=lambda: None),
            settings_path=lambda d: Path(d) / "settings.json",
            settings_write_path=lambda d: Path(d) / "settings.local.json",
            write_json=_write_json,
            load_policy=lambda _d: SimpleNamespace(threshold=85.0, strategy="best"),
            engine_cls=object,
            schema_version=1,
        )

        # 1) Reading enabled & merged section succeeds with zero error, falling back to base
        assert src.autoswitch_enabled() is True
        assert src.last_error is None, src.last_error
        merged = accounts_mod._read_merged_autoswitch_section(base_settings)
        assert merged.get("enabled") is True and merged.get("threshold") == 85.0, merged

        # 2) Writing enabled into 0-byte settings.local.json succeeds & leaves base untouched
        base_before = base_settings.read_text(encoding="utf-8")
        src.set_autoswitch_enabled(False)
        assert src.autoswitch_enabled() is False
        assert base_settings.read_text(encoding="utf-8") == base_before
        assert json.loads(local_settings.read_text(encoding="utf-8"))["autoswitch"]["enabled"] is False

        # 3) Whitespace-only settings.local.json works for set_autoswitch_threshold
        local_settings.write_text("  \n\t ", encoding="utf-8")
        mod_settings = ModuleType("claude_swap.settings")
        mod_settings.SETTING_SPECS = {  # type: ignore[attr-defined]
            "autoswitch.threshold": SimpleNamespace(lo=40.0, hi=99.9),
            "autoswitch.weeklyThreshold": SimpleNamespace(lo=50.0, hi=99.9),
        }
        mod_settings.AUTOSWITCH_STRATEGIES = (  # type: ignore[attr-defined]
            "best",
            "weekly-first",
            "consume-first",
            "priority-consume-first",
        )
        mod_settings.SETTINGS_SCHEMA_VERSION = 1  # type: ignore[attr-defined]
        mod_settings.settings_path = lambda d: Path(d) / "settings.json"  # type: ignore[attr-defined]
        mod_settings.settings_write_path = lambda d: Path(d) / "settings.local.json"  # type: ignore[attr-defined]
        mod_settings.atomic_write_json = _write_json  # type: ignore[attr-defined]

        with _fake_modules({"claude_swap.settings": mod_settings}):
            assert src.set_autoswitch_threshold(42.0) is True
            assert json.loads(local_settings.read_text(encoding="utf-8"))["autoswitch"]["threshold"] == 42.0

            # 4) set_autoswitch_strategy on freshly touched 0-byte settings.local.json
            local_settings.write_text("", encoding="utf-8")
            ok, msg = accounts_mod.set_autoswitch_strategy("weekly-first", backup_dir=bdir)
            assert ok is True, msg
            assert (
                json.loads(local_settings.read_text(encoding="utf-8"))["autoswitch"]["strategy"]
                == "weekly-first"
            )

        # 5) _seed_default_model_policy on 0-byte settings.local.json
        local_settings.write_text("", encoding="utf-8")
        assert accounts_mod._seed_default_model_policy(local_settings, _write_json) is True
        seeded = json.loads(local_settings.read_text(encoding="utf-8"))
        assert seeded["autoswitch"]["model"] == "all", seeded

        # 6) Genuinely corrupt JSON is STILL refused without overwriting!
        local_settings.write_text("{corrupt", encoding="utf-8")
        assert src._update_autoswitch_section({"threshold": 80.0}) is False
        assert local_settings.read_text(encoding="utf-8") == "{corrupt"


# ---------------------------------------------------------------------------
# 5. sentinel_note(sentinel, slot) delegation & fallback (#628)
# ---------------------------------------------------------------------------


def test_sentinel_note_delegation_and_fallback() -> None:
    acc = _snap_account(4, sentinel="re-login needed")
    src = accounts_mod.SwapAccountSource(settings={"autoswitch_enabled": False})

    # v1.3 backend with sentinel_note(sentinel, account_num)
    backend_v13 = SimpleNamespace(
        sentinel_notes={"re-login needed": "re-login needed — refresh token dead; run: cswap login"},
        sentinel_note=lambda s, n=None: (
            f"re-login needed — refresh token dead; run: cswap login {n}"
            if s == "re-login needed" and n is not None
            else s
        ),
    )
    kind, note = src._sentinel_note(acc, backend_v13) or ("", "")
    assert kind == "re-login needed"
    assert note == "re-login needed — refresh token dead; run: cswap login 4", note

    # <1.3 backend without sentinel_note falls back cleanly to sentinel_notes
    backend_v12 = SimpleNamespace(
        sentinel_notes={"re-login needed": "re-login needed — legacy remedy"},
    )
    kind2, note2 = src._sentinel_note(acc, backend_v12) or ("", "")
    assert kind2 == "re-login needed"
    assert note2 == "re-login needed — legacy remedy", note2

    # Raising sentinel_note degrades safely to sentinel_notes
    def _boom(_s: str, _n: Any = None) -> str:
        raise RuntimeError("boom")

    backend_err = SimpleNamespace(
        sentinel_notes={"re-login needed": "fallback-note"},
        sentinel_note=_boom,
    )
    assert src._sentinel_note(acc, backend_err) == ("re-login needed", "fallback-note")


# ---------------------------------------------------------------------------
# 6. v1.3 blind/rate-limited autoswitch events (#588, #620)
# ---------------------------------------------------------------------------


def test_v13_autoswitch_events_blind_stale_refreshed_and_dedupe() -> None:
    # _episode_key collapses rolling "read Nm ago" counters
    k1 = accounts_mod._episode_key(
        "No switch: no-verified-target (5h 70% read 11m ago, usage refresh rate-limited; staying)"
    )
    k2 = accounts_mod._episode_key(
        "No switch: no-verified-target (5h 70% read 47m ago, usage refresh rate-limited; staying)"
    )
    assert k1 == k2, (k1, k2)

    handler = _ListHandler()
    logger = logging.getLogger("test_cswap_v13_events")
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    logger.addHandler(handler)
    try:
        src = accounts_mod.SwapAccountSource(settings={"autoswitch_enabled": True}, logger=logger)
        src._alias_by_slot = {1: "alpha", 2: "beta"}

        # 1) active-usage-stale during unhealthy_ticks countdown -> quiet DEBUG, no alert, no event_log
        ev_stale = SimpleNamespace(
            kind="no-switch",
            reason="active-usage-stale",
            human=lambda: "No switch: active-usage-stale (5h 70% read 11m ago; 1/3 before moving)",
        )
        src._on_engine_event(ev_stale)
        assert src._drain_events() is None
        assert src.recent_events() == ()
        with src._lock:
            assert src._alert is None
        assert not [r for r in handler.records if r.levelno >= logging.WARNING]
        assert any("active-usage-stale" in r.getMessage() for r in handler.records)

        # 2) Repeating no-verified-target across minutes -> ALERT_NO_TARGET, deduped to ONE WARNING!
        handler.records.clear()
        for mins in (11, 12, 13):
            ev_nvt = SimpleNamespace(
                kind="no-switch",
                reason="no-verified-target",
                human=lambda m=mins: (
                    f"No switch: no-verified-target (5h 70% read {m}m ago, "
                    "usage refresh rate-limited; staying: no other account has a recent reading)"
                ),
            )
            src._on_engine_event(ev_nvt)
            src._drain_events()
        with src._lock:
            assert src._alert is not None and src._alert[0] == ALERT_NO_TARGET
        warns = [r for r in handler.records if r.levelno >= logging.WARNING]
        assert len(warns) == 1, [r.getMessage() for r in warns]

        # 3) active-usage-refreshed clears the standing ALERT_NO_TARGET quietly at DEBUG
        handler.records.clear()
        ev_refreshed = SimpleNamespace(
            kind="no-switch",
            reason="active-usage-refreshed",
            human=lambda: "No switch: active-usage-refreshed (read again during this check)",
        )
        src._on_engine_event(ev_refreshed)
        assert src._drain_events() is None
        with src._lock:
            assert src._alert is None
        assert not [r for r in handler.records if r.levelno >= logging.WARNING]
        assert not any("active-usage-refreshed" in line for line in src.recent_events())

        # 4) SwitchEvent(trigger="active-stale") logs INFO, appends event, sets _expect_active
        handler.records.clear()
        src._refresh_after_switch = lambda: None  # type: ignore[method-assign]
        ev_switch = SimpleNamespace(
            kind="switch",
            trigger="active-stale",
            dry_run=False,
            to_ref={"number": 2, "email": "synthetic-2@example.invalid"},
            human=lambda: "Switched Account-1 -> Account-2 (active-stale)",
        )
        src._on_engine_event(ev_switch)
        switched_to = src._drain_events()
        assert switched_to == "beta", switched_to
        with src._lock:
            assert src._expect_active == "2"
            assert src._alert is None
        assert any("active-stale" in line for line in src.recent_events())
        assert any(
            r.levelno == logging.INFO and "active-stale" in r.getMessage()
            for r in handler.records
        )

        # 5) switch_note surfaces leftTrigger="active-stale" cleanly from autoswitch_state.json
        with tempfile.TemporaryDirectory() as tmp:
            bdir = Path(tmp)
            _write_json(
                bdir / "autoswitch_state.json",
                {"lastSwitchAt": time.time() - 60.0, "leftTrigger": "active-stale"},
            )
            src._backend = SimpleNamespace(  # type: ignore[assignment]
                backup_dir=bdir,
                state_filename="autoswitch_state.json",
            )
            note = src.switch_note()
            assert note is not None and "(active-stale)" in note, note
    finally:
        logger.removeHandler(handler)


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
    passed = len(tests) - len(failures)
    print(f"\n{passed} passed, {len(failures)} failed, out of {len(tests)}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
