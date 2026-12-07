"""Standalone verification tests for Track 1:
Zero-Disruption Switching + Coalesced Alerts + Codex Auto-Rotation Parity.

Covers:
  1. ``contracts.py`` shared settings: ``active_stale_hold_under_followers``
     (default ``True``) and ``codex_autoswitch_threshold_pct`` (default ``85``,
     bounded ``50..100``).
  2. ``accounts.py`` ``active-stale`` Follower Guard:
     - Reproduces the live 2026-12-07 12:28:31 UTC bug on the real
       ``claude_swap.autoswitch.AutoSwitchEngine`` (active #3 on ``http-429``
       with 17% Fable / 24% 7d free and 8 unprotected default-profile followers):
       holds across 6+ ticks, freezes ``_unhealthy_ticks``, reports
       ``active_stale_held_followers() == 8``, and logs once at INFO.
     - Immediate bypass on ``notify_local_limit_hit()`` so real rate-limit hits
       always fail over on the very next tick.
     - Preserves real ``proactive`` / ``at-limit`` switches, dead-token
       ``failover``, ``follower_dialog_off`` protection, ``_stop_engine`` reset,
       and bare-Python CI path (no ``claude_swap`` / ``rumps`` imports).
  3. ``notify.py`` coalesced multi-session ``asking`` and ``thinking-dropped``
     notifications:
     - Single-session (``== 1``) behavior stays 100% backward-compatible.
     - Simultaneous ``>= 2`` sessions emit ONE calm coalesced banner per kind,
       commit all individual session keys to the ledger (zero replay across
       restarts or partial resolution), re-arm after full clearance, and leak
       zero paths, branches, PIDs, or session IDs.
  4. ``codex_accounts.py`` Codex multi-account auto-rotation parity:
     - ``codex_autoswitch_summary`` schema, counts, banked credits, zero PII.
     - ``evaluate_codex_autoswitch``: threshold + fallback, perishable
       soonest-reset + banked reset-credit ranking, disabled/relogin/401-tripped
       exclusion, 120s cooldown, 10% anti-flap hysteresis bypassed at >=99%
       hard limit, live default-``CODEX_HOME`` session protection & idle/hard-limit
       escape, atomic 0600 auth switch, and zero PII/token leaks.

Run directly (no ``app.py`` or ``rumps`` required)::

    CC_USAGE_WIDGET_NO_REVEAL=1 ~/.local/share/uv/tools/claude-swap/bin/python tests/test_track1_seamless_rotation.py
    CC_USAGE_WIDGET_NO_REVEAL=1 python3 -W error tests/test_track1_seamless_rotation.py
"""

from __future__ import annotations

import base64
import contextlib
import dataclasses
import datetime as dt
import io
import json
import logging
import os
import stat
import sys
import tempfile
import threading
import traceback
from collections import deque
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")

from cc_usage_widget import accounts as accounts_mod  # noqa: E402
from cc_usage_widget import codex_accounts as cx_mod  # noqa: E402
from cc_usage_widget import codex_sessions as cs_mod  # noqa: E402
from cc_usage_widget import contracts as contracts_mod  # noqa: E402
from cc_usage_widget import fleet as fleet_mod  # noqa: E402
from cc_usage_widget import notify as notify_mod  # noqa: E402
from cc_usage_widget.contracts import (  # noqa: E402
    SETTINGS_BOUNDS,
    SETTINGS_DEFAULTS,
    VENDOR_CLAUDE,
    VENDOR_CODEX,
    AccountRow,
    normalize_settings,
)

BASE_NOW = 1_796_646_511.0  # 2026-12-07 12:28:31 UTC


class _NeedsClaudeSwap(Exception):
    """A test that cannot run without the optional dependency.

    Never swallowed: the runner prints one ``skip`` line per test and the
    summary counts them, so a machine that has quietly lost claude-swap reads
    as ``N passed, 2 skipped`` and never as ``N+2 passed`` - an all-green run
    that silently skipped a test is the one outcome worse than a red one.
    """


def _iso(epoch: float) -> str:
    return dt.datetime.fromtimestamp(epoch, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@contextlib.contextmanager
def _sessions_dir(path: Path) -> Iterator[None]:
    prev = os.environ.get(fleet_mod.SESSIONS_DIR_ENV)
    os.environ[fleet_mod.SESSIONS_DIR_ENV] = str(path)
    try:
        yield
    finally:
        if prev is None:
            os.environ.pop(fleet_mod.SESSIONS_DIR_ENV, None)
        else:
            os.environ[fleet_mod.SESSIONS_DIR_ENV] = prev


@contextlib.contextmanager
def _alive_pids(pids: set[int]) -> Iterator[None]:
    orig = fleet_mod._pid_alive
    fleet_mod._pid_alive = lambda pid: int(pid) in pids or orig(pid)  # type: ignore[assignment]
    try:
        yield
    finally:
        fleet_mod._pid_alive = orig  # type: ignore[assignment]


def _write_follower(
    sessions_dir: Path,
    pid: int,
    *,
    name: str,
    version: str = "2.1.337",
    status: str = "idle",
    kind: str = "interactive",
    entrypoint: str = "cli",
) -> None:
    sessions_dir.mkdir(parents=True, exist_ok=True)
    rec = {
        "pid": pid,
        "sessionId": f"sid-{pid}",
        "cwd": f"/Users/dev/work/{name}",
        "name": name,
        "status": status,
        "kind": kind,
        "entrypoint": entrypoint,
        "version": version,
        "startedAt": int(BASE_NOW * 1000),
    }
    (sessions_dir / f"{pid}.json").write_text(json.dumps(rec), encoding="utf-8")


def _claude_row(
    slot: int,
    alias: str,
    *,
    is_active: bool = False,
    fh: float | None = 20.0,
    sd: float | None = 76.0,
    fable: float | None = 83.0,
    plan_type: str = "claude_max_20x",
) -> AccountRow:
    scoped = (("Fable", fable),) if fable is not None else ()
    return AccountRow(
        slot=slot,
        alias=alias,
        email=f"{alias}@example.test",
        is_active=is_active,
        five_hour_pct=fh,
        seven_day_pct=sd,
        scoped_windows=scoped,
        plan_type=plan_type,
        switchable=True,
        vendor=VENDOR_CLAUDE,
    )


def _codex_row(
    slot: int,
    alias: str,
    *,
    email: str = "",
    is_active: bool = False,
    seven_day_pct: float | None = 25.0,
    five_hour_pct: float | None = 10.0,
    soonest_reset_at: float | None = None,
    seven_day_resets_at: str | None = None,
    expired_windows: tuple[str, ...] = (),
    disabled: bool = False,
    attention_note: str = "",
    attention_kind: str = "",
    usage_age_seconds: float | None = 30.0,
    reset_credits_available: int | None = None,
    reset_credits_usable: int | None = None,
) -> AccountRow:
    return AccountRow(
        slot=slot,
        alias=alias,
        email=email or f"{alias}@example.test",
        is_active=is_active,
        five_hour_pct=five_hour_pct,
        seven_day_pct=seven_day_pct,
        seven_day_resets_at=seven_day_resets_at,
        soonest_reset_at=soonest_reset_at,
        expired_windows=expired_windows,
        disabled=disabled,
        attention_note=attention_note,
        attention_kind=attention_kind,
        usage_age_seconds=usage_age_seconds,
        reset_credits_available=reset_credits_available,
        reset_credits_usable=reset_credits_usable,
        vendor=VENDOR_CODEX,
        switchable=False,
    )


def _jwt(account_id: str, *, exp: float, email: str = "secret@corp.test") -> str:
    header = base64.urlsafe_b64encode(b'{"alg":"none"}').rstrip(b"=").decode("ascii")
    payload_obj = {
        "exp": int(exp),
        "https://api.openai.com/profile": {"email": email},
        "https://api.openai.com/auth": {
            "chatgpt_account_id": account_id,
            "chatgpt_plan_type": "pro",
        },
    }
    payload = (
        base64.urlsafe_b64encode(json.dumps(payload_obj).encode("utf-8"))
        .rstrip(b"=")
        .decode("ascii")
    )
    return f"{header}.{payload}.sig"


def _write_codex_auth(path: Path, account_id: str, *, exp: float) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    data = {
        "tokens": {
            "account_id": account_id,
            "access_token": _jwt(account_id, exp=exp),
            "refresh_token": f"rt-secret-{account_id}",
        }
    }
    path.write_text(json.dumps(data), encoding="utf-8")
    os.chmod(path, 0o600)


class _ListLogHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.INFO)
        self.records: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(self.format(record))


