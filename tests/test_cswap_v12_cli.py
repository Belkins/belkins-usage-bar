"""Standalone test suite for `claude-swap v1.2.0` CLI upgrades in `bswap_cli.py`.

Covers:
  - `bswap priority` (list, single-slot inspect, set `0..1000` via `sequence.json` &
    via `accounts.set_account_priority` delegation, `--unset`, invalid range/type rejection,
    email privacy sanitization)
  - `bswap strategy` (dynamic support for `best`, `weekly-first`, `consume-first`,
    `priority-consume-first` reading `claude_swap.settings.AUTOSWITCH_STRATEGIES` /
    `accounts.supported_autoswitch_strategies()`, clean `uv tool upgrade claude-swap`
    message on older `v0.28`, invalid strategy exit 2, priority tip)
  - `bswap claude --no-share-history` passthrough (and default `--share-history` preserved)
  - All 5 new `bswap doctor` v1.2 diagnostics:
    1. `<backup_dir>/history-conflicts/` quarantined transcripts count + path
    2. Standing `tls-cert` and `oauth_not_allowed_for_organization` account errors + remedies
    3. `setup-token` accounts lacking usage data -> `usage.headerProbe` / `usage.fableProbe`
    4. Installed `claude-swap` version `< 1.2.0` -> `uv tool upgrade claude-swap` hint
    5. `autoswitch.strategy == "priority-consume-first"` with all priorities 0 -> `bswap priority` warning
  - Bare `python3` subprocess compatibility with `claude_swap` and `rumps` masked

Run directly::

    CC_USAGE_WIDGET_NO_REVEAL=1 python3 tests/test_cswap_v12_cli.py
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import traceback
import types
from pathlib import Path
from types import SimpleNamespace
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")

from cc_usage_widget import accounts as accounts_mod  # noqa: E402
from cc_usage_widget import bswap_cli  # noqa: E402
from cc_usage_widget import fleet as fleet_mod  # noqa: E402
from cc_usage_widget.contracts import VENDOR_CLAUDE, AccountRow  # noqa: E402

ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
EMAIL_CANARY = "secret.founder@belkins-private.example"


def _plain(text: str) -> str:
    return ANSI_RE.sub("", text)


def _row(
    slot: int,
    alias: str,
    *,
    email: str = EMAIL_CANARY,
    is_active: bool = False,
    plan_type: str | None = "claude_max_20x",
    five_hour_pct: float | None = 15.0,
    seven_day_pct: float | None = 25.0,
    scoped_windows: tuple[tuple[str, float], ...] = (("Fable", 20.0),),
    disabled: bool = False,
    switchable: bool = True,
    attention_note: str = "",
    priority: int = 0,
) -> AccountRow:
    return AccountRow(
        slot=slot,
        alias=alias,
        email=email,
        is_active=is_active,
        five_hour_pct=five_hour_pct,
        seven_day_pct=seven_day_pct,
        scoped_windows=scoped_windows,
        disabled=disabled,
        switchable=switchable,
        plan_type=plan_type,
        attention_note=attention_note,
        priority=priority,
        vendor=VENDOR_CLAUDE,
    )


class _FakeSource:
    def __init__(
        self,
        rows: list[AccountRow],
        *,
        sentinels: dict[int, str] | None = None,
        strategy: str = "best",
        accept_strategies: tuple[str, ...] = ("best", "consume-first"),
        priority_setter: Any = None,
    ) -> None:
        self._rows = list(rows)
        self._sentinels = dict(sentinels or {})
        self._strategy = strategy
        self._accept_strategies = accept_strategies
        self.strategy_writes: list[str] = []
        self.last_error: str | None = None
        if priority_setter is not None:
            self.set_account_priority = priority_setter

    def refresh(self, *, force: bool = False) -> None:
        _ = force

    def rows(self) -> tuple[AccountRow, ...]:
        return tuple(self._rows)

    def active(self) -> AccountRow | None:
        return next((r for r in self._rows if r.is_active), None)

    def sentinels(self) -> dict[int, str]:
        return dict(self._sentinels)

    def recent_events(self) -> tuple[str, ...]:
        return ()

    def autoswitch_threshold(self) -> float | None:
        return 88.0

    def autoswitch_enabled(self) -> bool:
        return True

    def autoswitch_strategy(self) -> str:
        return self._strategy

    def set_autoswitch_strategy(self, strategy: str) -> bool:
        if strategy not in self._accept_strategies:
            self.last_error = f"unsupported: {strategy}"
            return False
        self._strategy = strategy
        self.strategy_writes.append(strategy)
        return True


@contextlib.contextmanager
def _isolated_v12_cli(
    root: Path,
    *,
    fake_source: Any | None = None,
    fake_snap: Any | None = None,
    cswap_version: str | None = "1.2.0",
):
    backup_dir = root / "backup"
    backup_dir.mkdir(parents=True, exist_ok=True)
    widget_dir = root / "widget"
    widget_dir.mkdir(parents=True, exist_ok=True)
    shims_dir = widget_dir / "shims"
    sessions_dir = root / "sessions"
    sessions_dir.mkdir(parents=True, exist_ok=True)
    claude_cfg = root / ".claude.json"

    orig_widget_dir = bswap_cli.WIDGET_DIR
    orig_shims_dir = bswap_cli.SHIMS_DIR
    orig_backup_dir = bswap_cli._backup_dir
    orig_claude_cfg = bswap_cli._claude_config_path
    orig_cswap_ver = bswap_cli._installed_claude_swap_version
    orig_create_src = accounts_mod.create_account_source
    orig_collect = fleet_mod.collect
    orig_load_mappings = fleet_mod.load_mappings
    orig_detect_owner = fleet_mod.detect_workspace_owner_slot
    orig_sessions_env = os.environ.get("CC_USAGE_WIDGET_SESSIONS_DIR")

    try:
        bswap_cli.WIDGET_DIR = widget_dir
        bswap_cli.SHIMS_DIR = shims_dir
        bswap_cli._backup_dir = lambda: backup_dir  # type: ignore[assignment]
        bswap_cli._claude_config_path = lambda _s=None: claude_cfg  # type: ignore[assignment]
        bswap_cli._installed_claude_swap_version = lambda: cswap_version  # type: ignore[assignment]
        os.environ["CC_USAGE_WIDGET_SESSIONS_DIR"] = str(sessions_dir)
        if fake_source is not None:
            accounts_mod.create_account_source = lambda *_a, **_kw: fake_source  # type: ignore[assignment]
        if fake_snap is not None:
            fleet_mod.collect = lambda **_kw: fake_snap  # type: ignore[assignment]
        fleet_mod.load_mappings = lambda _b, _id=None: ()  # type: ignore[assignment]
        fleet_mod.detect_workspace_owner_slot = lambda *_a, **_kw: (None, False)  # type: ignore[assignment]
        yield SimpleNamespace(
            root=root,
            backup_dir=backup_dir,
            widget_dir=widget_dir,
            claude_cfg=claude_cfg,
        )
    finally:
        bswap_cli.WIDGET_DIR = orig_widget_dir
        bswap_cli.SHIMS_DIR = orig_shims_dir
        bswap_cli._backup_dir = orig_backup_dir
        bswap_cli._claude_config_path = orig_claude_cfg
        bswap_cli._installed_claude_swap_version = orig_cswap_ver
        accounts_mod.create_account_source = orig_create_src
        fleet_mod.collect = orig_collect
        fleet_mod.load_mappings = orig_load_mappings
        fleet_mod.detect_workspace_owner_slot = orig_detect_owner
        if orig_sessions_env is None:
            os.environ.pop("CC_USAGE_WIDGET_SESSIONS_DIR", None)
        else:
            os.environ["CC_USAGE_WIDGET_SESSIONS_DIR"] = orig_sessions_env


def test_bswap_priority_list_set_unset_and_validation() -> None:
    """`bswap priority` lists tiers, sets/unsets safely in sequence.json (0o600), validates 0..1000, hides emails."""
    rows = [
        _row(1, "vlad", is_active=True, priority=200),
        _row(2, EMAIL_CANARY, priority=0),  # unaliased email -> must sanitize!
    ]
    fake_src = _FakeSource(rows)

    with tempfile.TemporaryDirectory() as tmp:
        with _isolated_v12_cli(Path(tmp), fake_source=fake_src) as env:
            seq_path = env.backup_dir / "sequence.json"
            seq_path.write_text(
                json.dumps(
                    {
                        "activeAccountNumber": 1,
                        "accounts": {
                            "1": {"alias": "vlad", "email": EMAIL_CANARY, "priority": 200},
                            "2": {"alias": EMAIL_CANARY, "email": EMAIL_CANARY},
                        },
                    }
                ),
                encoding="utf-8",
            )
            os.chmod(seq_path, 0o600)

            # 1. List priorities (no args)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = bswap_cli.main(["priority"])
            out = _plain(buf.getvalue())
            assert rc == 0, out
            assert "CLAUDE ACCOUNT PRIORITY TIERS" in out, out
            assert "vlad" in out and "P200" in out, out
            assert "slot-2" in out and "0 (default)" in out, out
            assert EMAIL_CANARY not in out, "Email canary leaked in `bswap priority`!"

            # 2. Set slot 2 to tier 500 -> persists cleanly to sequence.json with 0o600
            buf_set = io.StringIO()
            with contextlib.redirect_stdout(buf_set):
                rc_set = bswap_cli.main(["priority", "2", "500"])
            out_set = _plain(buf_set.getvalue())
            assert rc_set == 0, out_set
            assert "P500" in out_set and EMAIL_CANARY not in out_set, out_set
            saved = json.loads(seq_path.read_text(encoding="utf-8"))
            assert saved["accounts"]["2"]["priority"] == 500
            assert stat.S_IMODE(seq_path.stat().st_mode) == 0o600

            # 3. Set by alias (`vlad` -> 1000 boundary allowed)
            buf_al = io.StringIO()
            with contextlib.redirect_stdout(buf_al):
                rc_al = bswap_cli.main(["prio", "vlad", "1000"])
            assert rc_al == 0
            assert json.loads(seq_path.read_text(encoding="utf-8"))["accounts"]["1"]["priority"] == 1000

            # 4. Unset slot 2 -> pops "priority" key
            buf_un = io.StringIO()
            with contextlib.redirect_stdout(buf_un):
                rc_un = bswap_cli.main(["priority", "2", "--unset"])
            assert rc_un == 0
            assert "priority" not in json.loads(seq_path.read_text(encoding="utf-8"))["accounts"]["2"]

            # 5. Invalid ranges / types rejected with exit code 2
            for bad_args in (
                ["priority", "1", "-1"],
                ["priority", "1", "1001"],
                ["priority", "1", "12.5"],
                ["priority", "1", "notanumber"],
                ["priority", "0", "10"],
                ["priority", "unknown-alias", "10"],
            ):
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    rc_bad = bswap_cli.main(bad_args)
                assert rc_bad == 2, (bad_args, rc_bad, err.getvalue())
                assert err.getvalue().strip(), bad_args


def test_bswap_priority_delegates_to_accounts_helper_when_present() -> None:
    """When `accounts.set_account_priority` is present (Wave-2 merge), `bswap priority` delegates to it."""
    rows = [_row(1, "vlad", is_active=True)]
    fake_src = _FakeSource(rows)
    recorded: list[tuple[int, int | None]] = []

    had_attr = hasattr(accounts_mod, "set_account_priority")
    orig_attr = getattr(accounts_mod, "set_account_priority", None)

    def _fake_mod_setter(slot: int, priority: int | None) -> tuple[bool, str]:
        recorded.append((slot, priority))
        return True, "ok"

    try:
        setattr(accounts_mod, "set_account_priority", _fake_mod_setter)
        with tempfile.TemporaryDirectory() as tmp:
            with _isolated_v12_cli(Path(tmp), fake_source=fake_src):
                buf1 = io.StringIO()
                with contextlib.redirect_stdout(buf1):
                    assert bswap_cli.main(["priority", "1", "250"]) == 0
                buf2 = io.StringIO()
                with contextlib.redirect_stdout(buf2):
                    assert bswap_cli.main(["priority", "1", "--unset"]) == 0
                assert recorded == [(1, 250), (1, None)], recorded
    finally:
        if had_attr:
            setattr(accounts_mod, "set_account_priority", orig_attr)
        elif hasattr(accounts_mod, "set_account_priority"):
            delattr(accounts_mod, "set_account_priority")


def test_bswap_strategy_dynamic_v12_and_v028_upgrade_message() -> None:
    """`bswap strategy` supports all 4 v1.2 strategies dynamically and emits upgrade hint on v0.28."""
    rows = [_row(1, "vlad", is_active=True)]

    had_sup = hasattr(accounts_mod, "supported_autoswitch_strategies")
    orig_sup = getattr(accounts_mod, "supported_autoswitch_strategies", None)

    try:
        # Case A: v1.2 backend exposing all 4 strategies
        all_four = ("best", "weekly-first", "consume-first", "priority-consume-first")
        setattr(accounts_mod, "supported_autoswitch_strategies", lambda: all_four)
        fake_src_v12 = _FakeSource(rows, accept_strategies=all_four)
        with tempfile.TemporaryDirectory() as tmp:
            with _isolated_v12_cli(Path(tmp), fake_source=fake_src_v12, cswap_version="1.2.0") as env:
                # Set `weekly-first`
                buf_w = io.StringIO()
                with contextlib.redirect_stdout(buf_w):
                    rc_w = bswap_cli.main(["strategy", "weekly-first"])
                assert rc_w == 0, buf_w.getvalue()
                assert "weekly-first" in _plain(buf_w.getvalue())
                assert fake_src_v12.strategy_writes == ["weekly-first"]

                # Set `priority-consume-first` -> succeeds and warns about all-0 priorities!
                buf_p = io.StringIO()
                with contextlib.redirect_stdout(buf_p):
                    rc_p = bswap_cli.main(["strategy", "priority-consume-first"])
                out_p = _plain(buf_p.getvalue())
                assert rc_p == 0, out_p
                assert "priority-consume-first" in out_p
                assert "bswap priority <slot> <tier>" in out_p, out_p

                # Even when src.set_autoswitch_strategy fails (pre-merge accounts.py), settings.json fallback writes it!
                fake_src_old_adapter = _FakeSource(rows, accept_strategies=("best", "consume-first"))
                accounts_mod.create_account_source = lambda *_a, **_kw: fake_src_old_adapter  # type: ignore[assignment]
                buf_fb = io.StringIO()
                with contextlib.redirect_stdout(buf_fb):
                    rc_fb = bswap_cli.main(["strategy", "weekly-first"])
                assert rc_fb == 0, buf_fb.getvalue()
                saved_pol = json.loads((env.backup_dir / "settings.json").read_text(encoding="utf-8"))
                assert saved_pol["autoswitch"]["strategy"] == "weekly-first"

                # Viewing `bswap strategy` reads `weekly-first` without coercing to `best`
                buf_show = io.StringIO()
                with contextlib.redirect_stdout(buf_show):
                    assert bswap_cli.main(["strategy"]) == 0
                assert "weekly-first" in _plain(buf_show.getvalue())

        # Case B: older v0.28 backend only supporting ("best", "consume-first")
        setattr(accounts_mod, "supported_autoswitch_strategies", lambda: ("best", "consume-first"))
        fake_src_v28 = _FakeSource(rows, accept_strategies=("best", "consume-first"))
        with tempfile.TemporaryDirectory() as tmp:
            with _isolated_v12_cli(Path(tmp), fake_source=fake_src_v28, cswap_version="0.28.0"):
                err_u = io.StringIO()
                with contextlib.redirect_stderr(err_u):
                    rc_u = bswap_cli.main(["strategy", "weekly-first"])
                err_txt = _plain(err_u.getvalue())
                assert rc_u == 1, err_txt
                assert "uv tool upgrade claude-swap" in err_txt, err_txt

                # Unknown strategy returns exit 2
                err_bad = io.StringIO()
                with contextlib.redirect_stderr(err_bad):
                    rc_bad = bswap_cli.main(["strategy", "bogus-strat"])
                assert rc_bad == 2
                assert "weekly-first" in _plain(err_bad.getvalue())

        # Case C: Reading directly from `claude_swap.settings.AUTOSWITCH_STRATEGIES` when accounts helper absent
        delattr(accounts_mod, "supported_autoswitch_strategies")
        orig_cswap_settings = sys.modules.get("claude_swap.settings")
        cswap_pkg = sys.modules.get("claude_swap")
        had_pkg_settings = cswap_pkg is not None and hasattr(cswap_pkg, "settings")
        orig_pkg_settings = getattr(cswap_pkg, "settings", None) if cswap_pkg is not None else None
        fake_cs_mod = types.ModuleType("claude_swap.settings")
        fake_cs_mod.AUTOSWITCH_STRATEGIES = ("best", "weekly-first", "consume-first", "priority-consume-first")  # type: ignore[attr-defined]
        sys.modules["claude_swap.settings"] = fake_cs_mod
        if cswap_pkg is not None:
            setattr(cswap_pkg, "settings", fake_cs_mod)
        try:
            assert bswap_cli._supported_autoswitch_strategies() == all_four
        finally:
            if orig_cswap_settings is None:
                sys.modules.pop("claude_swap.settings", None)
            else:
                sys.modules["claude_swap.settings"] = orig_cswap_settings
            if cswap_pkg is not None:
                if had_pkg_settings:
                    setattr(cswap_pkg, "settings", orig_pkg_settings)
                elif hasattr(cswap_pkg, "settings"):
                    delattr(cswap_pkg, "settings")
    finally:
        if had_sup:
            setattr(accounts_mod, "supported_autoswitch_strategies", orig_sup)
        elif hasattr(accounts_mod, "supported_autoswitch_strategies"):
            delattr(accounts_mod, "supported_autoswitch_strategies")


def test_bswap_claude_no_share_history_passthrough() -> None:
    """`bswap claude --no-share-history` passes `--no-share-history`; default keeps `--share-history`."""
    rows = [
        _row(7, "ana", is_active=False),
        _row(9, "dmax", is_active=True),
    ]
    fake_src = _FakeSource(rows)
    launched: list[list[str]] = []

    with tempfile.TemporaryDirectory() as tmp:
        with _isolated_v12_cli(Path(tmp), fake_source=fake_src):
            orig_find = bswap_cli._find_cswap
            orig_run = subprocess.run
            try:
                bswap_cli._find_cswap = lambda: Path("/fake/cswap")  # type: ignore[assignment]
                subprocess.run = lambda cmd, **_kw: (launched.append(list(cmd)), SimpleNamespace(returncode=0))[1]  # type: ignore[assignment]

                # 1. Default includes `--share-history`
                buf1 = io.StringIO()
                with contextlib.redirect_stdout(buf1):
                    assert bswap_cli.main(["claude", "7", "--", "-p", "hello"]) == 0
                assert launched[-1] == ["/fake/cswap", "run", "7", "--share-history", "--", "-p", "hello"], launched[-1]

                # 2. `bswap claude --no-share-history` does NOT force `--share-history`
                buf2 = io.StringIO()
                with contextlib.redirect_stdout(buf2):
                    assert bswap_cli.main(["claude", "--no-share-history"]) == 0
                assert "--no-share-history" in launched[-1] and "--share-history" not in launched[-1], launched[-1]

                # 3. `bswap claude 7 --no-share-history -- -p hi` keeps slot, flag & claude args intact
                buf3 = io.StringIO()
                with contextlib.redirect_stdout(buf3):
                    assert bswap_cli.main(["claude", "7", "--no-share-history", "--", "-p", "hi"]) == 0
                assert launched[-1] == ["/fake/cswap", "run", "7", "--no-share-history", "--", "-p", "hi"], launched[-1]

                # 4. `bswap claude --no-share-history 7 -p hi` also works
                buf4 = io.StringIO()
                with contextlib.redirect_stdout(buf4):
                    assert bswap_cli.main(["claude", "--no-share-history", "7", "-p", "hi"]) == 0
                assert launched[-1] == ["/fake/cswap", "run", "7", "--no-share-history", "--", "-p", "hi"], launched[-1]
            finally:
                bswap_cli._find_cswap = orig_find
                subprocess.run = orig_run


def test_bswap_doctor_all_five_v12_diagnostics() -> None:
    """`bswap doctor` surfaces all 5 new v1.2 checks cleanly with actionable guidance and zero email leaks."""
    rows = [
        _row(1, "vlad", is_active=True, priority=0),
        _row(2, "corp-tls", priority=0, attention_note="tls-cert handshake error"),
        _row(3, "org-blocked", priority=0),
        _row(4, "ci-token", email="setup-token-4@token.local", five_hour_pct=None, seven_day_pct=None, scoped_windows=(), priority=0),
    ]
    fake_src = _FakeSource(rows, sentinels={3: "oauth_not_allowed_for_organization"})
    fake_snap = fleet_mod.FleetSnapshot()

    with tempfile.TemporaryDirectory() as tmp:
        with _isolated_v12_cli(Path(tmp), fake_source=fake_src, fake_snap=fake_snap, cswap_version="0.28.0") as env:
            # Check 1: history-conflicts/ with 2 quarantined transcripts
            conflicts_dir = env.backup_dir / "history-conflicts"
            conflicts_dir.mkdir(parents=True, exist_ok=True)
            (conflicts_dir / "sess-a.jsonl").write_text("{}\n", encoding="utf-8")
            (conflicts_dir / "sess-b.jsonl").write_text("{}\n", encoding="utf-8")

            # Check 2 & 3: usage.json with tls-cert & oauth_not_allowed_for_organization + sequence.json setup-token
            cache_dir = env.backup_dir / "cache"
            cache_dir.mkdir(parents=True, exist_ok=True)
            (cache_dir / "usage.json").write_text(
                json.dumps(
                    {
                        "schemaVersion": 2,
                        "accounts": {
                            "2": {"email": EMAIL_CANARY, "lastError": "tls-cert"},
                            "3": {"email": EMAIL_CANARY, "lastError": "oauth_not_allowed_for_organization"},
                        },
                    }
                ),
                encoding="utf-8",
            )
            (env.backup_dir / "sequence.json").write_text(
                json.dumps(
                    {
                        "activeAccountNumber": 1,
                        "accounts": {
                            "1": {"alias": "vlad", "email": EMAIL_CANARY},
                            "2": {"alias": "corp-tls", "email": EMAIL_CANARY},
                            "3": {"alias": "org-blocked", "email": EMAIL_CANARY},
                            "4": {"alias": "ci-token", "email": "setup-token-4@token.local"},
                        },
                    }
                ),
                encoding="utf-8",
            )

            # Check 5: priority-consume-first with all accounts at priority 0
            (env.backup_dir / "settings.json").write_text(
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "autoswitch": {
                            "enabled": True,
                            "strategy": "priority-consume-first",
                            "threshold": 88.0,
                            "weeklyThreshold": 88.0,
                            "intervalSeconds": 30.0,
                            "cooldownSeconds": 120.0,
                            "hysteresisPct": 10.0,
                            "model": "all",
                        },
                    }
                ),
                encoding="utf-8",
            )

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = bswap_cli.main(["doctor"])
            out = _plain(buf.getvalue())
            assert rc == 0, out

            # 1. history-conflicts/ count + dir path
            assert "2 quarantined transcript(s)" in out and str(conflicts_dir) in out, out
            # 2. tls-cert + oauth_not_allowed_for_organization + actionable remedies
            assert "tls-cert" in out and "#2 (corp-tls)" in out and "SSL_CERT_FILE" in out, out
            assert "oauth_not_allowed_for_organization" in out and "#3 (org-blocked)" in out, out
            assert "bswap disable" in out, out
            # 3. setup-token lacking usage data -> headerProbe / fableProbe suggestion
            assert "setup-token" in out and "#4 (ci-token)" in out, out
            assert "bswap config set usage.headerProbe true" in out, out
            assert "bswap config set usage.fableProbe true" in out, out
            # 4. claude-swap < 1.2.0 warning
            assert "claude-swap v0.28.0" in out and "uv tool upgrade claude-swap" in out, out
            # 5. priority-consume-first with all-0 priorities warning
            assert "priority-consume-first" in out and "priority 0" in out, out
            assert "bswap priority <slot> <tier>" in out, out
            # Privacy check: zero raw email leaks
            assert EMAIL_CANARY not in out, "Email canary leaked in `bswap doctor`!"

            # Verify Check 4 & Check 5 clear once upgraded to v1.2.0 and slot #1 gets priority 100
            bswap_cli._installed_claude_swap_version = lambda: "1.2.0"  # type: ignore[assignment]
            seq_data = json.loads((env.backup_dir / "sequence.json").read_text(encoding="utf-8"))
            seq_data["accounts"]["1"]["priority"] = 100
            (env.backup_dir / "sequence.json").write_text(json.dumps(seq_data), encoding="utf-8")

            buf2 = io.StringIO()
            with contextlib.redirect_stdout(buf2):
                assert bswap_cli.main(["doctor"]) == 0
            out2 = _plain(buf2.getvalue())
            assert "uv tool upgrade claude-swap" not in out2, out2
            assert "claude-swap v1.2.0" in out2, out2
            assert "all accounts have priority 0" not in out2, out2
            assert "[P100]" in out2, out2


def test_bare_python3_cswap_v12_cli_without_claude_swap() -> None:
    """`bswap priority`, `bswap strategy`, and `bswap doctor` run cleanly in bare `python3`."""
    repo_root = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        backup_dir = root / "backup"
        backup_dir.mkdir(parents=True, exist_ok=True)
        widget_dir = root / "widget"
        widget_dir.mkdir(parents=True, exist_ok=True)
        (backup_dir / "sequence.json").write_text(
            json.dumps(
                {
                    "activeAccountNumber": 1,
                    "accounts": {
                        "1": {"alias": "bare-acct", "email": EMAIL_CANARY},
                    },
                }
            ),
            encoding="utf-8",
        )
        (backup_dir / "history-conflicts").mkdir(parents=True, exist_ok=True)
        (backup_dir / "history-conflicts" / "conflict1.jsonl").write_text("{}\n", encoding="utf-8")

        script = f"""
