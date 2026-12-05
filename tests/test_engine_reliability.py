"""Comprehensive regression tests for core engine reliability, accuracy,
concurrency, date/catalog freshness, and security fixes.

Run directly: ``CC_USAGE_WIDGET_NO_REVEAL=1 python3 tests/test_engine_reliability.py``
"""

from __future__ import annotations

import base64
import calendar
import contextlib
import datetime as dt
import json
import logging
import os
import shlex
import sqlite3
import stat
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cc_usage_widget import (  # noqa: E402
    accounts as accounts_mod,
    antigravity as agy_mod,
    attribution as attr_mod,
    codex_accounts as cx_mod,
    codex_indexer as cx_idx_mod,
    fleet as fleet_mod,
    history as hist_mod,
    indexer as idx_mod,
    pricing as pricing_mod,
    resets as resets_mod,
)
from cc_usage_widget.contracts import (  # noqa: E402
    AccountRow,
    DayRollup,
    ModelUsage,
    VENDOR_CLAUDE,
    VENDOR_CODEX,
)


def _jwt(account_id: str, *, exp: float, email: str = "dev@example.test", plan: str = "pro") -> str:
    header = base64.urlsafe_b64encode(b'{"alg":"none"}').rstrip(b"=").decode("ascii")
    payload_obj = {
        "exp": int(exp),
        "https://api.openai.com/profile": {"email": email},
        "https://api.openai.com/auth": {
            "chatgpt_account_id": account_id,
            "chatgpt_plan_type": plan,
        },
    }
    payload = base64.urlsafe_b64encode(json.dumps(payload_obj).encode("utf-8")).rstrip(b"=").decode("ascii")
    return f"{header}.{payload}.sig"