def _attach_engine_source(
    engine: Any,
    *,
    rows: tuple[AccountRow, ...],
    now_ref: list[float],
    settings: dict[str, Any],
    logger: logging.Logger,
) -> accounts_mod.SwapAccountSource:
    src = accounts_mod.SwapAccountSource.__new__(accounts_mod.SwapAccountSource)
    src._lock = threading.RLock()
    src._event_lock = threading.Lock()
    src._log = logger
    src._settings_obj = settings
    src._backend = None
    src._engine = engine
    src._engine_policy_mtime = None
    src._next_tick_at = 0.0
    src._manual_hold_until = 0.0
    src._handoff_armed = False
    src._guard_hold_started_at = 0.0
    src._bypass_guard_once = False
    src._active_stale_held_count = 0
    src._active_stale_hold_logged_key = None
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
    src._registry_stash = None
    src._fleet_sessions = ()
    src._ownership_choice = None
    src._last_switch_wall = 0.0
    src._compact_home = None
    src._marks_pos = None
    src._marks_last_ts = 0.0
    src._marks_last_ts_raw = frozenset()
    src._armed_published = None
    src._identities_cache = (None, {})
    src._fable_burn = {}
    src.autoswitch_enabled = lambda: True  # type: ignore[method-assign]
    src._ensure_engine = lambda: engine  # type: ignore[method-assign]
    src._backend_or_none = lambda: None  # type: ignore[method-assign]
    src._refresh_after_switch = lambda: None  # type: ignore[method-assign]
    engine.on_event = src._on_engine_event
    return src


# ---------------------------------------------------------------------------
# 1. Shared settings contract
# ---------------------------------------------------------------------------


def test_contracts_track1_settings_defaults_and_normalization() -> None:
    assert SETTINGS_DEFAULTS["active_stale_hold_under_followers"] is True
    assert SETTINGS_DEFAULTS["codex_autoswitch_enabled"] is False
    assert SETTINGS_DEFAULTS["codex_autoswitch_threshold_pct"] == 85
    assert SETTINGS_BOUNDS["codex_autoswitch_threshold_pct"] == (50, 100)

    assert normalize_settings(None)["active_stale_hold_under_followers"] is True
    assert normalize_settings({"active_stale_hold_under_followers": False})[
        "active_stale_hold_under_followers"
    ] is False
    assert normalize_settings({"active_stale_hold_under_followers": 0})[
        "active_stale_hold_under_followers"
    ] is False
    assert normalize_settings({"active_stale_hold_under_followers": "nope"})[
        "active_stale_hold_under_followers"
    ] is True

    assert normalize_settings({"codex_autoswitch_threshold_pct": 12})[
        "codex_autoswitch_threshold_pct"
    ] == 50
    assert normalize_settings({"codex_autoswitch_threshold_pct": 140})[
        "codex_autoswitch_threshold_pct"
    ] == 100
    assert normalize_settings({"codex_autoswitch_threshold_pct": 78})[
        "codex_autoswitch_threshold_pct"
    ] == 78
    assert normalize_settings({"codex_autoswitch_threshold_pct": True})[
        "codex_autoswitch_threshold_pct"
    ] == 85
    assert normalize_settings({"codex_autoswitch_threshold_pct": "bad"})[
        "codex_autoswitch_threshold_pct"
    ] == 85


# ---------------------------------------------------------------------------
# 2. active-stale Follower Guard (Real AutoSwitchEngine + Bare-Python CI)
# ---------------------------------------------------------------------------


def _make_real_engine_switcher(
    *,
    entries_by_slot: dict[str, Any],
    active_slot: str,
    switchable: list[str],
    now_ref: list[float],
    backup_dir: Path,
) -> Any:
    class _FakeSwitcher:
        def __init__(self) -> None:
            self.backup_dir = backup_dir
            self.active = str(active_slot)
            self.switchable = list(switchable)
            self.entries = entries_by_slot
            self.switches: list[tuple[str, str]] = []

        def set_poll_policy_inputs(self, *_a: Any, **_kw: Any) -> None:
            pass

        def clear_poll_policy_inputs(self) -> None:
            pass

        def current_account_number(self) -> str:
            return self.active

        def account_email(self, num: str) -> str:
            return f"slot{num}@example.test"

        def account_kind_for(self, _num: str) -> str:
            return "oauth"

        def account_policies(self) -> dict[str, Any]:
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
        ) -> dict[str, Any]:
            for num in fetch:
                ent = self.entries.get(num)
                if ent is not None and ent.sentinel is None and not ent.last_error:
                    self.entries[num] = dataclasses.replace(
                        ent,
                        fetched_at=now_ref[0],
                        age_s=0.0,
                        consecutive_failures=0,
                    )
            return dict(self.entries)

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