import contextlib, io, json, os, sys
from pathlib import Path
sys.path.insert(0, {str(repo_root)!r})
sys.modules["claude_swap"] = None
sys.modules["rumps"] = None
from cc_usage_widget import bswap_cli
bswap_cli.WIDGET_DIR = Path({str(widget_dir)!r})
bswap_cli._backup_dir = lambda: Path({str(backup_dir)!r})
bswap_cli._claude_config_path = lambda _s=None: Path({str(root / '.claude.json')!r})
os.environ["CC_USAGE_WIDGET_SESSIONS_DIR"] = {str(root / 'sessions')!r}

buf1 = io.StringIO()
with contextlib.redirect_stdout(buf1):
    assert bswap_cli.main(["priority", "1", "300"]) == 0
assert json.loads((Path({str(backup_dir)!r}) / "sequence.json").read_text())["accounts"]["1"]["priority"] == 300

buf2 = io.StringIO()
with contextlib.redirect_stdout(buf2):
    assert bswap_cli.main(["strategy", "weekly-first"]) == 0
assert json.loads((Path({str(backup_dir)!r}) / "settings.json").read_text())["autoswitch"]["strategy"] == "weekly-first"

buf3 = io.StringIO()
with contextlib.redirect_stdout(buf3):
    assert bswap_cli.main(["doctor"]) == 0
