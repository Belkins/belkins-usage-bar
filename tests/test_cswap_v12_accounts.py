"""Unit tests for dual claude-swap v0.28.0 + v1.2.0+ (and 1.3.0b1) compatibility
in ``cc_usage_widget.accounts``.

Covers:
  1. ``_TESTED_CLAUDE_SWAP_PREFIX`` accepting ``1.2.0`` without startup warnings
     (and warning on untested majors).
  2. ``v1.1+`` distinct error codes ``oauth_not_allowed_for_organization`` (standing
     403) and ``tls-cert`` (TLS certificate guidance), plus ``ERROR_NOTES`` lookup.
  3. Dynamic ``supported_autoswitch_strategies()``, ``read_autoswitch_strategy()``,
     ``set_autoswitch_strategy()`` (module + ``SwapAccountSource`` / ``AccountMonitor``),
     and ``read_account_priorities()`` / ``set_account_priority()`` (`0..1000`,
     unset, validation, and switcher delegation).
  4. Live ``subscription_plan`` (``claude_swap.subscription`` + dict fallback) over
     ``_stored_plan()``: Ultra weekly-only (``five_hour=None``) allowed by Fable
     Guard, lapsed/expired plans excluded by Fable Guard with ``plan_expired=True``.
  5. ``(st_ino, st_mtime_ns, st_size)`` cache invalidation on same-second/same-ns
     size and inode changes for ``_plan_cache``, ``_identities_cache``,
     ``_state_cache``, and ``_enabled_cache``.
  6. Safe ``AccountRow`` population of ``login_expires_at``, ``plan_expired``,
     ``priority``, and ``per_account_threshold``.
  7. Forward-compat for ``main`` (``1.3.0b1``): ``no-verified-target`` in
     ``_NO_TARGET_REASONS``, ``settings.local.json`` stat invalidation & overlay,
     ``settings_write_path``, and dynamic threshold floor via ``SETTING_SPECS``.

Run directly (works with both bare ``python3`` and the ``claude-swap`` venv)::

    CC_USAGE_WIDGET_NO_REVEAL=1 python3 tests/test_cswap_v12_accounts.py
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
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any, Iterator

os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cc_usage_widget import accounts as accounts_mod  # noqa: E402
try:
    from cc_usage_widget import app as app_mod  # noqa: E402
except ImportError:  # bare python3 without rumps
    app_mod = None  # type: ignore[assignment]
from cc_usage_widget.contracts import (  # noqa: E402
    ALERT_NO_TARGET,
    FETCH_FAILING_MIN_FAILURES,
    AccountRow,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


@contextlib.contextmanager
def _fake_modules(overrides: dict[str, ModuleType | None]) -> Iterator[None]:
    """Temporarily inject/replace entries in ``sys.modules``.

    Passing ``None`` stores ``None`` in ``sys.modules`` (PEP 302 import block)
    so ``importlib.import_module`` raises ``ModuleNotFoundError`` instead of
    re-importing an installed module from disk.
    """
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
    return dt.datetime.fromtimestamp(epoch, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _past_iso() -> str:
    return "2026-09-12T18:10:00Z"


def _snap_account(
    slot: int,
    *,
    alias: str = "",
    email: str | None = None,
    is_active: bool = False,
    five_hour_pct: float | None = 10.0,
    seven_day_pct: float | None = 20.0,
    fable_pct: float | None = None,
    resets_at: str | None = None,
    last_error: str | None = None,
    consecutive_failures: int = 0,
    fetched_at: float | None = None,
    sentinel: str | None = None,
    subscription_plan: Any = None,
    login_expires_at: Any = None,
    policy: Any = None,
    disabled: bool = False,
    switchable: bool = True,
) -> SimpleNamespace:
    last_good: dict[str, Any] = {}
    if five_hour_pct is not None:
        w5: dict[str, Any] = {"pct": five_hour_pct}
        if resets_at is not None:
            w5["resets_at"] = resets_at
        last_good["five_hour"] = w5
    if seven_day_pct is not None:
        w7: dict[str, Any] = {"pct": seven_day_pct}
        if resets_at is not None:
            w7["resets_at"] = resets_at
        last_good["seven_day"] = w7
    if fable_pct is not None:
        ws: dict[str, Any] = {"name": "Fable", "pct": fable_pct}
        if resets_at is not None:
            ws["resets_at"] = resets_at
        last_good["scoped"] = [ws]

    entry = SimpleNamespace(
        last_good=last_good if last_good else None,
        fetched_at=fetched_at,
        age_s=0.0 if fetched_at is not None else None,
        sentinel=sentinel,
        last_error=last_error,
        consecutive_failures=consecutive_failures,
    )
    acc = SimpleNamespace(
        number=str(slot),
        email=email or f"synthetic-{slot}@example.invalid",
        alias=alias or f"slot-{slot}",
        is_active=is_active,
        disabled=disabled,
        switchable=switchable,
        usage=entry,
        org_name="",
    )
    if subscription_plan is not None:
        acc.subscription_plan = subscription_plan
    if login_expires_at is not None:
        acc.login_expires_at = login_expires_at
    if policy is not None:
        acc.policy = policy
    return acc


def _fake_roll(window: Any, now: float) -> Any:
    if not isinstance(window, dict):
        return window
    raw = window.get("resets_at")
    if not isinstance(raw, str):
        return window
    try:
        ts = dt.datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return window
    if ts > now:
        return window
    rolled = dict(window)
    rolled["pct"] = 0.0
    rolled["resets_at"] = _iso_utc(now + 7 * 86400.0)
    return rolled


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# 1. Version prefix compatibility (0.26..1.2 without warning)
# ---------------------------------------------------------------------------


def test_tested_claude_swap_prefix_accepts_v12_without_startup_warning() -> None:
    for ver in ("0.26.0", "0.27.1", "0.28.0", "0.29.0", "0.30.0", "1.0.0", "1.1.0", "1.2.0", "1.2.4"):
        assert ver.startswith(accounts_mod._TESTED_CLAUDE_SWAP_PREFIX), ver
    assert not "2.0.0".startswith(accounts_mod._TESTED_CLAUDE_SWAP_PREFIX)

    # Build a minimal synthetic claude_swap module hierarchy so _import_backend
    # can be exercised identically with or without claude_swap installed.
    with tempfile.TemporaryDirectory() as tmp:
        bdir = Path(tmp)
        pkg = ModuleType("claude_swap")
        mod_auto = ModuleType("claude_swap.autoswitch")
        mod_auto.STATE_FILENAME = "autoswitch_state.json"  # type: ignore[attr-defined]
        mod_auto.AutoSwitchEngine = object  # type: ignore[attr-defined]
        mod_oauth = ModuleType("claude_swap.oauth")
        mod_oauth.fresh_reset_strings = lambda _w: None  # type: ignore[attr-defined]
        mod_oauth.ERROR_NOTES = {"tls-cert": "TLS CA bundle issue"}  # type: ignore[attr-defined]
        mod_settings = ModuleType("claude_swap.settings")
        mod_settings.SETTINGS_SCHEMA_VERSION = 1  # type: ignore[attr-defined]
        mod_settings.atomic_write_json = _write_json  # type: ignore[attr-defined]
        mod_settings.load_settings = lambda _d: SimpleNamespace(threshold=85.0, strategy="weekly-first")  # type: ignore[attr-defined]
        mod_settings.settings_path = lambda d: Path(d) / "settings.json"  # type: ignore[attr-defined]
        mod_settings.settings_write_path = lambda d: Path(d) / "settings.local.json"  # type: ignore[attr-defined]
        mod_snap = ModuleType("claude_swap.snapshot_source")
        mod_snap.SnapshotSource = lambda sw: SimpleNamespace(switcher=sw)  # type: ignore[attr-defined]
        mod_sw = ModuleType("claude_swap.switcher")
        mod_sw.SENTINEL_NOTES = {"re-login needed": "Re-login needed"}  # type: ignore[attr-defined]
        mod_sw.ClaudeAccountSwitcher = lambda: SimpleNamespace(backup_dir=bdir)  # type: ignore[attr-defined]
        mod_mb = ModuleType("claude_swap.menubar")
        mod_mb._rolled_weekly_window = lambda w, _n: w  # type: ignore[attr-defined]
        pkg.settings = mod_settings  # type: ignore[attr-defined]

        overrides = {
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
                importlib.metadata.version = lambda _name: "1.2.0"  # type: ignore[assignment]
                backend = accounts_mod._import_backend(SimpleNamespace(backup_dir=bdir))
                assert backend.settings_write_path is not None
                assert backend.settings_write_path(bdir) == bdir / "settings.local.json"
                assert backend.error_notes and backend.error_notes.get("tls-cert") == "TLS CA bundle issue"
                warns = [r.getMessage() for r in handler.records if r.levelno >= logging.WARNING]
                assert not warns, f"unexpected warning for 1.2.0: {warns}"

                # Untested future major STILL warns cleanly without refusing
                importlib.metadata.version = lambda _name: "2.0.0"  # type: ignore[assignment]
                accounts_mod._import_backend(SimpleNamespace(backup_dir=bdir))
                warns2 = [r.getMessage() for r in handler.records if r.levelno >= logging.WARNING]
                assert any("2.0.0" in w for w in warns2), warns2
        finally:
            importlib.metadata.version = orig_version
            accounts_mod.LOGGER.removeHandler(handler)


# ---------------------------------------------------------------------------
# 2. v1.1+ error codes: oauth_not_allowed_for_organization, tls-cert, ERROR_NOTES
# ---------------------------------------------------------------------------


def test_v11_error_codes_and_error_notes_classify_into_fetch_failing() -> None:
    past = _past_iso()
    fetched_old = dt.datetime(2026, 9, 12, 18, 10, tzinfo=dt.timezone.utc).timestamp()

    # Below threshold: blip ignored
    blip = SimpleNamespace(
        last_error="oauth_not_allowed_for_organization",
        consecutive_failures=FETCH_FAILING_MIN_FAILURES - 1,
        fetched_at=fetched_old,
    )
    assert accounts_mod._fetch_failing_code(blip) is None

    # Standing oauth_not_allowed_for_organization -> 403
    org_entry = SimpleNamespace(
        last_error="oauth_not_allowed_for_organization",
        consecutive_failures=FETCH_FAILING_MIN_FAILURES,
        fetched_at=fetched_old,
    )
    assert accounts_mod._fetch_failing_code(org_entry) == 403

    # Standing tls-cert -> "tls-cert"
    tls_entry = SimpleNamespace(
        last_error="tls-cert: CERTIFICATE_VERIFY_FAILED",
        consecutive_failures=FETCH_FAILING_MIN_FAILURES,
        fetched_at=fetched_old,
    )
    assert accounts_mod._fetch_failing_code(tls_entry) == "tls-cert"

    # Full _build_rows classification + ERROR_NOTES consultation + stale window expiry
    src = accounts_mod.SwapAccountSource(settings={"autoswitch_enabled": False})
    src._backend = SimpleNamespace(  # type: ignore[assignment]
        roll_weekly=_fake_roll,
        fresh_reset_strings=lambda _w: None,
        sentinel_notes={},
        error_notes={
            "oauth_not_allowed_for_organization": "org admin blocked OAuth usage endpoint",
            "tls-cert": "corporate proxy root CA untrusted",
        },
    )
    acc_org = _snap_account(
        3,
        alias="corp-org",
        five_hour_pct=88.0,
        seven_day_pct=41.0,
        fable_pct=37.0,
        resets_at=past,
        last_error="oauth_not_allowed_for_organization",
        consecutive_failures=5,
        fetched_at=fetched_old,
    )
    acc_tls = _snap_account(
        4,
        alias="proxy-seat",
        five_hour_pct=15.0,
        seven_day_pct=22.0,
        resets_at=past,
        last_error="tls-cert",
        consecutive_failures=4,
        fetched_at=fetched_old,
    )
    rows = {
        r.slot: r
        for r in src._build_rows(SimpleNamespace(active_number="3", accounts=(acc_org, acc_tls)))
    }
    kinds = src.sentinel_kinds()
    notes = src.sentinels()

    assert kinds[3] == accounts_mod.FETCH_FAILING_KIND, kinds
    assert "HTTP 403" in notes[3], notes[3]
    assert "org admin blocked OAuth usage endpoint" in notes[3], notes[3]
    assert "5 failed polls" in notes[3], notes[3]
    if app_mod is not None:
        assert app_mod._title_note(notes[3], kinds[3]) == "⚠ 403"
    # Stale windows MUST be marked expired so we never render stale quota as live!
    for win in ("five_hour", "seven_day", "Fable"):
        assert win in rows[3].expired_windows, (win, rows[3].expired_windows)

    assert kinds[4] == accounts_mod.FETCH_FAILING_KIND, kinds
    assert "TLS certificate" in notes[4], notes[4]
    assert "SSL_CERT_FILE" in notes[4], notes[4]
    assert "corporate proxy root CA untrusted" in notes[4], notes[4]
    assert "4 failed polls" in notes[4], notes[4]
    for win in ("five_hour", "seven_day"):
        assert win in rows[4].expired_windows, (win, rows[4].expired_windows)

    # Interleaved http-429 backoff with unchanged fetched_at keeps FETCH_FAILING_KIND alive
    acc_org_429 = _snap_account(
        3,
        alias="corp-org",
        five_hour_pct=88.0,
        seven_day_pct=41.0,
        resets_at=past,
        last_error="http-429, retry-after 3600s",
        consecutive_failures=6,
        fetched_at=fetched_old,
    )
    src._build_rows(SimpleNamespace(active_number="3", accounts=(acc_org_429,)))
    assert src.sentinel_kinds().get(3) == accounts_mod.FETCH_FAILING_KIND


# ---------------------------------------------------------------------------
# 3. Dynamic autoswitch strategies & account priorities
# ---------------------------------------------------------------------------


def test_dynamic_strategies_and_module_and_monitor_helpers() -> None:
    assert accounts_mod.AccountMonitor is accounts_mod.SwapAccountSource

    with tempfile.TemporaryDirectory() as tmp:
        bdir = Path(tmp)

        # A. v1.2+ claude_swap.settings exposing all 4 AUTOSWITCH_STRATEGIES
        mod_settings = ModuleType("claude_swap.settings")
        mod_settings.AUTOSWITCH_STRATEGIES = (  # type: ignore[attr-defined]
            "best",
            "weekly-first",
            "consume-first",
            "priority-consume-first",
        )
        mod_settings.SETTINGS_SCHEMA_VERSION = 1  # type: ignore[attr-defined]
        mod_settings.settings_path = lambda d: Path(d) / "settings.json"  # type: ignore[attr-defined]
        mod_settings.atomic_write_json = _write_json  # type: ignore[attr-defined]

        with _fake_modules({"claude_swap.settings": mod_settings}):
            strats = accounts_mod.supported_autoswitch_strategies()
            assert strats == ("best", "weekly-first", "consume-first", "priority-consume-first"), strats

            ok, msg = accounts_mod.set_autoswitch_strategy("weekly-first", backup_dir=bdir)
            assert ok and "weekly-first" in msg, (ok, msg)
            assert accounts_mod.read_autoswitch_strategy(backup_dir=bdir) == "weekly-first"

            ok2, msg2 = accounts_mod.set_autoswitch_strategy("priority-consume-first", backup_dir=bdir)
            assert ok2 and "priority-consume-first" in msg2, (ok2, msg2)
            assert accounts_mod.read_autoswitch_strategy(backup_dir=bdir) == "priority-consume-first"

            # Monitor / SwapAccountSource methods match
            src = accounts_mod.AccountMonitor(settings={})
            src._backend = SimpleNamespace(  # type: ignore[assignment]
                backup_dir=bdir,
                settings_path=lambda d: Path(d) / "settings.json",
                settings_write_path=lambda d: Path(d) / "settings.json",
                write_json=_write_json,
                schema_version=1,
                load_policy=lambda d: SimpleNamespace(
                    strategy=json.loads((Path(d) / "settings.json").read_text())["autoswitch"]["strategy"]
                ),
            )
            assert src.autoswitch_strategy() == "priority-consume-first"
            assert src.set_autoswitch_strategy("weekly-first") is True
            assert src.autoswitch_strategy() == "weekly-first"
            assert src.set_autoswitch_strategy("bogus-strategy") is False

        # B. v0.28 fallback (only best + consume-first): writing weekly-first rejected cleanly,
        #    while reading an already-configured weekly-first file NEVER coerces to best!
        mod_v028 = ModuleType("claude_swap.settings")
        mod_v028.SETTING_SPECS = {  # type: ignore[attr-defined]
            "autoswitch.strategy": SimpleNamespace(choices=("best", "consume-first")),
        }
        mod_v028.settings_path = lambda d: Path(d) / "settings.json"  # type: ignore[attr-defined]
        mod_v028.atomic_write_json = _write_json  # type: ignore[attr-defined]
        mod_v028.load_settings = lambda _d: SimpleNamespace(strategy="best")  # type: ignore[attr-defined]

        with _fake_modules({"claude_swap.settings": mod_v028}):
            assert accounts_mod.supported_autoswitch_strategies() == ("best", "consume-first")
            assert accounts_mod.read_autoswitch_strategy(backup_dir=bdir) == "weekly-first"
            ok_old, err_old = accounts_mod.set_autoswitch_strategy("priority-consume-first", backup_dir=bdir)
            assert ok_old is False and "uv tool upgrade claude-swap" in err_old, (ok_old, err_old)

            # Even if v0.28 load_policy clamps to "best", SwapAccountSource.autoswitch_strategy
            # still sees "weekly-first" from settings.json rather than silently coercing!
            src_v028 = accounts_mod.SwapAccountSource(settings={})
            src_v028._backend = SimpleNamespace(  # type: ignore[assignment]
                backup_dir=bdir,
                settings_path=lambda d: Path(d) / "settings.json",
                write_json=_write_json,
                schema_version=1,
                load_policy=lambda _d: SimpleNamespace(strategy="best"),
            )
            assert src_v028.autoswitch_strategy() == "weekly-first"
            assert src_v028.set_autoswitch_strategy("weekly-first") is False
            assert "upgrade" in (src_v028.last_error or "").lower()


def test_account_priority_validation_persistence_unset_and_delegation() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        bdir = Path(tmp)
        seq_path = bdir / "sequence.json"
        _write_json(
            seq_path,
            {
                "activeAccountNumber": "1",
                "accounts": {
                    "1": {"email": "a@example.invalid"},
                    "2": {"email": "b@example.invalid", "priority": 50},
                },
            },
        )

        assert accounts_mod.read_account_priorities(backup_dir=bdir) == {1: 0, 2: 50}

        # Valid boundary values
        ok, _ = accounts_mod.set_account_priority(1, 0, backup_dir=bdir)
        assert ok is True
        ok, _ = accounts_mod.set_account_priority(1, 1000, backup_dir=bdir)
        assert ok is True
        assert accounts_mod.read_account_priorities(backup_dir=bdir) == {1: 1000, 2: 50}

        # Unset with None -> pops "priority" and reads back as 0
        ok, msg = accounts_mod.set_account_priority(2, None, backup_dir=bdir)
        assert ok is True and "unset" in msg, (ok, msg)
        raw_seq = json.loads(seq_path.read_text(encoding="utf-8"))
        assert "priority" not in raw_seq["accounts"]["2"]
        assert accounts_mod.read_account_priorities(backup_dir=bdir) == {1: 1000, 2: 0}

        # Invalid priorities rejected BEFORE touching sequence.json
        before_text = seq_path.read_text(encoding="utf-8")
        for bad in (-1, 1001, True, False, 12.5, "high"):
            ok_bad, err_bad = accounts_mod.set_account_priority(1, bad, backup_dir=bdir)  # type: ignore[arg-type]
            assert ok_bad is False and err_bad, (bad, ok_bad, err_bad)
        ok_bad_slot, _ = accounts_mod.set_account_priority(0, 10, backup_dir=bdir)
        assert ok_bad_slot is False
        ok_missing, _ = accounts_mod.set_account_priority(99, 10, backup_dir=bdir)
        assert ok_missing is False
        assert seq_path.read_text(encoding="utf-8") == before_text

        # Monitor delegation to upstream switcher.set_account_priority (v0.29+/v1.2+)
        calls: list[tuple[str, Any]] = []

        class _V12Switcher:
            def set_account_priority(self, ident: str, prio: int) -> None:
                if prio is None:
                    raise TypeError("expects int")
                calls.append((ident, prio))

        src = accounts_mod.AccountMonitor(settings={})
        src._backend = SimpleNamespace(backup_dir=bdir, switcher=_V12Switcher())  # type: ignore[assignment]
        ok_m, _ = src.set_account_priority(1, 250)
        assert ok_m is True
        ok_unset, _ = src.set_account_priority(1, None)
        assert ok_unset is True
        assert calls == [("1", 250), ("1", 0)], calls


# ---------------------------------------------------------------------------
# 4. Ultra & live subscription_plan + lapsed-plan Fable Guard
# ---------------------------------------------------------------------------


def test_ultra_and_lapsed_subscription_plan_fable_guard() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        configs = root / "configs"
        configs.mkdir()
        # Legacy config backup for slot 1 says claude_max_20x; live subscription_plan
        # overrides it with Ultra!
        _write_json(
            configs / ".claude-config-1-ultra@example.invalid.json",
            {
                "oauthAccount": {
                    "emailAddress": "ultra@example.invalid",
                    "organizationType": "claude_max",
                    "organizationRateLimitTier": "default_claude_max_20x",
                }
            },
        )
        # Slot 3 has NO subscription_plan (v0.28.0) -> falls back to _stored_plan()!
        _write_json(
            configs / ".claude-config-3-legacy@example.invalid.json",
            {
                "oauthAccount": {
                    "emailAddress": "legacy@example.invalid",
                    "organizationType": "claude_team",
                }
            },
        )

        # A. Dict fallback (when claude_swap.subscription is absent, e.g. v0.28 / bare python)
        with _fake_modules({"claude_swap.subscription": None}):
            src = accounts_mod.SwapAccountSource(settings={"belkins_fable_guard": True})
            src._backend = SimpleNamespace(  # type: ignore[assignment]
                backup_dir=root,
                switcher=SimpleNamespace(configs_dir=configs),
                roll_weekly=lambda w, _n: w,
                fresh_reset_strings=lambda _w: None,
                sentinel_notes={},
            )
            acc_ultra = _snap_account(
                1,
                alias="ultra-seat",
                email="ultra@example.invalid",
                is_active=False,
                five_hour_pct=None,  # Ultra weekly-only contract!
                seven_day_pct=25.0,
                fable_pct=None,
                subscription_plan={"plan_display_name": "Ultra", "status": "active", "expired": False},
            )
            acc_lapsed = _snap_account(
                2,
                alias="lapsed-seat",
                email="lapsed@example.invalid",
                is_active=False,
                five_hour_pct=10.0,
                seven_day_pct=15.0,
                fable_pct=10.0,  # even with stale Fable bucket, lapsed MUST be excluded!
                subscription_plan={"plan_display_name": "Free", "status": "lapsed", "expired": True},
            )
            acc_team = _snap_account(
                3,
                alias="legacy-team",
                email="legacy@example.invalid",
                is_active=False,
                five_hour_pct=5.0,
                seven_day_pct=5.0,
                fable_pct=None,
                subscription_plan=None,  # v0.28 fallback
            )
            acc_active = _snap_account(
                4,
                alias="active-max",
                email="max@example.invalid",
                is_active=True,
                five_hour_pct=92.0,
                seven_day_pct=80.0,
                fable_pct=90.0,
                subscription_plan={"plan_display_name": "Max 20x", "status": "active"},
            )
            rows = src._build_rows(
                SimpleNamespace(active_number="4", accounts=(acc_ultra, acc_lapsed, acc_team, acc_active))
            )
            by_slot = {r.slot: r for r in rows}

            assert by_slot[1].plan_type == "Ultra"
            assert by_slot[1].plan_expired is False
            assert by_slot[1].five_hour_pct is None
            assert accounts_mod.row_has_fable_quota(by_slot[1]) is True
            assert accounts_mod.row_lacks_fable_quota(by_slot[1]) is False

            assert by_slot[2].plan_expired is True
            assert accounts_mod.row_has_fable_quota(by_slot[2]) is False
            assert accounts_mod.row_lacks_fable_quota(by_slot[2]) is True

            assert by_slot[3].plan_type == "claude_team"
            assert by_slot[3].plan_expired is False
            assert accounts_mod.row_lacks_fable_quota(by_slot[3]) is True

            # _FableGuardSwitcher allows Ultra #1 and active #4, excludes lapsed #2 & Team #3!
            inner = SimpleNamespace(switchable_account_numbers=lambda: ["4", "1", "2", "3"])
            guard = accounts_mod._FableGuardSwitcher(inner, src)
            kept = guard.switchable_account_numbers()
            assert "1" in kept, f"Ultra must be allowed by Fable Guard: {kept}"
            assert "2" not in kept, f"Lapsed plan must be excluded by Fable Guard: {kept}"
            assert "3" not in kept, f"Team plan must be excluded by Fable Guard: {kept}"

            # harvest_best_slot picks healthy Ultra #1 over lapsed #2 and Team #3!
            pick = accounts_mod.harvest_best_slot(
                (by_slot[1], by_slot[2], by_slot[3]),
                require_fable_if_fleet_has_it=True,
            )
            assert pick is not None and pick.slot == 1, pick

        # B. claude_swap.subscription module hook (plan_label / is_expired preferred)
        mod_sub = ModuleType("claude_swap.subscription")
        mod_sub.plan_label = lambda s: f"Custom-{s['tier']}"  # type: ignore[attr-defined]
        mod_sub.is_expired = lambda s: bool(s.get("lapsed_flag"))  # type: ignore[attr-defined]
        with _fake_modules({"claude_swap.subscription": mod_sub}):
            label, exp = accounts_mod._live_subscription_plan(
                SimpleNamespace(subscription_plan={"tier": "Ultra", "lapsed_flag": True})
            )
            assert label == "Custom-Ultra" and exp is True, (label, exp)


# ---------------------------------------------------------------------------
# 5. Cache key hardening: (st_ino, st_mtime_ns, st_size)
# ---------------------------------------------------------------------------


def _atomic_replace_same_ns(target: Path, content: str, *, mtime_ns: int) -> None:
    """Replace *target* via a new inode while pinning the exact same ``st_mtime_ns``."""
    tmp = target.with_name(f".{target.name}.swap")
    tmp.write_text(content, encoding="utf-8")
    os.utime(tmp, ns=(mtime_ns, mtime_ns))
    os.replace(tmp, target)
    os.utime(target, ns=(mtime_ns, mtime_ns))


def test_cache_invalidation_on_same_mtime_size_and_inode_changes() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        configs = root / "configs"
        configs.mkdir()
        fixed_ns = 1_760_000_000_123_456_000

        src = accounts_mod.SwapAccountSource(settings={"autoswitch_enabled": False})
        backend = SimpleNamespace(
            backup_dir=root,
            switcher=SimpleNamespace(configs_dir=configs),
            settings_path=lambda d: Path(d) / "settings.json",
            state_filename="autoswitch_state.json",
        )
        src._backend = backend  # type: ignore[assignment]

        # 1) _plan_cache: same mtime_ns, different size -> invalidated; same mtime_ns + same size,
        #    different inode (atomic replace) -> invalidated!
        plan_file = configs / ".claude-config-1-user@example.invalid.json"
        plan_file.write_text(
            json.dumps({"oauthAccount": {"organizationType": "claude_pro"}}),
            encoding="utf-8",
        )
        os.utime(plan_file, ns=(fixed_ns, fixed_ns))
        assert src._stored_plan(1, "user@example.invalid", backend) == "claude_pro"
        # Same mtime_ns, different size (in-place overwrite)
        plan_file.write_text(
            json.dumps(
                {
                    "oauthAccount": {
                        "organizationType": "claude_max",
                        "organizationRateLimitTier": "default_claude_max_20x",
                    }
                }
            ),
            encoding="utf-8",
        )
        os.utime(plan_file, ns=(fixed_ns, fixed_ns))
        assert src._stored_plan(1, "user@example.invalid", backend) == "claude_max_20x"
        # Same mtime_ns AND exact same byte length, different inode via atomic replace!
        p1 = json.dumps({"oauthAccount": {"organizationType": "claude_pro"}})
        p2 = json.dumps({"oauthAccount": {"organizationType": "claude_aaa"}})
        assert len(p1) == len(p2)
        plan_file.write_text(p1, encoding="utf-8")
        os.utime(plan_file, ns=(fixed_ns, fixed_ns))
        assert src._stored_plan(1, "user@example.invalid", backend) == "claude_pro"
        _atomic_replace_same_ns(plan_file, p2, mtime_ns=fixed_ns)
        assert src._stored_plan(1, "user@example.invalid", backend) == "claude_aaa"

        # 2) _state_cache: same mtime_ns, atomic replace with identical byte size
        state_file = root / "autoswitch_state.json"
        s1 = json.dumps({"leftTrigger": "at-AAA"})
        s2 = json.dumps({"leftTrigger": "at-BBB"})
        assert len(s1) == len(s2)
        state_file.write_text(s1, encoding="utf-8")
        os.utime(state_file, ns=(fixed_ns, fixed_ns))
        assert src._autoswitch_state()["leftTrigger"] == "at-AAA"  # type: ignore[index]
        _atomic_replace_same_ns(state_file, s2, mtime_ns=fixed_ns)
        assert src._autoswitch_state()["leftTrigger"] == "at-BBB"  # type: ignore[index]

        # 3) _identities_cache: same mtime_ns, atomic replace with identical byte size
        seq_file = root / "sequence.json"
        q1 = json.dumps({"accounts": {"1": {"email": "a@example.invalid", "organizationUuid": "org-111"}}})
        q2 = json.dumps({"accounts": {"1": {"email": "a@example.invalid", "organizationUuid": "org-222"}}})
        assert len(q1) == len(q2)
        seq_file.write_text(q1, encoding="utf-8")
        os.utime(seq_file, ns=(fixed_ns, fixed_ns))
        assert src._identities_for_guard(backend)[1][1] == "org-111"
        _atomic_replace_same_ns(seq_file, q2, mtime_ns=fixed_ns)
        assert src._identities_for_guard(backend)[1][1] == "org-222"

        # 4) _enabled_cache: same mtime_ns, size change (true vs false -> 4 vs 5 bytes!)
        settings_file = root / "settings.json"
        settings_file.write_text(json.dumps({"autoswitch": {"enabled": True}}), encoding="utf-8")
        os.utime(settings_file, ns=(fixed_ns, fixed_ns))
        assert src.autoswitch_enabled() is True
        settings_file.write_text(json.dumps({"autoswitch": {"enabled": False}}), encoding="utf-8")
        os.utime(settings_file, ns=(fixed_ns, fixed_ns))
        assert src.autoswitch_enabled() is False


# ---------------------------------------------------------------------------
# 6. AccountRow population of new v1.2 fields
# ---------------------------------------------------------------------------


def test_account_row_populates_v12_fields_safely() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        _write_json(
            root / "sequence.json",
            {
                "activeAccountNumber": "1",
                "accounts": {
                    "1": {"email": "one@example.invalid", "priority": 120, "threshold": 78.5},
                    "2": {"email": "two@example.invalid", "priority": 40, "threshold": 82.0},
                },
            },
        )
        src = accounts_mod.SwapAccountSource(settings={})
        src._backend = SimpleNamespace(  # type: ignore[assignment]
            backup_dir=root,
            roll_weekly=lambda w, _n: w,
            fresh_reset_strings=lambda _w: None,
            sentinel_notes={},
        )
        exp_ts = 1_765_000_000.0
        # Slot 1: v1.2 AccountSnapshot with explicit policy + login_expires_at + lapsed plan
        acc1 = _snap_account(
            1,
            alias="v12-seat",
            is_active=True,
            login_expires_at=exp_ts,
            subscription_plan={"plan_display_name": "Free", "status": "lapsed"},
            policy=SimpleNamespace(priority=300, threshold=72.0),
        )
        # Slot 2: v0.28 AccountSnapshot (AccountPolicy has threshold only, no priority attr)
        acc2 = _snap_account(
            2,
            alias="v028-seat",
            is_active=False,
            policy=SimpleNamespace(threshold=82.0),
        )
        # Slot 3: minimal stub with no policy / no sequence entry -> safe defaults
        acc3 = _snap_account(3, alias="minimal-seat")

        rows = {
            r.slot: r
            for r in src._build_rows(SimpleNamespace(active_number="1", accounts=(acc1, acc2, acc3)))
        }
        assert rows[1].login_expires_at == exp_ts
        assert rows[1].plan_expired is True
        assert rows[1].priority == 300
        assert rows[1].per_account_threshold == 72.0

        assert rows[2].login_expires_at is None
        assert rows[2].plan_expired is False
        assert rows[2].priority == 40  # fell back to sequence.json!
        assert rows[2].per_account_threshold == 82.0

        assert rows[3].login_expires_at is None
        assert rows[3].plan_expired is False
        assert rows[3].priority == 0
        assert rows[3].per_account_threshold is None


# ---------------------------------------------------------------------------
# 7. Forward-compat (1.3.0b1): no-verified-target, settings.local.json,
#    settings_write_path, dynamic threshold floor
# ---------------------------------------------------------------------------


def test_forward_compat_no_verified_target_local_settings_and_threshold_floor() -> None:
    assert "no-verified-target" in accounts_mod._NO_TARGET_REASONS

    # 1) Engine emitting no-switch with reason="no-verified-target" raises ALERT_NO_TARGET
    src = accounts_mod.SwapAccountSource(settings={"autoswitch_enabled": True})
    ev = SimpleNamespace(
        kind="no-switch",
        reason="no-verified-target",
        human=lambda: "No switch: no-verified-target (all targets stale)",
    )
    src._on_engine_event(ev)
    src._drain_events()
    with src._lock:
        alert = src._alert
    assert alert is not None and alert[0] == ALERT_NO_TARGET, alert
    assert "no-verified-target" in alert[1], alert

    with tempfile.TemporaryDirectory() as tmp:
        bdir = Path(tmp)
        base_settings = bdir / "settings.json"
        local_settings = bdir / "settings.local.json"
        _write_json(base_settings, {"autoswitch": {"enabled": True, "threshold": 85.0}})

        # 2) settings.local.json stat invalidation for BOTH autoswitch_enabled() AND _ensure_engine()
        builds: list[int] = []

        @dataclasses.dataclass
        class _Policy:
            threshold: float = 85.0
            weekly_threshold: float | None = 88.0
            model: str | None = "all"
            interval_seconds: float = 30.0

        class _FakeEngine:
            def __init__(self, _sw: Any, policy: Any, _cb: Any, dry_run: bool = False) -> None:
                self.settings = policy
                builds.append(1)

            def stop(self) -> None:
                pass

        src2 = accounts_mod.SwapAccountSource(settings={"autoswitch_enabled": False})
        src2._backend = SimpleNamespace(  # type: ignore[assignment]
            backup_dir=bdir,
            switcher=SimpleNamespace(clear_poll_policy_inputs=lambda: None),
            settings_path=lambda d: Path(d) / "settings.json",
            settings_write_path=lambda d: Path(d) / "settings.local.json",
            write_json=_write_json,
            load_policy=lambda _d: _Policy(),
            engine_cls=_FakeEngine,
            schema_version=1,
        )

        assert src2.autoswitch_enabled() is True
        assert src2._ensure_engine() is not None
        assert len(builds) == 1
        # Second call with unchanged settings.json & absent settings.local.json reuses engine
        assert src2._ensure_engine() is not None
        assert len(builds) == 1

        # Creating settings.local.json invalidates BOTH _enabled_cache and _engine_policy_mtime!
        _write_json(local_settings, {"autoswitch": {"enabled": False}})
        assert src2.autoswitch_enabled() is False
        assert src2._ensure_engine() is not None
        assert len(builds) == 2

        # Removing settings.local.json flips back to base settings.json and rebuilds engine
        local_settings.unlink()
        assert src2.autoswitch_enabled() is True
        assert src2._ensure_engine() is not None
        assert len(builds) == 3

        # 3) settings_write_path directs writes to settings.local.json without touching base!
        mod_v13 = ModuleType("claude_swap.settings")
        mod_v13.SETTING_SPECS = {  # type: ignore[attr-defined]
            "autoswitch.threshold": SimpleNamespace(lo=40.0, hi=99.9),
            "autoswitch.weeklyThreshold": SimpleNamespace(lo=50.0, hi=99.9),
        }
        mod_v13.AUTOSWITCH_STRATEGIES = ("best", "weekly-first", "consume-first", "priority-consume-first")  # type: ignore[attr-defined]
        mod_v13.settings_path = lambda d: Path(d) / "settings.json"  # type: ignore[attr-defined]
        mod_v13.settings_write_path = lambda d: Path(d) / "settings.local.json"  # type: ignore[attr-defined]
        mod_v13.atomic_write_json = _write_json  # type: ignore[attr-defined]

        base_before = base_settings.read_text(encoding="utf-8")
        with _fake_modules({"claude_swap.settings": mod_v13}):
            # Dynamic threshold floor = 40.0 (not hardcoded 50.0!); weeklyThreshold stays 50.0 (#616)
            assert src2.set_autoswitch_threshold(42.0) is True
            assert src2.set_autoswitch_weekly_threshold(35.0) is True  # clamps to 50.0
            assert base_settings.read_text(encoding="utf-8") == base_before
            written = json.loads(local_settings.read_text(encoding="utf-8"))
            assert written["autoswitch"]["threshold"] == 42.0, written
            assert written["autoswitch"]["weeklyThreshold"] == 50.0, written

        # Without SETTING_SPECS (or missing claude_swap), threshold floor falls back to 50.0
        with _fake_modules({"claude_swap.settings": None}):
            assert src2.set_autoswitch_threshold(42.0) is True
            written2 = json.loads(local_settings.read_text(encoding="utf-8"))
            assert written2["autoswitch"]["threshold"] == 50.0, written2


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