def test_active_stale_429_real_engine_holds_8_followers_and_bypasses_on_limit_hit() -> None:
    """Reproduces the live 2026-12-07 12:28:31 UTC active-stale 429 incident on
    the real ``AutoSwitchEngine``."""
    try:
        from claude_swap.autoswitch import AutoSwitchEngine
        from claude_swap.settings import AutoSwitchSettings
        from claude_swap.usage_store import UsageEntry
    except ImportError:
        raise _NeedsClaudeSwap("claude_swap is not installed") from None

    now_ref = [BASE_NOW]
    r5h = _iso(now_ref[0] + 3 * 3600.0)
    r7d = _iso(now_ref[0] + 72 * 3600.0)
    rfable = _iso(now_ref[0] + 48 * 3600.0)

    def _usage(fh: float, sd: float, fable: float) -> dict[str, Any]:
        return {
            "five_hour": {"pct": fh, "resets_at": r5h},
            "seven_day": {"pct": sd, "resets_at": r7d},
            "scoped": [{"name": "Fable", "pct": fable, "resets_at": rfable}],
        }

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        bdir = root / "backup"
        bdir.mkdir()
        sdir = root / "sessions"
        follower_pids = {90001 + i for i in range(8)}
        for idx, pid in enumerate(sorted(follower_pids)):
            _write_follower(sdir, pid, name=f"tab-{idx + 1}")

        entries = {
            # Active #3: 17% Fable free (83% used), 24% 7d free (76% used), blind on http-429!
            "3": UsageEntry(
                last_good=_usage(20.0, 76.0, 83.0),
                fetched_at=now_ref[0] - 480.0,
                age_s=480.0,
                sentinel=None,
                last_error="http-429",
                consecutive_failures=3,
                trust_extended=True,
            ),
            # Standby #10: fresh verified reading with ample headroom.
            "10": UsageEntry(
                last_good=_usage(10.0, 25.0, 20.0),
                fetched_at=now_ref[0] - 10.0,
                age_s=10.0,
                sentinel=None,
                last_error=None,
                consecutive_failures=0,
                trust_extended=True,
            ),
        }
        sw = _make_real_engine_switcher(
            entries_by_slot=entries,
            active_slot="3",
            switchable=["3", "10"],
            now_ref=now_ref,
            backup_dir=bdir,
        )
        policy = AutoSwitchSettings(
            threshold=85.0,
            weekly_threshold=88.0,
            cooldown_seconds=120.0,
            hysteresis_pct=10.0,
            unhealthy_ticks=3,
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
        logger = logging.getLogger("test.track1.real_engine_hold")
        logger.handlers.clear()
        logger.propagate = False
        handler = _ListLogHandler()
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)

        rows = (
            _claude_row(3, "podol", is_active=True, fh=20.0, sd=76.0, fable=83.0),
            _claude_row(10, "ana", is_active=False, fh=10.0, sd=25.0, fable=20.0),
        )
        src = _attach_engine_source(
            engine,
            rows=rows,
            now_ref=now_ref,
            settings=normalize_settings({"belkins_thinking_guard": False}),
            logger=logger,
        )

        with _sessions_dir(sdir), _alive_pids(follower_pids):
            # 6 consecutive ticks (> unhealthy_ticks=3): MUST hold #3, never blast the 8 followers!
            for tick_idx in range(6):
                now_ref[0] += 35.0
                src._next_tick_at = 0.0
                switched = src.evaluate_autoswitch()
                assert switched is None, f"tick {tick_idx} unexpectedly switched to {switched!r}"
                assert sw.active == "3"
                assert sw.switches == []
                assert src.active_stale_held_followers() == 8
                assert engine._unhealthy_ticks == 0
                assert engine.settings.unhealthy_ticks == 3

            expected_log = (
                "accounts: holding active-stale switch on podol (usage-API 429) "
                "to protect 8 live follower(s); local limit-hit wakeup remains armed"
            )
            hold_logs = [m for m in handler.records if "holding active-stale switch" in m]
            assert hold_logs == [expected_log], hold_logs

            # Live session hits a REAL rate limit -> notify_local_limit_hit() MUST bypass immediately!
            src.notify_local_limit_hit("rate_limit")
            now_ref[0] += 5.0
            switched = src.evaluate_autoswitch()
            assert switched == "ana", f"expected immediate failover to ana, got {switched!r}"
            assert sw.active == "10"
            assert sw.switches == [("3", "10")]
            assert src.active_stale_held_followers() == 0

            # Also verify composition when belkins_thinking_guard=True (production default) with busy followers!
            sw.active = "3"
            sw.switches.clear()
            _write_follower(sdir, 90001, name="tab-1", status="busy")
            src._registry_stash = None
            src._settings_obj = normalize_settings({"belkins_thinking_guard": True})
            src._active_stale_hold_logged_key = None
            for _ in range(4):
                now_ref[0] += 35.0
                src._next_tick_at = 0.0
                assert src.evaluate_autoswitch() is None
                assert sw.active == "3"
                assert src.active_stale_held_followers() == 8
            src.notify_local_limit_hit("rate_limit")
            now_ref[0] += 5.0
            assert src.evaluate_autoswitch() == "ana"
            assert sw.active == "10"
            assert src.active_stale_held_followers() == 0