def _write_codex_auth(
    path: Path,
    account_id: str,
    *,
    exp: float,
    refresh: str = "rt-initial",
    mode: int = 0o600,
    include_access: bool = True,
    claimed_id: str | None = None,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tokens: dict[str, Any] = {
        "account_id": account_id if claimed_id is None else claimed_id,
        "refresh_token": refresh,
    }
    if include_access:
        tokens["access_token"] = _jwt(account_id, exp=exp)
    path.write_text(json.dumps({"tokens": tokens}), encoding="utf-8")
    os.chmod(path, mode)
    return path


class _FakeClock:
    def __init__(self, start: float) -> None:
        self.wall = float(start)
        self.mono = 1000.0

    def time(self) -> float:
        return self.wall

    def monotonic(self) -> float:
        return self.mono

    def advance(self, seconds: float) -> None:
        self.wall += seconds
        self.mono += seconds


class _MockTransport:
    def __init__(self, get_fn, post_fn) -> None:
        self._get_fn = get_fn
        self._post_fn = post_fn
        self.gets: list[str] = []
        self.posts: list[dict[str, str]] = []

    def get(self, url: str, headers: Any, timeout: float) -> cx_mod.HttpResponse:
        aid = dict(headers).get("ChatGPT-Account-Id", "")
        self.gets.append(aid)
        res = self._get_fn(aid, len(self.gets))
        if isinstance(res, BaseException):
            raise res
        return res

    def post_form(self, url: str, data: dict[str, str], timeout: float) -> cx_mod.HttpResponse:
        self.posts.append(dict(data))
        res = self._post_fn(data, len(self.posts))
        if isinstance(res, BaseException):
            raise res
        return res


def _json_resp(status: int, obj: Any) -> cx_mod.HttpResponse:
    return cx_mod.HttpResponse(status=status, headers={"Content-Type": "application/json"}, body=json.dumps(obj).encode("utf-8"))


# ---------------------------------------------------------------------------
# 1. Codex accounts: 401 circuit-breaker, backoff, cold-start, locks, ranking
# ---------------------------------------------------------------------------


def test_codex_401_invalid_refresh_token_trips_relogin_parks_and_survives_restart() -> None:
    now = float(calendar.timegm((2026, 11, 30, 12, 0, 0)))
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        accts_dir = root / "codex-accounts"
        reg_path = root / "codex_accounts.json"
        snap_path = root / "codex_quota_snapshots.json"
        auth_path = root / "desktop-auth.json"

        reg = cx_mod.Registry(reg_path)
        reg.upsert(cx_mod.RegistryEntry("acct-dead-1", "dead1", True, 0))
        _write_codex_auth(accts_dir / "acct-dead-1" / "auth.json", "acct-dead-1", exp=now - 120)

        clock = _FakeClock(now)
        transport = _MockTransport(
            lambda aid, n: _json_resp(200, {}),
            lambda data, n: _json_resp(401, {"error": "invalid_refresh_token"}),
        )
        settings = {
            "codex_live_quota_enabled": True,
            "codex_tracking_enabled": True,
            "codex_refresh_enabled": True,
            "codex_poll_interval_seconds": 300,
        }
        src = cx_mod.CodexAccountsSource(
            registry=reg,
            credentials=cx_mod.CredentialStore(accts_dir, auth_path=auth_path, clock=clock.time),
            transport=transport,
            snapshots_path=snap_path,
            settings=lambda: settings,
            clock=clock.time,
            monotonic=clock.monotonic,
            sleeper=lambda _s: False,
        )
        src.run_cycle_once()
        assert len(transport.posts) == 1, "first attempt hits OAuth once"
        row = src.quota_rows()[0]
        assert row.attention_note == cx_mod.NOTE_RELOGIN
        st_obj = src._states["acct-dead-1"]
        assert st_obj.dead_refresh_sig is not None
        assert st_obj.next_due_wall >= now + 3600.0, f"expected >= 3600s park, got {st_obj.next_due_wall - now}"

        # Advancing 5 min * 10 cycles must NOT hammer OAuth again
        for _ in range(10):
            clock.advance(300)
            src.run_cycle_once()
        assert len(transport.posts) == 1, f"dead token hammered OAuth: {len(transport.posts)}"

        # Cold restart: NOTE_RELOGIN must remain intact (credential_sig persisted, not cleared!)
        src2 = cx_mod.CodexAccountsSource(
            registry=cx_mod.Registry(reg_path),
            credentials=cx_mod.CredentialStore(accts_dir, auth_path=auth_path, clock=clock.time),
            transport=transport,
            snapshots_path=snap_path,
            settings=lambda: settings,
            clock=clock.time,
            monotonic=clock.monotonic,
            sleeper=lambda _s: False,
        )
        assert src2.quota_rows()[0].attention_note == cx_mod.NOTE_RELOGIN
        src2.run_cycle_once()
        assert len(transport.posts) == 1, "cold start must not fire another dead POST"
        assert src2.quota_rows()[0].attention_note == cx_mod.NOTE_RELOGIN

        # Fresh login lands -> credential_sig changes -> immediately wakes & recovers!
        _write_codex_auth(
            accts_dir / "acct-dead-1" / "auth.json",
            "acct-dead-1",
            exp=clock.time() + 5 * 86400,
            refresh="rt-fresh-token",
        )
        # Ensure mtime_ns moves noticeably on fast filesystems
        os.utime(accts_dir / "acct-dead-1" / "auth.json", (clock.time() + 10, clock.time() + 10))
        ok_body = {
            "account_id": "acct-dead-1",
            "email": "dev@example.test",
            "plan_type": "pro",
            "rate_limit": {
                "allowed": True,
                "limit_reached": False,
                "primary_window": {"used_percent": 12, "limit_window_seconds": 604800, "reset_at": int(clock.time() + 86400)},
            },
        }
        transport._get_fn = lambda aid, n: _json_resp(200, ok_body)
        src2.run_cycle_once()
        recovered = src2.quota_rows()[0]
        assert recovered.attention_note == ""
        assert recovered.seven_day_pct == 12.0


def test_codex_transient_refresh_backoff_and_400_circuit_breaker() -> None:
    now = float(calendar.timegm((2026, 11, 30, 12, 0, 0)))
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        accts_dir = root / "codex-accounts"
        reg_path = root / "codex_accounts.json"
        snap_path = root / "codex_quota_snapshots.json"
        auth_path = root / "desktop-auth.json"

        reg = cx_mod.Registry(reg_path)
        reg.upsert(cx_mod.RegistryEntry("acct-net", "net1", True, 0))
        _write_codex_auth(accts_dir / "acct-net" / "auth.json", "acct-net", exp=now - 60)

        clock = _FakeClock(now)
        transport = _MockTransport(
            lambda aid, n: _json_resp(200, {}),
            lambda data, n: OSError("temporary DNS error"),
        )
        settings = {
            "codex_live_quota_enabled": True,
            "codex_tracking_enabled": True,
            "codex_refresh_enabled": True,
            "codex_poll_interval_seconds": 300,
        }
        src = cx_mod.CodexAccountsSource(
            registry=reg,
            credentials=cx_mod.CredentialStore(accts_dir, auth_path=auth_path, clock=clock.time),
            transport=transport,
            snapshots_path=snap_path,
            settings=lambda: settings,
            clock=clock.time,
            monotonic=clock.monotonic,
            sleeper=lambda _s: False,
        )
        expected_waits = (300.0, 600.0, 1800.0, 3600.0)
        for idx, want in enumerate(expected_waits, 1):
            src.run_cycle_once()
            got_wait = src._states["acct-net"].next_due_wall - clock.time()
            assert got_wait == want, (idx, got_wait, want)
            assert len(transport.posts) == idx
            clock.advance(want)

        # Two consecutive HTTP 400 (non-listed error code) trip circuit breaker into dead_refresh_sig
        transport2 = _MockTransport(
            lambda aid, n: _json_resp(200, {}),
            lambda data, n: _json_resp(400, {"error": "weird_oauth_rejection"}),
        )
        src2 = cx_mod.CodexAccountsSource(
            registry=reg,
            credentials=cx_mod.CredentialStore(accts_dir, auth_path=auth_path, clock=clock.time),
            transport=transport2,
            snapshots_path=root / "snap2.json",
            settings=lambda: settings,
            clock=clock.time,
            monotonic=clock.monotonic,
            sleeper=lambda _s: False,
        )
        src2.run_cycle_once()
        assert src2._states["acct-net"].dead_refresh_sig is None
        clock.advance(300.0)
        src2.run_cycle_once()
        assert src2._states["acct-net"].dead_refresh_sig is not None
        assert len(transport2.posts) == 2
        clock.advance(3600.0)
        src2.run_cycle_once()
        assert len(transport2.posts) == 2, "circuit-broken account must not POST again"


def test_codex_soonest_reset_best_row_and_safe_switch_hardening() -> None:
    now = float(calendar.timegm((2026, 11, 30, 12, 0, 0)))
    quota = cx_mod.CodexAccountQuota(
        account_id="acct-1",
        fetched_at=now,
        five_hour=cx_mod.WindowSample(used_percent=95.0, window_seconds=18000, reset_at=now - 300),
        seven_day=cx_mod.WindowSample(used_percent=20.0, window_seconds=604800, reset_at=now + 86400),
    )
    assert quota.soonest_reset_at == now + 86400, "past 5h reset must not mask future 7d reset"
    row = quota.account_row(now=now + 100, slot=-1, alias="alpha", is_active=False)
    assert row.soonest_reset_at == now + 86400

    # best_codex_row: expired 5h=99% and expired 7d=100% do not disqualify; 5h-only plans supported
    r_expired = AccountRow(
        slot=-1, alias="fresh-reset", email="", is_active=False, vendor=VENDOR_CODEX,
        five_hour_pct=99.0, seven_day_pct=100.0, expired_windows=("five_hour", "seven_day"),
    )
    r_busy = AccountRow(
        slot=-2, alias="mid", email="", is_active=False, vendor=VENDOR_CODEX,
        five_hour_pct=20.0, seven_day_pct=45.0,
    )
    assert cx_mod.best_codex_row((r_busy, r_expired)) == r_expired

    r_5h_only = AccountRow(
        slot=-3, alias="fiveh", email="", is_active=False, vendor=VENDOR_CODEX,
        five_hour_pct=15.0, seven_day_pct=None,
    )
    assert cx_mod.best_codex_row((r_5h_only,)) == r_5h_only

    # safe_switch_codex_auth: security validations + concurrency + helpers
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        accts_dir = root / "codex-accounts"
        reg_path = root / "codex_accounts.json"
        dst_auth = root / "codex-home" / "auth.json"

        reg = cx_mod.Registry(reg_path)
        reg.upsert(cx_mod.RegistryEntry("acct-good-a", "work", True, 0))
        reg.upsert(cx_mod.RegistryEntry("acct-good-b", "personal", True, 1))
        _write_codex_auth(accts_dir / "acct-good-a" / "auth.json", "acct-good-a", exp=now + 86400)
        _write_codex_auth(accts_dir / "acct-good-b" / "auth.json", "acct-good-b", exp=now + 86400)

        # Path traversal rejected
        ok, msg = cx_mod.safe_switch_codex_auth("../etc", accounts_dir=accts_dir, auth_path=dst_auth)
        assert not ok and "invalid" in msg.lower(), msg
        ok, _ = cx_mod.safe_switch_codex_auth("a/b", accounts_dir=accts_dir, auth_path=dst_auth)
        assert not ok

        # Mode 0o644 rejected
        _write_codex_auth(accts_dir / "acct-leaky" / "auth.json", "acct-leaky", exp=now + 86400, mode=0o644)
        ok, msg = cx_mod.safe_switch_codex_auth("acct-leaky", accounts_dir=accts_dir, auth_path=dst_auth)
        assert not ok and "permissions" in msg.lower(), msg

        # Missing access_token rejected
        _write_codex_auth(accts_dir / "acct-noacc" / "auth.json", "acct-noacc", exp=now + 86400, include_access=False)
        ok, msg = cx_mod.safe_switch_codex_auth("acct-noacc", accounts_dir=accts_dir, auth_path=dst_auth)
        assert not ok and "access_token" in msg.lower(), msg

        # Mismatched account_id rejected
        _write_codex_auth(accts_dir / "acct-mismatch" / "auth.json", "acct-mismatch", exp=now + 86400, claimed_id="other-id")
        ok, msg = cx_mod.safe_switch_codex_auth("acct-mismatch", accounts_dir=accts_dir, auth_path=dst_auth)
        assert not ok and "mismatch" in msg.lower(), msg

        # Symlink src rejected in both safe_switch_codex_auth and CredentialStore.read
        sym_dir = accts_dir / "acct-sym"
        sym_dir.mkdir(parents=True)
        os.symlink(accts_dir / "acct-good-a" / "auth.json", sym_dir / "auth.json")
        ok, msg = cx_mod.safe_switch_codex_auth("acct-sym", accounts_dir=accts_dir, auth_path=dst_auth)
        assert not ok and "symlink" in msg.lower(), msg
        cstore = cx_mod.CredentialStore(accts_dir, auth_path=dst_auth)
        assert cstore.read("acct-sym") is None and "symlink" in (cstore.last_error or "").lower()

        # Alias resolution via registry_path works & concurrent threads stay clean
        results: list[tuple[bool, str]] = []
        def _worker(alias: str) -> None:
            results.append(
                cx_mod.safe_switch_codex_auth(
                    alias, accounts_dir=accts_dir, auth_path=dst_auth, registry_path=reg_path
                )
            )
        threads = [threading.Thread(target=_worker, args=("work" if i % 2 == 0 else "personal",)) for i in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert all(ok_flag for ok_flag, _ in results), results
        assert stat.S_IMODE(dst_auth.stat().st_mode) == 0o600
        assert not list(dst_auth.parent.glob("*.tmp"))

        # set_codex_enabled & rename_codex_alias helpers
        ok_dis, _ = cx_mod.set_codex_enabled("work", False, registry_path=reg_path)
        assert ok_dis
        assert [e.enabled for e in cx_mod.Registry(reg_path).entries() if e.account_id == "acct-good-a"] == [False]
        ok_ren, _ = cx_mod.rename_codex_alias("work", "work-main", registry_path=reg_path)
        assert ok_ren
        assert [e.alias for e in cx_mod.Registry(reg_path).entries() if e.account_id == "acct-good-a"] == ["work-main"]


# ---------------------------------------------------------------------------
# 2. Antigravity: 2026-11-30 / 2026-12-01 sunset, stale cap, in-flight, quiet log
# ---------------------------------------------------------------------------


def test_antigravity_sunset_dates_stale_cap_coalesce_quiet_log_and_security() -> None:
    nov_30 = float(calendar.timegm((2026, 11, 30, 12, 0, 0)))
    dec_01 = float(calendar.timegm((2026, 12, 1, 12, 0, 0)))
    health = agy_mod.AntigravityServiceHealth("operational", 0, "ok", nov_30)

    # Today 2026-11-30 -> sunset_today ("Sunsetting today")
    rows_today = agy_mod.resolve_model_matrix(
        plan_tier="pro",
        live_api_models={},
        cli_models=(),
        quota_buckets=(),
        service_health=health,
        api_key_configured=False,
        api_http_status=None,
        now=nov_30,
    )
    by_today = {r.model_id: r for r in rows_today}
    assert by_today["gemini-4-argon"].status == "sunset_today", by_today["gemini-4-argon"]
    assert by_today["gemini-4-argon"].status_label == "Sunsetting today"
    assert by_today["gemini-3.8-flash"].status == "sunset_today"
    assert by_today["gemini-4-neon"].status == "plan_ok"

    # Tomorrow 2026-12-01 -> retired ("Retired") and excluded from ready/plan_ok
    rows_tom = agy_mod.resolve_model_matrix(
        plan_tier="pro",
        live_api_models={},
        cli_models=(),
        quota_buckets=(),
        service_health=health,
        api_key_configured=False,
        api_http_status=None,
        now=dec_01,
    )
    by_tom = {r.model_id: r for r in rows_tom}
    assert by_tom["gemini-4-argon"].status == "retired"
    assert by_tom["gemini-4-argon"].status_label == "Retired"
    assert by_tom["gemini-3.8-flash"].status == "retired"

    # Expired statusline cap (resets_at_epoch <= now) clears instead of staying stuck Capped
    stale_cap = agy_mod.AntigravityQuotaBucket(
        "gemini-5h", "Gemini 5h", 0.0, 100.0, None, nov_30 - 60.0, "11:59", True
    )
    rows_cleared = agy_mod.resolve_model_matrix(
        plan_tier="pro",
        live_api_models={},
        cli_models=("gemini-4-neon",),
        quota_buckets=(stale_cap,),
        service_health=health,
        api_key_configured=False,
        api_http_status=None,
        now=nov_30,
    )
    by_clr = {r.model_id: r for r in rows_cleared}
    assert by_clr["gemini-4-neon"].status == "ready", by_clr["gemini-4-neon"]

    # parse_statusline_payload honors updated_at + reset_in_seconds expiration
    _plan, _model, buckets = agy_mod.parse_statusline_payload(
        {
            "updated_at": nov_30 - 7200.0,
            "quota": {"gemini-5h": {"remaining_fraction": 0.0, "reset_in_seconds": 3600, "disabled": True}},
        },
        now=nov_30,
    )
    assert buckets and not buckets[0].disabled and buckets[0].used_pct == 0.0

    # Concurrent refresh coalesces + unchanged refresh emits INFO log once + symlink rejected + shlex hook
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        real_key = root / "real.json"
        real_key.write_text('{"api_key":"AIzaTestKeyValue1234567890"}', encoding="utf-8")
        os.chmod(real_key, 0o600)
        sym_key = root / "sym_key.json"
        os.symlink(real_key, sym_key)
        key_val, _src, _url, err = agy_mod._load_gemini_api_key(path=sym_key, env={})
        assert key_val is None and "symlink" in err.lower(), err

        spaced = root / "dir with spaces" / "status'line.json"
        snip = json.loads(agy_mod.statusline_hook_snippet(target_path=spaced))
        cmd = snip["statusLine"]["command"]
        assert "PYTHONPATH=" in cmd
        tokens = shlex.split(cmd)
        assert str(spaced) in tokens

        probe_count = [0]
        gate = threading.Event()

        class _SlowTransport:
            def get(self, url: str, headers: Any, timeout: float) -> agy_mod.HttpResponse:
                probe_count[0] += 1
                gate.wait(timeout=2.0)
                return agy_mod.HttpResponse(200, {}, b"[]")

        logs: list[str] = []
        mon = agy_mod.AntigravityMonitor(
            snapshot_path=root / "snap.json",
            statusline_path=root / "no_sl.json",
            api_key_path=root / "no_key.json",
            app_plist_path=root / "no_app.plist",
            ide_plist_path=root / "no_ide.plist",
            config_json_path=root / "no_cfg.json",
            cli_settings_path=root / "no_cli.json",
            summaries_db_path=root / "no.db",
            discover_cli=False,
            transport=_SlowTransport(),
            now=lambda: nov_30,
            settings=lambda: {"antigravity_enabled": True, "antigravity_plan": "pro"},
            log=logs.append,
            env={},
        )
        snaps: list[agy_mod.AntigravitySnapshot] = []
        t1 = threading.Thread(target=lambda: snaps.append(mon.refresh(force=True)))
        t2 = threading.Thread(target=lambda: snaps.append(mon.refresh(force=True)))
        t1.start()
        time.sleep(0.05)
        t2.start()
        time.sleep(0.05)
        gate.set()
        t1.join()
        t2.join()
        assert probe_count[0] == 1, f"concurrent refresh launched {probe_count[0]} probes"
        assert len(snaps) == 2
        assert len(logs) == 1, f"expected 1 transition log, got {logs}"

        # Unchanged forced refresh emits ZERO duplicate log lines
        mon.refresh(force=True)
        assert len(logs) == 1, f"unchanged refresh spammed log: {logs}"


# ---------------------------------------------------------------------------
# 3. Accounts: Keychain debounce, force=True store_only, AS-OFF policy, guard, flips
# ---------------------------------------------------------------------------


def test_accounts_keychain_debounce_force_refresh_policy_guard_and_multihop() -> None:
    now = float(calendar.timegm((2026, 11, 30, 12, 0, 0)))

    # A. Keychain "keychain unavailable" debounces across repeated _build_rows on SAME snapshot
    def _snap(sentinel: str | None) -> Any:
        acc = SimpleNamespace(
            number="1",
            email="u@example.test",
            alias="main",
            usage_pct=15.0 if sentinel is None else None,
            weekly_pct=20.0 if sentinel is None else None,
            five_hour_resets_at=None,
            seven_day_resets_at=None,
            usage=SimpleNamespace(
                last_good=(
                    {"five_hour": {"pct": 15.0}, "seven_day": {"pct": 20.0}}
                    if sentinel is None
                    else None
                ),
                fetched_at=now,
                last_error=None,
                sentinel=sentinel,
            ),
            sentinel=sentinel,
            disabled=False,
            switchable=True,
        )
        return SimpleNamespace(accounts=(acc,), active_number="1")

    fake_backend = SimpleNamespace(
        sentinel_notes={
            "no credentials": "No credentials",
            "keychain unavailable": "Keychain timed out",
        },
        fresh_reset_strings=lambda w: None,
        roll_weekly=lambda w, _now: w,
    )
    src = accounts_mod.SwapAccountSource()
    src._backend = fake_backend  # type: ignore[assignment]
    src._wall = lambda: now

    # Pass 1: healthy slot 1
    src._build_rows(_snap(None))
    assert 1 in src._healthy_slots
    assert src.account_notes == {} if hasattr(src, "account_notes") else src._sentinels == {}

    # Pass 2: single snapshot with "keychain unavailable" called 4 times (rows/active/repaint)
    blip_snap = _snap("keychain unavailable")
    for _ in range(4):
        src._build_rows(blip_snap)
        assert src._sentinels == {}, "single-snapshot blip must remain suppressed across repeated builds"

    # Pass 3: second distinct snapshot with "keychain unavailable" surfaces sentinel
    src._build_rows(_snap("keychain unavailable"))
    assert 1 in src._sentinels, "second distinct snapshot must surface sentinel"

    # B. refresh(force=True) passes store_only=False even when _engine is active; AS-OFF syncs policy
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        settings_file = root / "settings.json"
        settings_file.write_text(json.dumps({"autoswitch": {"threshold": 82.0, "strategy": "consume-first"}}), encoding="utf-8")

        take_calls: list[dict[str, bool]] = []
        policy_box = [SimpleNamespace(threshold=82.0, strategy="consume-first", model="all")]

        class _SnapSrc:
            def take(self, *, full: bool = False, store_only: bool = False) -> Any:
                take_calls.append({"full": full, "store_only": store_only})
                return _snap(None)

        be = SimpleNamespace(
            backup_dir=root,
            snapshot_source=_SnapSrc(),
            switcher=SimpleNamespace(),
            settings_path=lambda d: Path(d) / "settings.json",
            load_policy=lambda _d: policy_box[0],
            sentinel_notes={},
            fresh_reset_strings=lambda w: None,
            roll_weekly=lambda w, _now: w,
        )
        src2 = accounts_mod.SwapAccountSource(settings={"autoswitch_enabled": False})
        src2._backend = be  # type: ignore[assignment]
        src2._wall = lambda: now

        # Autoswitch OFF: refresh() picks up policy from settings.json
        src2.refresh(force=True)
        assert src2.cached_autoswitch_threshold() == 82.0
        assert src2.cached_autoswitch_strategy() == "consume-first"

        # Settings edit on disk while autoswitch stays OFF refreshes cached policy on next tick
        policy_box[0] = SimpleNamespace(threshold=93.0, strategy="best", model="all")
        settings_file.write_text(json.dumps({"autoswitch": {"threshold": 93.0, "strategy": "best", "extra": 1}}), encoding="utf-8")
        os.utime(settings_file, (now + 5, now + 5))
        src2.refresh(force=True)
        assert src2.cached_autoswitch_threshold() == 93.0
        assert src2.cached_autoswitch_strategy() == "best"

        # With active engine: force=False -> store_only=True; force=True -> store_only=False
        src2._engine = object()
        take_calls.clear()
        src2._snapshot_at = 0.0
        src2.refresh(force=False)
        assert take_calls[-1] == {"full": False, "store_only": True}
        src2.refresh(force=True)
        assert take_calls[-1] == {"full": True, "store_only": False}

        # C. Multi-hop 1->2->3 swap log is "cswap", while opposite 1->5 on 5->1 flip is still "ghost"
        swap_log = root / "claude-swap.log"
        t_str = dt.datetime.fromtimestamp(now - 5).strftime("%Y-%m-%d %H:%M:%S,000")
        swap_log.write_text(
            f"{t_str} - INFO - Switched from account 1 to 2\n"
            f"{t_str} - INFO - Switched from account 2 to 3\n",
            encoding="utf-8",
        )
        assert src2._classify_flip("1", "3", now - 60) == "cswap"
        swap_log.write_text(f"{t_str} - INFO - Switched from account 1 to 5\n", encoding="utf-8")
        os.utime(swap_log, (now + 2, now + 2))
        assert src2._classify_flip("5", "1", now - 60) == "ghost"

        # D. _hours_until_reset_label handles "Tom HH:MM" and "Mon HH:MM"
        hrs_tom = accounts_mod._hours_until_reset_label("Tom 13:00", now)
        assert hrs_tom is not None and 1.0 <= hrs_tom <= 48.0, hrs_tom
        hrs_mon = accounts_mod._hours_until_reset_label("Mon 20:00", now)
        assert hrs_mon is not None and hrs_mon > 0.0, hrs_mon

        # E. _thinking_guard_policy uses min(cur_thresh, 88.0) when cur_weekly is None
        #    and suppresses bypass INFO log when busy_count == 0
        @dataclass
        class _Pol:
            threshold: float = 90.0
            weekly_threshold: float | None = None

        log_records: list[str] = []

        class _Cap(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                log_records.append(record.getMessage())

        cap_logger = logging.getLogger("test_guard_reliability")
        cap_logger.setLevel(logging.INFO)
        cap_logger.addHandler(_Cap())
        gsrc = accounts_mod.SwapAccountSource(settings={"belkins_thinking_guard": True}, logger=cap_logger)
        gsrc._rows_cache = (
            AccountRow(
                slot=1, alias="main", email="", is_active=True, vendor=VENDOR_CLAUDE,
                five_hour_pct=10.0, seven_day_pct=20.0, switchable=True,
            ),
        )
        gsrc.notify_local_limit_hit("rate_limit")
        empty_sessions = root / "empty_sessions"
        empty_sessions.mkdir()
        old_env = os.environ.get("CC_USAGE_WIDGET_SESSIONS_DIR")
        os.environ["CC_USAGE_WIDGET_SESSIONS_DIR"] = str(empty_sessions)
        try:
            res_pol = gsrc._thinking_guard_policy(SimpleNamespace(), _Pol(threshold=90.0, weekly_threshold=None))
            assert res_pol is not None and res_pol.weekly_threshold == 88.0, res_pol
            assert not any("thinking guard bypassed" in m for m in log_records), log_records
        finally:
            if old_env is None:
                os.environ.pop("CC_USAGE_WIDGET_SESSIONS_DIR", None)
            else:
                os.environ["CC_USAGE_WIDGET_SESSIONS_DIR"] = old_env

        # F. _clear_stale_credit_cache rejects symlinked ~/.claude.json
        real_cfg = root / "real_claude.json"
        real_cfg.write_text(json.dumps({"cachedExtraUsageDisabledReason": "out_of_credits", "theme": "dark"}), encoding="utf-8")
        sym_cfg = root / "sym_claude.json"
        os.symlink(real_cfg, sym_cfg)
        assert accounts_mod._clear_stale_credit_cache(SimpleNamespace(_get_claude_config_path=lambda: sym_cfg)) is False
        assert "cachedExtraUsageDisabledReason" in json.loads(real_cfg.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# 4. Contracts, Resets, Pricing
# ---------------------------------------------------------------------------


def test_contracts_resets_and_pricing_fixes() -> None:
    # AccountRow.max_pct ignores expired_windows
    row = AccountRow(
        slot=1, alias="a", email="", is_active=True,
        five_hour_pct=100.0, seven_day_pct=14.0, expired_windows=("five_hour",),
    )
    assert row.max_pct == 14.0
    assert row.needs_attention is False
    all_exp = AccountRow(
        slot=1, alias="a", email="", is_active=True,
        five_hour_pct=100.0, seven_day_pct=None, expired_windows=("five_hour",),
    )
    assert all_exp.max_pct is None and all_exp.needs_attention is False

    # resets.parse_reset_epoch recent-past 30m grace (14:00 at 14:05 stays today 14:00, not +24h)
    base_1405 = dt.datetime(2026, 11, 30, 14, 5, 0).timestamp()
    expected_1400 = dt.datetime(2026, 11, 30, 14, 0, 0).timestamp()
    assert resets_mod.parse_reset_epoch("14:00", now=base_1405) == expected_1400
    assert resets_mod.parse_reset_epoch("Mon 14:00", now=base_1405) == expected_1400

    # resets._credit_used_pct ignores expired_windows
    assert resets_mod._credit_used_pct(all_exp) is None
    assert resets_mod._credit_used_pct(row) == 14.0

    # resets Tier-4 Advisor copy & Codex pseudo-slot 0 isolation from Claude account_notes
    locked_claude = (
        AccountRow(slot=1, alias="c1", email="", is_active=True, vendor=VENDOR_CLAUDE, switchable=False),
        AccountRow(slot=2, alias="c2", email="", is_active=False, vendor=VENDOR_CLAUDE, switchable=False),
    )
    rad_c = resets_mod.build_fleet_reset_radar(
        accounts=locked_claude,
        quota_rows=(),
        account_notes={1: "re-login needed", 2: "re-login needed"},
        now=base_1405,
    )
    assert rad_c.recommendation is not None
    assert "bswap login" in rad_c.recommendation.detail and "bswap add" not in rad_c.recommendation.detail

    locked_codex = (
        AccountRow(slot=-1, alias="x1", email="", is_active=True, vendor=VENDOR_CODEX, attention_note="relogin", attention_kind="warn"),
        AccountRow(slot=-2, alias="x2", email="", is_active=False, vendor=VENDOR_CODEX, attention_note="relogin", attention_kind="warn"),
    )
    rad_x = resets_mod.build_fleet_reset_radar(accounts=(), quota_rows=locked_codex, now=base_1405)
    assert rad_x.recommendation is not None
    assert "bswap codex login" in rad_x.recommendation.detail

    # Claude note on slot 0 must NOT poison Codex pseudo-slot 0 row
    codex_pseudo = AccountRow(slot=0, alias="Codex", email="", is_active=False, vendor=VENDOR_CODEX, seven_day_pct=10.0)
    rad_iso = resets_mod.build_fleet_reset_radar(
        accounts=(),
        quota_rows=(codex_pseudo,),
        account_notes={0: "re-login needed"},
        now=base_1405,
    )
    assert rad_iso.capacity.codex_locked_relogin_seats == 0

    # pricing: gpt-6.2-astra and gpt-6.2-sol are known & priced; codex-auto-review stays unpriced
    usage = ModelUsage(input=1_000_000, output=1_000_000)
    assert pricing_mod.is_known("codex:gpt-6.2-astra")
    assert pricing_mod.canonical_key("gpt-6.2-astra") == "codex:gpt-6.2-astra"
    assert abs(pricing_mod.cost_usd("codex:gpt-6.2-astra", usage, dt.date(2026, 11, 30)) - 60.0) < 1e-9
    assert pricing_mod.is_known("codex:gpt-6.2-sol")
    assert abs(pricing_mod.cost_usd("codex:gpt-6.2-sol", usage, dt.date(2026, 11, 30)) - 12.0) < 1e-9
    assert not pricing_mod.is_known("codex:codex-auto-review")


# ---------------------------------------------------------------------------
# 5. History, Attribution, Fleet, Indexers
# ---------------------------------------------------------------------------


def test_history_readonly_no_ddl_email_scrub_max_cap_and_ring_bound() -> None:
    now = float(calendar.timegm((2026, 11, 30, 12, 0, 0)))
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        db = root / "history.sqlite"
        store = hist_mod.HistoryStore(db)
        store.upsert_day("2026-11-30", DayRollup(day="2026-11-30", models={"claude-opus-5-5": ModelUsage(input=100)}), pricing_mod.DEFAULT_PRICING, now=now)

        # Email PII stripped in quota_samples_ring; MAX(is_capped) preserved mid-bucket; unchanged skipped
        capped_row = AccountRow(
            slot=-1, alias="alice.secret@belkins.io · a1b2c3d4", email="alice.secret@belkins.io",
            is_active=True, vendor=VENDOR_CODEX, five_hour_pct=100.0, seven_day_pct=40.0,
        )
        reset_row = AccountRow(
            slot=-1, alias="alice.secret@belkins.io · a1b2c3d4", email="alice.secret@belkins.io",
            is_active=True, vendor=VENDOR_CODEX, five_hour_pct=0.0, seven_day_pct=40.0,
        )
        assert store.record_quota_samples((capped_row,), now=now) == 1
        assert store.record_quota_samples((capped_row,), now=now + 60) == 0, "identical batch must be skipped"
        assert store.record_quota_samples((reset_row,), now=now + 120) == 1
        with contextlib.closing(sqlite3.connect(str(db))) as conn:
            rows = conn.execute("SELECT alias, max_pct, is_capped FROM quota_samples_ring").fetchall()
        assert rows == [("a1b2c3d4", 100.0, 1)], rows
        assert b"alice.secret@belkins.io" not in db.read_bytes()

        # 90-day ring buffer overwrites wrapped slot instead of growing unboundedly
        assert store.record_quota_samples((reset_row,), now=now + 90 * 86400) == 1
        with contextlib.closing(sqlite3.connect(str(db))) as conn:
            cnt = conn.execute("SELECT COUNT(*) FROM quota_samples_ring").fetchone()[0]
            capped_after_wrap = conn.execute("SELECT is_capped FROM quota_samples_ring").fetchone()[0]
        assert cnt == 1 and capped_after_wrap == 0

        # Read-only queries run with ZERO write lock / DDL (verified on chmod 0o444 DB!)
        os.chmod(db, 0o444)
        try:
            ro_store = hist_mod.HistoryStore(db)
            assert ro_store.count() == 1
            assert len(ro_store.rows()) == 1
            assert ro_store.days() == ("2026-11-30",)
            assert ro_store.project_rows() == ()
            _ = ro_store.wall_hours_by_account(since_epoch=now)
        finally:
            os.chmod(db, 0o600)

        # Atomic 0o600 export leaves no .tmp files
        exp_dir = root / "exports"
        exp = hist_mod.export_history(store, pricing_mod.DEFAULT_PRICING, directory=exp_dir, fmt="csv", today="2026-11-30")
        assert stat.S_IMODE(exp.stat().st_mode) == 0o600
        assert not list(exp_dir.glob("*.tmp"))


def test_attribution_pruned_retract_silent_atomic_save_and_deepcopy() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "attribution.json"
        logs: list[str] = []
        store = attr_mod.AttributionStore(path=path, keep_days=30, logger=logs.append)
        old_scope = attr_mod.Attribution(vendor=VENDOR_CLAUDE, project="alpha", session="sess-old")
        new_scope = attr_mod.Attribution(vendor=VENDOR_CLAUDE, project="alpha", session="sess-new")
        store.merge([
            (old_scope, DayRollup(day="2026-11-20", models={"claude-opus-5-5": ModelUsage(input=1000)})),
            (new_scope, DayRollup(day="2026-11-30", models={"claude-opus-5-5": ModelUsage(input=500)})),
        ])
        store.prune(today="2026-11-30")
        # Session for 2026-11-20 was pruned (SESSION_KEEP_DAYS=2), project survives.
        # Retracting 2026-11-20 must retract project cleanly with ZERO clamp warning!
        clamped = store.retract([(old_scope, DayRollup(day="2026-11-20", models={"claude-opus-5-5": ModelUsage(input=1000)}))])
        assert clamped == 0 and not logs, (clamped, logs)
        store.save(force=True)
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert not list(Path(tmp).glob("*.tmp"))


def test_fleet_and_codex_indexer_fixes() -> None:
    assert "bswap run" in fleet_mod.PIN_HINT
    # Numeric procStart for a dead/nonexistent PID returns False (not blindly True!)
    assert fleet_mod._stdlib_pid_matches_proc_start(999_999_999, "1700000000") is False

    # Generic tool traceback result(is_error=True) mentioning "hit your limit" does not false-positive
    tb_tail = (
        json.dumps(
            {
                "type": "result",
                "is_error": True,
                "result": "Traceback (most recent call last):\n  File \"test.py\", line 10\nAssertionError: hit your limit",
            }
        )
        + "\n"
    ).encode("utf-8")
    assert fleet_mod._analyze_interruption_tail(tb_tail, truncated=False) == (False, False)

    # CodexQuota.from_rate_limits handles swapped primary=300m / secondary=10080m
    now = float(calendar.timegm((2026, 11, 30, 12, 0, 0)))
    swapped = cx_idx_mod.CodexQuota.from_rate_limits(
        {
            "plan_type": "pro",
            "primary": {"used_percent": 22.0, "window_minutes": 300, "resets_at": now + 3600},
            "secondary": {"used_percent": 65.0, "window_minutes": 10080, "resets_at": now + 86400},
        },
        observed_at=now,
    )
    assert swapped is not None
    assert swapped.five_hour_pct == 22.0
    assert swapped.used_percent == 65.0 and swapped.window_minutes == 10080

    # CodexIndexer prunes aged-out live entries outside lookback window + atomic 0o600 write
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        sess_dir = root / "sessions"
        sess_dir.mkdir()
        old_rollout = sess_dir / "old.jsonl"
        old_rollout.write_text(
            json.dumps({"timestamp": "2026-09-01T12:00:00Z", "type": "turn_context", "payload": {"model": "gpt-6.2-sol"}}) + "\n",
            encoding="utf-8",
        )
        old_ts = float(calendar.timegm((2026, 9, 1, 12, 0, 0)))
        os.utime(old_rollout, (old_ts, old_ts))
        state_path = root / "codex_scan_state.json"

        # Seed aged entry into scan state, then run a full pass on 2026-11-30 (30d window)
        cidx = cx_idx_mod.CodexIndexer(
            sessions_dir=sess_dir,
            state_path=state_path,
            lookback_days=30,
            now=lambda: now,
        )
        cidx._states[str(old_rollout)] = cx_idx_mod.FileScanState(
            inode=old_rollout.stat().st_ino,
            size=old_rollout.stat().st_size,
            mtime=old_ts,
            offset=old_rollout.stat().st_size,
            ledger=(),
        )
        cidx._states_loaded = True
        cidx.scan_once()
        assert str(old_rollout) not in cidx._states, "aged-out live codex entry must be pruned"
        assert stat.S_IMODE(state_path.stat().st_mode) == 0o600
        assert not list(root.glob("*.tmp"))

        # indexer._write_json_atomic writes 0o600 via unique temp file with zero leftovers
        idx_target = root / "idx_state.json"
        assert idx_mod._write_json_atomic(str(idx_target), {"ok": True})
        assert stat.S_IMODE(idx_target.stat().st_mode) == 0o600
        assert not list(root.glob("*.tmp"))


def main() -> int:
    tests = [
        (name, obj)
        for name, obj in globals().items()
        if name.startswith("test_") and callable(obj)
    ]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"pass  {name}")
        except Exception:
            failed += 1
            print(f"FAIL  {name}")
            import traceback
            traceback.print_exc()
    print(f"\n{len(tests) - failed} passed, {failed} failed, out of {len(tests)}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