assert "1 quarantined transcript(s)" in buf3.getvalue()
assert {EMAIL_CANARY!r} not in buf3.getvalue()
print("BARE_PYTHON3_V12_OK")
"""
        env = dict(os.environ)
        env["CC_USAGE_WIDGET_NO_REVEAL"] = "1"
        env["HOME"] = str(root / "fake_home")
        (root / "fake_home").mkdir(parents=True, exist_ok=True)
        proc = subprocess.run(
            ["python3", "-c", script],
            capture_output=True,
            text=True,
            env=env,
            timeout=20,
        )
        assert proc.returncode == 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
        assert "BARE_PYTHON3_V12_OK" in proc.stdout, proc.stdout


def main() -> int:
    tests = [
        test_bswap_priority_list_set_unset_and_validation,
        test_bswap_priority_delegates_to_accounts_helper_when_present,
        test_bswap_strategy_dynamic_v12_and_v028_upgrade_message,
        test_bswap_claude_no_share_history_passthrough,
        test_bswap_doctor_all_five_v12_diagnostics,
        test_bare_python3_cswap_v12_cli_without_claude_swap,
    ]
    passed = 0
    failed = 0
    for fn in tests:
        try:
            fn()
            print(f"pass  {fn.__name__}")
            passed += 1
        except Exception:
            print(f"FAIL  {fn.__name__}")
            traceback.print_exc()
            failed += 1
    print(f"\n{passed} passed, {failed} failed, out of {len(tests)}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