def test_active_stale_429_real_engine_preserves_proactive_dead_token_and_dialog_off() -> None:
    """Verifies the 429 hold NEVER blocks proactive over-line switches, dead-token
    failovers, protected dialog-off followers, disabled setting, or 429 recovery."""
    try:
        from claude_swap.autoswitch import AutoSwitchEngine
        from claude_swap.settings import AutoSwitchSettings
        from claude_swap.usage_store import UsageEntry
    except ImportError:
        raise _NeedsClaudeSwap("claude_swap is not installed") from None

    now_ref = [BASE_NOW]
    r5h = _iso(now_ref[0] + 3 * 3600.0)
    r7d = _iso(now_ref[0] + 72 * 3600.0)
    rfable = _iso(now_ref[0] + 48 * 3600.0)

    def _usage(fh: float, sd: float, fable: float) -> dict[str, Any]:
        return {
            "five_hour": {"pct": fh, "resets_at": r5h},
            "seven_day": {"pct": sd, "resets_at": r7d},
            "scoped": [{"name": "Fable", "pct": fable, "resets_at": rfable}],
        }

    def _build_case(
        tmp_path: Path,
        entry3: Any,
        *,
        settings: dict[str, Any],
        env_reader: Any = None,
    ) -> tuple[accounts_mod.SwapAccountSource, Any, Any]:
        bdir = tmp_path / "backup"
        bdir.mkdir(parents=True, exist_ok=True)
        entries = {
            "3": entry3,
            "10": UsageEntry(
                last_good=_usage(10.0, 20.0, 15.0),
                fetched_at=now_ref[0] - 5.0,
                age_s=5.0,
                sentinel=None,
                last_error=None,
                consecutive_failures=0,
                trust_extended=True,
            ),
        }
        sw = _make_real_engine_switcher(
            entries_by_slot=entries,
            active_slot="3",
            switchable=["3", "10"],
            now_ref=now_ref,
            backup_dir=bdir,
        )
        policy = AutoSwitchSettings(
            threshold=85.0,
            weekly_threshold=88.0,
            cooldown_seconds=120.0,
            hysteresis_pct=10.0,
            unhealthy_ticks=3,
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
        logger = logging.getLogger(f"test.track1.{tmp_path.name}")
        logger.handlers.clear()
        logger.propagate = False
        rows = (
            _claude_row(3, "podol", is_active=True, fh=20.0, sd=76.0, fable=83.0),
            _claude_row(10, "ana", is_active=False, fh=10.0, sd=20.0, fable=15.0),
        )
        src = _attach_engine_source(engine, rows=rows, now_ref=now_ref, settings=settings, logger=logger)
        if env_reader is not None:
            src._env_value_reader = env_reader
        return src, sw, engine

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        sdir = root / "sessions"
        pids = [91001 + i for i in range(4)]
        for idx, pid in enumerate(pids):
            _write_follower(sdir, pid, name=f"proj-{idx}", version="2.1.337")

        with _sessions_dir(sdir), _alive_pids(set(pids)):
            # A. Active over its weekly line (Fable=90% >= 88%) even with http-429 -> proactive MUST fire!
            e_over = UsageEntry(
                last_good=_usage(20.0, 76.0, 90.0),
                fetched_at=now_ref[0] - 480.0,
                age_s=480.0,
                sentinel=None,
                last_error="http-429",
                consecutive_failures=3,
                trust_extended=True,
            )
            src_a, sw_a, _eng_a = _build_case(
                root / "case_a",
                e_over,
                settings=normalize_settings({"belkins_thinking_guard": False}),
            )
            assert src_a.evaluate_autoswitch() == "ana"
            assert sw_a.active == "10"
            assert src_a.active_stale_held_followers() == 0

            # B. Dead token (sentinel="re-login needed") -> failover MUST fire after 3 ticks!
            e_dead = UsageEntry(
                last_good=None,
                fetched_at=None,
                age_s=None,
                sentinel="re-login needed",
                last_error="invalid_grant",
                consecutive_failures=4,
                trust_extended=False,
            )
            src_b, sw_b, _eng_b = _build_case(
                root / "case_b",
                e_dead,
                settings=normalize_settings({"belkins_thinking_guard": False}),
            )
            switched_b = None
            for _ in range(3):
                now_ref[0] += 35.0
                src_b._next_tick_at = 0.0
                switched_b = src_b.evaluate_autoswitch()
            assert switched_b == "ana", switched_b
            assert sw_b.active == "10"
            assert src_b.active_stale_held_followers() == 0

            # C. All followers protected by follower_dialog_off == True -> active-stale allowed!
            e_429 = UsageEntry(
                last_good=_usage(20.0, 76.0, 83.0),
                fetched_at=now_ref[0] - 480.0,
                age_s=480.0,
                sentinel=None,
                last_error="http-429",
                consecutive_failures=3,
                trust_extended=True,
            )
            src_c, sw_c, _eng_c = _build_case(
                root / "case_c",
                e_429,
                settings=normalize_settings(
                    {"belkins_thinking_guard": False, "account_dialog_off": True}
                ),
                env_reader=lambda _pid, key: "1" if key == accounts_mod.DIALOG_OFF_ENV else None,
            )
            switched_c = None
            for _ in range(3):
                now_ref[0] += 35.0
                src_c._next_tick_at = 0.0
                switched_c = src_c.evaluate_autoswitch()
            assert switched_c == "ana", switched_c
            assert sw_c.active == "10"
            assert src_c.active_stale_held_followers() == 0

            # D. Partial protection: 1 protected, 3 unprotected -> holds and reports 3!
            src_d, sw_d, _eng_d = _build_case(
                root / "case_d",
                e_429,
                settings=normalize_settings(
                    {"belkins_thinking_guard": False, "account_dialog_off": True}
                ),
                env_reader=lambda pid, key: "1"
                if (pid == pids[0] and key == accounts_mod.DIALOG_OFF_ENV)
                else None,
            )
            for _ in range(4):
                now_ref[0] += 35.0
                src_d._next_tick_at = 0.0
                assert src_d.evaluate_autoswitch() is None
            assert sw_d.active == "3"
            assert src_d.active_stale_held_followers() == 3

            # 429 recovers to 200 OK -> held count clears to 0 immediately!
            sw_d.entries["3"] = UsageEntry(
                last_good=_usage(20.0, 76.0, 83.0),
                fetched_at=now_ref[0] - 5.0,
                age_s=5.0,
                sentinel=None,
                last_error=None,
                consecutive_failures=0,
                trust_extended=True,
            )
            now_ref[0] += 35.0
            src_d._next_tick_at = 0.0
            assert src_d.evaluate_autoswitch() is None
            assert src_d.active_stale_held_followers() == 0

            # E. Setting active_stale_hold_under_followers=False -> does NOT hold!
            src_e, sw_e, _eng_e = _build_case(
                root / "case_e",
                e_429,
                settings=normalize_settings(
                    {
                        "belkins_thinking_guard": False,
                        "active_stale_hold_under_followers": False,
                    }
                ),
            )
            switched_e = None
            for _ in range(3):
                now_ref[0] += 35.0
                src_e._next_tick_at = 0.0
                switched_e = src_e.evaluate_autoswitch()
            assert switched_e == "ana", switched_e
            assert sw_e.active == "10"


def test_active_stale_429_guard_pure_python_ci_and_stop_engine_cleanup() -> None:
    """Always runs in bare ``python3 -W error`` (no ``claude_swap`` needed)."""
    now_ref = [BASE_NOW]

    @dataclasses.dataclass
    class _Policy:
        threshold: float = 85.0
        weekly_threshold: float | None = 88.0
        interval_seconds: float = 30.0
        cooldown_seconds: float = 120.0
        hysteresis_pct: float = 10.0
        unhealthy_ticks: int = 3
        model: str | None = "all"

    class _MockEntry:
        def __init__(
            self,
            *,
            last_good: dict[str, Any] | None,
            age_s: float | None,
            last_error: str | None,
            sentinel: str | None = None,
        ) -> None:
            self.last_good = last_good
            self.age_s = age_s
            self.last_error = last_error
            self.sentinel = sentinel
            self.trust_extended = True

        def held(self, _now: float) -> bool:
            return False

        def decision_value(self) -> Any:
            return self.sentinel if self.sentinel is not None else self.last_good

    class _MockSwitcher:
        def __init__(self, entry3: _MockEntry) -> None:
            self.active = "3"
            self.entries = {"3": entry3}

        def current_account_number(self) -> str:
            return self.active

        def usage_entries_by_account(self, *, fetch: set[str] = frozenset()) -> dict[str, Any]:
            return dict(self.entries)

        def account_policies(self) -> dict[str, Any]:
            return {}

        def switchable_account_numbers(self) -> list[str]:
            return ["3", "10"]

    class _MockEngine:
        def __init__(self, sw: _MockSwitcher, pol: _Policy) -> None:
            self.switcher = sw
            self.settings = pol
            self._models = ("all",)
            self._unhealthy_ticks = 0
            self.on_event: Any = None
            self.stopped = False

        def stop(self) -> None:
            self.stopped = True

        def tick(self) -> Any:
            entry = self.switcher.entries[self.switcher.active]
            blind = (
                entry.sentinel is None
                and entry.last_error == "http-429"
                and (entry.age_s is None or entry.age_s > 300.0)
            )
            if blind:
                self._unhealthy_ticks += 1
                if self._unhealthy_ticks < self.settings.unhealthy_ticks:
                    return SimpleNamespace(name="NO_ACTION")
                self.switcher.active = "10"
                ev = SimpleNamespace(
                    kind="switch",
                    dry_run=False,
                    to_ref={"number": 10, "email": "ana@example.test"},
                    human=lambda: "Switched 3 -> 10 (active-stale)",
                )
                if callable(self.on_event):
                    self.on_event(ev)
                return SimpleNamespace(name="SWITCHED")
            return SimpleNamespace(name="NO_ACTION")

    entry3 = _MockEntry(
        last_good={
            "five_hour": {"pct": 20.0},
            "seven_day": {"pct": 76.0},
            "scoped": [{"name": "Fable", "pct": 83.0}],
        },
        age_s=450.0,
        last_error="http-429",
    )
    sw = _MockSwitcher(entry3)
    engine = _MockEngine(sw, _Policy())
    logger = logging.getLogger("test.track1.ci_hold")
    logger.handlers.clear()
    logger.propagate = False
    handler = _ListLogHandler()
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)

    rows = (
        _claude_row(3, "podol", is_active=True, fh=20.0, sd=76.0, fable=83.0),
        _claude_row(10, "ana", is_active=False, fh=10.0, sd=20.0, fable=15.0),
    )
    src = _attach_engine_source(
        engine,
        rows=rows,
        now_ref=now_ref,
        settings=normalize_settings({"belkins_thinking_guard": False}),
        logger=logger,
    )
    # Use note_fleet_sessions (zero disk I/O path) with 8 unpinned followers!
    src.note_fleet_sessions(
        [fleet_mod.SessionRow(pid=5000 + i, cwd=f"/work/p{i}", pinned=False) for i in range(8)]
    )

    with tempfile.TemporaryDirectory() as empty_sdir, _sessions_dir(Path(empty_sdir)):
        for _ in range(5):
            src._next_tick_at = 0.0
            assert src.evaluate_autoswitch() is None
            assert sw.active == "3"
            assert src.active_stale_held_followers() == 8
            assert engine._unhealthy_ticks == 0

        hold_logs = [m for m in handler.records if "holding active-stale switch" in m]
        assert len(hold_logs) == 1, hold_logs
        assert "podol" in hold_logs[0] and "8 live follower(s)" in hold_logs[0]

        # _stop_engine() clears held count cleanly.
        src._stop_engine()
        assert src.active_stale_held_followers() == 0
        assert engine.stopped is True

        # Re-attach engine and verify local limit-hit wakeup bypasses immediately.
        engine2 = _MockEngine(sw, _Policy())
        src._engine = engine2
        src._ensure_engine = lambda: engine2  # type: ignore[method-assign]
        engine2.on_event = src._on_engine_event
        src.notify_local_limit_hit("rate_limit")
        switched = src.evaluate_autoswitch()
        assert switched == "ana", switched
        assert sw.active == "10"
        assert src.active_stale_held_followers() == 0


# ---------------------------------------------------------------------------
# 3. Coalesced Multi-Session Asking / Thinking-Drop Notifications
# ---------------------------------------------------------------------------


class _FakeMacSender:
    def __init__(self) -> None:
        self.events: list[notify_mod.Event] = []

    def send(self, event: notify_mod.Event) -> bool:
        self.events.append(event)
        return True


def _session_stub(
    pid: int,
    sid: str,
    cwd: str,
    *,
    asking: bool = False,
    dropped: bool = False,
) -> SimpleNamespace:
    return SimpleNamespace(
        pid=pid,
        session_id=sid,
        cwd=cwd,
        awaiting_account_choice=asking,
        thinking_dropped=dropped,
    )


def _notify_snap(sessions: tuple[Any, ...], **settings: Any) -> SimpleNamespace:
    return SimpleNamespace(
        accounts=(),
        quota_rows=(),
        sessions=sessions,
        settings=normalize_settings({**SETTINGS_DEFAULTS, **settings}),
    )


def test_notify_single_session_asking_and_thinking_unchanged() -> None:
    calm = _notify_snap((_session_stub(101, "sid-secret-1", "/Users/dev/branch-xyz/orbit-7c"),))
    ask1 = _notify_snap(
        (_session_stub(101, "sid-secret-1", "/Users/dev/branch-xyz/orbit-7c", asking=True),)
    )
    evs = notify_mod.detect(calm, ask1)
    assert len(evs) == 1
    assert evs[0].key == "asking:101:sid-secret-1"
    assert evs[0].kind == "asking"
    assert evs[0].title == f"{notify_mod.APP_TITLE} · session asks for an account"
    assert evs[0].subtitle == "orbit-7c"
    assert "Session orbit-7c is waiting for you to pick an account" in evs[0].message

    drop1 = _notify_snap(
        (_session_stub(101, "sid-secret-1", "/Users/dev/branch-xyz/orbit-7c", dropped=True),)
    )
    devs = notify_mod.detect(calm, drop1)
    assert len(devs) == 1
    assert devs[0].key == "thinking-dropped:101:sid-secret-1"
    assert devs[0].kind == "thinking-dropped"
    assert devs[0].subtitle == "orbit-7c"


def test_notify_coalesces_multi_session_asking_and_thinking_with_ledger_and_privacy() -> None:
    canary_parent = "CANARY_SECRET_PARENT_BRANCH"
    s1 = _session_stub(101, "sid-secret-a", f"/Users/dev/{canary_parent}/projA", asking=True)
    s2 = _session_stub(102, "sid-secret-b", f"/Users/dev/{canary_parent}/projB", asking=True)
    s3 = _session_stub(103, "sid-secret-c", f"/Users/dev/{canary_parent}/projC", asking=True)
    calm = _notify_snap(
        (
            _session_stub(101, "sid-secret-a", f"/Users/dev/{canary_parent}/projA"),
            _session_stub(102, "sid-secret-b", f"/Users/dev/{canary_parent}/projB"),
            _session_stub(103, "sid-secret-c", f"/Users/dev/{canary_parent}/projC"),
        )
    )
    snap3 = _notify_snap((s1, s2, s3))

    # Pure detect coalesces 3 simultaneous asking sessions into ONE calm Event.
    pure = notify_mod.detect(calm, snap3)
    assert len(pure) == 1, pure
    ev = pure[0]
    assert ev.kind == "asking"
    assert ev.severity == notify_mod.SEVERITY_WARN
    assert ev.message == "3 Claude sessions waiting for account choice (projA, projB +1)", ev.message
    blob = " ".join((ev.key, ev.title, ev.subtitle, ev.message, ev.text))
    for secret in (canary_parent, "/Users/dev", "sid-secret-a", "sid-secret-b", "101", "102", "103"):
        assert secret not in blob, (secret, blob)

    # Full Notifier ledger lifecycle: dedup, restart safety, partial resolution, full re-arm!
    with tempfile.TemporaryDirectory() as tmp:
        clock = [10_000.0]
        mac = _FakeMacSender()
        notifier = notify_mod.Notifier(
            settings=lambda: dict(SETTINGS_DEFAULTS),
            ledger_path=Path(tmp) / "notify_state.json",
            mac_sender=mac,
            clock=lambda: clock[0],
            dispatch=lambda work: work(),
        )
        sent1 = notifier.notify(calm, snap3)
        assert len(sent1) == 1 and sent1[0].kind == "asking"
        assert len(mac.events) == 1

        # Next tick with same 3 sessions -> 0 banners.
        clock[0] += 30.0
        assert notifier.notify(snap3, snap3) == []
        assert len(mac.events) == 1

        # Widget restart (previous=None) while same 3 stand -> 0 banners!
        mac_restart = _FakeMacSender()
        restarted = notify_mod.Notifier(
            settings=lambda: dict(SETTINGS_DEFAULTS),
            ledger_path=Path(tmp) / "notify_state.json",
            mac_sender=mac_restart,
            clock=lambda: clock[0],
            dispatch=lambda work: work(),
        )
        assert restarted.notify(None, snap3) == []
        assert mac_restart.events == []

        # Partial resolution: projA & projB answered, projC still asking -> MUST NOT re-notify projC!
        clock[0] += 30.0
        only_c = _notify_snap((s3,))
        assert restarted.notify(snap3, only_c) == []
        assert mac_restart.events == []

        # Full resolution past THROTTLE_SECONDS (60s) -> keys released.
        clock[0] += 90.0
        assert restarted.notify(only_c, calm) == []
        clock[0] += 90.0

        # New wave of 6 simultaneous asking + 3 simultaneous thinking-dropped -> 2 calm banners total!
        wave_sessions = tuple(
            _session_stub(
                200 + i,
                f"sid-w-{i}",
                f"/Users/dev/{canary_parent}/repo{i}",
                asking=True,
                dropped=(i < 3),
            )
            for i in range(6)
        )
        snap_wave = _notify_snap(wave_sessions)
        sent_wave = restarted.notify(calm, snap_wave)
        assert len(sent_wave) == 2, sent_wave
        by_kind = {e.kind: e for e in sent_wave}
        assert by_kind["asking"].message == "6 Claude sessions waiting for account choice (repo0, repo1 +4)"
        assert (
            by_kind["thinking-dropped"].message
            == "3 Claude sessions lost preserved thinking (repo0, repo1 +1)"
        )
        assert len(mac_restart.events) == 2

    # Per-flag gating still works independently when coalescing.
    only_thinking = notify_mod.detect(
        calm,
        _notify_snap(
            (
                _session_stub(301, "s1", "/work/alpha", asking=True, dropped=True),
                _session_stub(302, "s2", "/work/beta", asking=True, dropped=True),
            ),
            notify_session_asking=False,
            notify_thinking_dropped=True,
        ),
    )
    assert [e.kind for e in only_thinking] == ["thinking-dropped"]
    assert only_thinking[0].message == "2 Claude sessions lost preserved thinking (alpha, beta)"

    # Same-folder deduplication and incremental wave (1 existing -> +2 new asking).
    prev_one = _notify_snap((_session_stub(401, "sa", "/work/same-proj", asking=True),))
    curr_three = _notify_snap(
        (
            _session_stub(401, "sa", "/work/same-proj", asking=True),
            _session_stub(402, "sb", "/work/same-proj", asking=True),
            _session_stub(403, "sc", "/work/same-proj", asking=True),
        )
    )
    inc = notify_mod.detect(prev_one, curr_three)
    assert len(inc) == 1 and inc[0].kind == "asking"
    assert inc[0].message == "2 Claude sessions waiting for account choice (same-proj +1)", inc[0].message


# ---------------------------------------------------------------------------
# 4. Codex Multi-Account Auto-Rotation Parity
# ---------------------------------------------------------------------------


def test_codex_autoswitch_summary_contract_and_zero_pii() -> None:
    now = BASE_NOW
    rows = (
        # Pseudo-account slot 0 must be ignored by live fleet summary.
        AccountRow(
            slot=0,
            alias="Codex",
            email="",
            is_active=False,
            vendor=VENDOR_CODEX,
            seven_day_pct=15.0,
        ),
        _codex_row(
            -1,
            "vlad@secretcorp.test · a1b2c3d4",
            email="vlad@secretcorp.test",
            is_active=True,
            seven_day_pct=88.0,
            soonest_reset_at=now + 4 * 86400,
            reset_credits_available=1,
        ),
        _codex_row(
            -2,
            "work",
            email="work@secretcorp.test",
            seven_day_pct=35.0,
            soonest_reset_at=now + 10 * 3600,  # Perishable soonest reset!
            reset_credits_available=2,
        ),
        _codex_row(
            -3,
            "spare",
            email="spare@secretcorp.test",
            seven_day_pct=10.0,
            soonest_reset_at=now + 5 * 86400,
            reset_credits_available=0,
        ),
        _codex_row(
            -4,
            "dead-seat",
            email="dead@secretcorp.test",
            seven_day_pct=None,
            attention_note=cx_mod.NOTE_RELOGIN,
            attention_kind=cx_mod.KIND_WARN,
            reset_credits_available=5,  # Withheld on warn seat!
        ),
        _codex_row(
            -5,
            "off-seat",
            disabled=True,
            seven_day_pct=5.0,
            reset_credits_available=4,  # Disabled seat not counted!
        ),
    )
    summary = cx_mod.codex_autoswitch_summary(
        rows,
        settings={"codex_autoswitch_enabled": True},
        now=now,
    )
    assert set(summary.keys()) == {
        "enabled",
        "ready_count",
        "relogin_count",
        "active_alias",
        "best_candidate",
        "banked_credits_total",
    }
    assert summary["enabled"] is True
    assert summary["ready_count"] == 3  # active + work + spare
    assert summary["relogin_count"] == 1  # dead-seat
    assert summary["active_alias"] == "a1b2c3d4"  # email stripped!
    assert summary["best_candidate"] == "work"  # perishable soonest reset beats spare!
    assert summary["banked_credits_total"] == 3  # 1 + 2 (warn + disabled excluded)

    blob = json.dumps(summary)
    assert "@" not in blob and "secretcorp" not in blob, blob


def test_codex_autoswitch_perishable_banked_credits_401_skip_and_real_atomic_switch() -> None:
    now = BASE_NOW
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        accts_dir = root / "codex-accounts"
        auth_path = root / "codex-home" / "auth.json"
        reg_path = root / "codex_accounts.json"

        reg = cx_mod.Registry(reg_path)
        reg.upsert(cx_mod.RegistryEntry("acct-active", "main-cx", True, 0))
        reg.upsert(cx_mod.RegistryEntry("acct-soon", "expiring-cx", True, 1))
        reg.upsert(cx_mod.RegistryEntry("acct-later", "fresh-cx", True, 2))
        reg.upsert(cx_mod.RegistryEntry("acct-401", "tripped-401", True, 3))
        reg.upsert(cx_mod.RegistryEntry("acct-relogin", "relogin-cx", True, 4))

        for aid in ("acct-active", "acct-soon", "acct-later", "acct-401"):
            _write_codex_auth(accts_dir / aid / "auth.json", aid, exp=now + 5 * 86400)
        _write_codex_auth(auth_path, "acct-active", exp=now + 5 * 86400)

        rows = (
            _codex_row(-1, "main-cx", is_active=True, seven_day_pct=86.0, soonest_reset_at=now + 4 * 86400),
            # 401 circuit-breaker tripped via FetchState even if row note wasn't set yet -> MUST skip!
            _codex_row(-4, "tripped-401", seven_day_pct=2.0, soonest_reset_at=now + 2 * 3600),
            # Re-login flagged -> MUST skip!
            _codex_row(
                -5,
                "relogin-cx",
                seven_day_pct=1.0,
                soonest_reset_at=now + 1 * 3600,
                attention_note=cx_mod.NOTE_RELOGIN,
                attention_kind=cx_mod.KIND_WARN,
            ),
            # Healthy seat resetting in 8h (35% used) MUST beat 5d seat (10% used)!
            _codex_row(-2, "expiring-cx", seven_day_pct=35.0, soonest_reset_at=now + 8 * 3600),
            _codex_row(-3, "fresh-cx", seven_day_pct=10.0, soonest_reset_at=now + 5 * 86400),
        )
        fetch_states = {
            "acct-401": cx_mod.FetchState(dead_refresh_sig=(123, 456)),
        }

        # Disabled -> no-op.
        off = cx_mod.evaluate_codex_autoswitch(
            rows,
            settings={"codex_autoswitch_enabled": False},
            accounts_dir=accts_dir,
            auth_path=auth_path,
            registry_path=reg_path,
            live_sessions=(),
            fetch_states=fetch_states,
            now=now,
        )
        assert off.switched is False and off.reason == "disabled"

        # Below notification_threshold_pct fallback (90%) -> no-op.
        below = cx_mod.evaluate_codex_autoswitch(
            rows,
            settings={"codex_autoswitch_enabled": True, "notification_threshold_pct": 90},
            accounts_dir=accts_dir,
            auth_path=auth_path,
            registry_path=reg_path,
            live_sessions=(),
            fetch_states=fetch_states,
            now=now,
        )
        assert below.switched is False and below.reason == "below-threshold"
        assert below.threshold_pct == 90.0

        # Active 86% >= default 85%: skips 401-tripped & relogin, picks expiring-cx (8h reset) over fresh-cx (5d)!
        state = cx_mod.CodexAutoSwitchState()
        dec = cx_mod.evaluate_codex_autoswitch(
            rows,
            settings={"codex_autoswitch_enabled": True},
            accounts_dir=accts_dir,
            auth_path=auth_path,
            registry_path=reg_path,
            live_sessions=(),
            fetch_states=fetch_states,
            state=state,
            now=now,
        )
        assert dec.switched is True and dec.reason == "switched", dec
        assert dec.trigger == "proactive"
        assert dec.from_alias == "main-cx" and dec.target_alias == "expiring-cx"
        # Verify real atomic 0600 switch on disk!
        written = json.loads(auth_path.read_text(encoding="utf-8"))
        assert written["tokens"]["account_id"] == "acct-soon"
        assert stat.S_IMODE(auth_path.stat().st_mode) == 0o600

        # Banked reset credit tie-breaker when weekly resets match!
        same_reset = now + 3 * 86400
        rows_banked = (
            _codex_row(-1, "main-cx", is_active=True, seven_day_pct=88.0, soonest_reset_at=same_reset),
            _codex_row(
                -2,
                "plain-cx",
                seven_day_pct=25.0,
                soonest_reset_at=same_reset,
                reset_credits_available=0,
            ),
            _codex_row(
                -3,
                "banked-cx",
                seven_day_pct=28.0,
                soonest_reset_at=same_reset,
                reset_credits_available=2,
            ),
        )
        dec_banked = cx_mod.evaluate_codex_autoswitch(
            rows_banked,
            settings={"codex_autoswitch_enabled": True},
            live_sessions=(),
            dry_run=True,
            now=now,
        )
        assert dec_banked.reason == "dry-run"
        assert dec_banked.target_alias == "banked-cx", dec_banked


def test_codex_autoswitch_cooldown_hysteresis_and_hard_limit_bypass() -> None:
    now = BASE_NOW
    switched_targets: list[str] = []

    def _fake_switch(target: str, **_kw: Any) -> tuple[bool, str]:
        switched_targets.append(target)
        return True, "ok"

    # 1. Anti-flap hysteresis (10%): active 86% vs candidate 80% (6% margin < 10%) -> blocked!
    rows_tight = (
        _codex_row(-1, "active-cx", is_active=True, seven_day_pct=86.0),
        _codex_row(-2, "close-cx", seven_day_pct=80.0),
    )
    st = cx_mod.CodexAutoSwitchState()
    d_tight = cx_mod.evaluate_codex_autoswitch(
        rows_tight,
        settings={"codex_autoswitch_enabled": True, "codex_autoswitch_threshold_pct": 85},
        registry_path=None,
        live_sessions=(),
        state=st,
        now=now,
        switch_fn=_fake_switch,
    )
    assert d_tight.switched is False and d_tight.reason == "no-viable-target", d_tight

    # Exact 10.0% margin with IEEE-754 float edge (85.1% -> 75.1%) -> allowed!
    rows_edge = (
        _codex_row(-1, "active-cx", is_active=True, seven_day_pct=85.1),
        _codex_row(-2, "margin-cx", seven_day_pct=75.1),
    )
    d_edge = cx_mod.evaluate_codex_autoswitch(
        rows_edge,
        settings={"codex_autoswitch_enabled": True, "codex_autoswitch_threshold_pct": 85},
        registry_path=None,
        live_sessions=(),
        state=st,
        now=now,
        switch_fn=_fake_switch,
    )
    assert d_edge.switched is True and d_edge.target_alias == "margin-cx", d_edge
    assert switched_targets == ["margin-cx"]

    # 2. Cooldown (120s): 60s later MUST hold with reason="cooldown"!
    rows_ready = (
        _codex_row(-1, "margin-cx", is_active=True, seven_day_pct=90.0),
        _codex_row(-2, "fresh-cx", seven_day_pct=15.0),
    )
    d_cool = cx_mod.evaluate_codex_autoswitch(
        rows_ready,
        settings={"codex_autoswitch_enabled": True},
        registry_path=None,
        live_sessions=(),
        state=st,
        now=now + 60.0,
        switch_fn=_fake_switch,
    )
    assert d_cool.switched is False and d_cool.reason == "cooldown", d_cool

    # At +120s cooldown expires -> switches!
    d_after_cool = cx_mod.evaluate_codex_autoswitch(
        rows_ready,
        settings={"codex_autoswitch_enabled": True},
        registry_path=None,
        live_sessions=(),
        state=st,
        now=now + 120.0,
        switch_fn=_fake_switch,
    )
    assert d_after_cool.switched is True and d_after_cool.target_alias == "fresh-cx", d_after_cool

    # 3. Hard-limit (>=99%) bypasses 10% hysteresis: active 99% vs candidate 95% (4% margin) -> switches!
    rows_hard = (
        _codex_row(-1, "active-cx", is_active=True, seven_day_pct=99.0),
        _codex_row(-2, "narrow-cx", seven_day_pct=95.0),
    )
    d_hard = cx_mod.evaluate_codex_autoswitch(
        rows_hard,
        settings={"codex_autoswitch_enabled": True},
        registry_path=None,
        live_sessions=(),
        state=cx_mod.CodexAutoSwitchState(),
        now=now + 300.0,
        switch_fn=_fake_switch,
    )
    assert d_hard.switched is True and d_hard.trigger == "hard-limit", d_hard
    assert d_hard.target_alias == "narrow-cx"


def test_codex_autoswitch_live_session_protection_and_hard_limit_escape() -> None:
    now = BASE_NOW
    default_sess = cs_mod.CodexSession(
        pid=4242,
        start_us=int(now * 1_000_000),
        place="repo-a",
        account="active-cx",
        thread="019a2b3c-7d21",
        footprint=512 * 1024 * 1024,
        running_for=120.0,
        text="repo-a · active-cx · thread 019a2b3c-7d21 · 512 MB · 2 min",
        tip="A Codex session in repo-a, signed in as active-cx, on thread 019a2b3c-7d21.",
    )
    isolated_sess = cs_mod.CodexSession(
        pid=4343,
        start_us=int(now * 1_000_000),
        place="repo-b",
        account="other-isolated",
        thread="019a2b3c-8888",
        footprint=256 * 1024 * 1024,
        running_for=60.0,
        text="repo-b · other-isolated · thread 019a2b3c-8888 · 256 MB · 1 min",
        tip="A Codex session in repo-b, signed in as other-isolated, on thread 019a2b3c-8888.",
    )

    rows_proactive = (
        _codex_row(-1, "active-cx", is_active=True, seven_day_pct=88.0),
        _codex_row(-2, "spare-cx", seven_day_pct=15.0),
    )

    # 1. Proactive (88% < 99%) with live default-home Codex session -> HOLD!
    d_hold = cx_mod.evaluate_codex_autoswitch(
        rows_proactive,
        settings={"codex_autoswitch_enabled": True},
        registry_path=None,
        live_sessions=(default_sess,),
        state=cx_mod.CodexAutoSwitchState(),
        now=now,
        switch_fn=lambda target, **_kw: (True, "ok"),
    )
    assert d_hold.switched is False and d_hold.reason == "live-session-hold", d_hold
    assert d_hold.live_sessions_holding == 1

    # 2. Isolated CODEX_HOME session only -> does NOT block default-home proactive switch!
    d_iso = cx_mod.evaluate_codex_autoswitch(
        rows_proactive,
        settings={"codex_autoswitch_enabled": True},
        registry_path=None,
        live_sessions=(isolated_sess,),
        state=cx_mod.CodexAutoSwitchState(),
        now=now,
        switch_fn=lambda target, **_kw: (True, "ok"),
    )
    assert d_iso.switched is True and d_iso.target_alias == "spare-cx", d_iso

    # 3. Injectable session_probe detects active default-home process -> HOLD!
    d_probe = cx_mod.evaluate_codex_autoswitch(
        rows_proactive,
        settings={"codex_autoswitch_enabled": True},
        registry_path=None,
        session_probe=lambda _p: 2,
        state=cx_mod.CodexAutoSwitchState(),
        now=now,
        switch_fn=lambda target, **_kw: (True, "ok"),
    )
    assert d_probe.switched is False and d_probe.reason == "live-session-hold", d_probe
    assert d_probe.live_sessions_holding == 2

    # 4. Active hits >=99% hard limit while live Codex session runs -> ESCAPES cleanly!
    rows_hard = (
        _codex_row(
            -1,
            "active-cx",
            email="private-user@corp.test",
            is_active=True,
            seven_day_pct=99.0,
        ),
        _codex_row(-2, "spare-cx", email="other-user@corp.test", seven_day_pct=15.0),
    )
    buf = io.StringIO()
    with contextlib.redirect_stderr(buf):
        d_escape = cx_mod.evaluate_codex_autoswitch(
            rows_hard,
            settings={"codex_autoswitch_enabled": True},
            registry_path=None,
            live_sessions=(default_sess,),
            state=cx_mod.CodexAutoSwitchState(),
            now=now,
            switch_fn=lambda target, **_kw: (True, "ok"),
        )
    assert d_escape.switched is True and d_escape.trigger == "hard-limit", d_escape
    assert d_escape.target_alias == "spare-cx"
    stderr_out = buf.getvalue()
    assert "corp.test" not in stderr_out and "@" not in stderr_out, stderr_out
    assert "corp.test" not in repr(d_escape) and "@" not in repr(d_escape)

    # 5. Failed switch must not consume cooldown; empty fleet fails soft cleanly.
    st_fail = cx_mod.CodexAutoSwitchState()
    d_fail = cx_mod.evaluate_codex_autoswitch(
        rows_hard,
        settings={"codex_autoswitch_enabled": True},
        registry_path=None,
        live_sessions=(),
        state=st_fail,
        now=now,
        switch_fn=lambda target, **_kw: (False, "refused"),
    )
    assert d_fail.switched is False and d_fail.reason == "switch-failed"
    assert st_fail.last_switch_at is None

    empty_summary = cx_mod.codex_autoswitch_summary(())
    assert empty_summary == {
        "enabled": False,
        "ready_count": 0,
        "relogin_count": 0,
        "active_alias": "",
        "best_candidate": None,
        "banked_credits_total": 0,
    }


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
            # Counted and named, never hidden: the summary must not be able to
            # read "all green" on a machine that could not run two of them.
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
