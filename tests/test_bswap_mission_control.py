"""Comprehensive Mission Control test suite for Belkins Usage Panel (`bswap` CLI + TUI + `codex_login`).

Covers:
  1. Native self-contained `bswap bar` (`status|status --json|on|off|restart|reload|refresh|logs|open|check-update`)
     with zero `~/.local/bin/usagebar` dependency
  2. On-the-fly `bswap dashboard` (`--no-open`, `--path`, 0600 atomic build from local stores, zero email leaks)
  3. Launchd-minimal-PATH `_cmd_update` (`uv` resolved outside minimal PATH, timeouts, `rumps`+`AppKit` check,
     fixed `88%`/`90s` policy print, full tarball file list, launcher & plist refresh + full reload on drift)
  4. Unified `bswap status` (Claude + Codex Fleet + Reset Radar + Antigravity + Panel & Policy footer)
     & enriched `bswap status --json` (preserves upstream keys + adds codex/antigravity/reset_radar/panel/policy)
  5. First-class `bswap codex` parity (`--help`, `login`/`add`, `enable`/`disable`, `alias`, `switch`, `adopt`)
  6. Expanded `bswap doctor [--fix] [--json] [--strict]` self-healing (plist `0o600`/drift, rival LaunchAgent,
     `0o644->0o600` & `0o755->0o700` state/credential perms skipping symlinks, stale tmp sweep, Codex 401/adopt,
     Antigravity key perms/malformed JSON, `claude-swap < 1.3.0`, `rumps`/`AppKit` venv repair, `settings.local.json`
     error naming, idempotency, zero secret leaks)
  7. Unified `bswap` TUI Mission Control (grouped Fleet / Panel & Policy / Companion, `c`/`a`/`d`/`p` modals,
     update-ready HUD badge, Watch Codex + AGY strip, live-wake on TUI mutations)
  8. P2 ergonomics (`bswap completions zsh|bash|fish`, grouped `bswap --help`, `bswap uninstall [--purge-data]`,
     `shlex.quote` + `uv tool dir` fallback in `_cmd_shim`)
  9. `codex_login.py` brand unification (`Belkins Usage Panel`) + wake hook (`notify_widget_wake(('codex',))`)
 10. Live-wake scope matrix across ALL mutating CLI commands + `CC_USAGE_WIDGET_NO_REVEAL=1` safety gate
 11. Bare `python3 -W error` subprocess verification with `claude_swap` & `rumps` masked

Run directly::

    CC_USAGE_WIDGET_NO_REVEAL=1 ~/.local/share/uv/tools/claude-swap/bin/python tests/test_bswap_mission_control.py
    CC_USAGE_WIDGET_NO_REVEAL=1 python3 -W error tests/test_bswap_mission_control.py
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import io
import json
import os
import plistlib
import re
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import traceback
from pathlib import Path
from types import SimpleNamespace
from typing import Any

os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cc_usage_widget import accounts as accounts_mod  # noqa: E402
from cc_usage_widget import antigravity as agy_mod  # noqa: E402
from cc_usage_widget import bswap_cli  # noqa: E402
from cc_usage_widget import codex_accounts as cx_mod  # noqa: E402
from cc_usage_widget import codex_login  # noqa: E402
from cc_usage_widget import contracts  # noqa: E402
from cc_usage_widget import fleet as fleet_mod  # noqa: E402
from cc_usage_widget import updater  # noqa: E402
from cc_usage_widget import wake  # noqa: E402
from cc_usage_widget.contracts import APP_BRAND, VENDOR_CLAUDE, AccountRow  # noqa: E402

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
EMAIL_CANARY = "mission.secret@belkins-private.example"
TOKEN_CANARY = "eyJhbGciOiJub25lIn0.SECRET_TOKEN_CANARY_9911"
API_KEY_CANARY = "AIzaSyMISSION_CONTROL_CANARY_77312"
FIXED_NOW = 1_790_000_000.0


def _plain(text: str) -> str:
    return ANSI_RE.sub("", text)


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.lstat().st_mode)


def _fake_jwt(account_id: str, email: str = EMAIL_CANARY, plan: str = "pro", exp: float = FIXED_NOW + 86_400) -> str:
    hdr = base64.urlsafe_b64encode(b'{"alg":"none"}').decode().rstrip("=")
    payload = json.dumps(
        {
            "exp": int(exp),
            "https://api.openai.com/auth": {
                "chatgpt_account_id": account_id,
                "chatgpt_plan_type": plan,
            },
            "https://api.openai.com/profile": {"email": email},
        }
    ).encode()
    body = base64.urlsafe_b64encode(payload).decode().rstrip("=")
    return f"{hdr}.{body}.sig"


def _write_codex_auth(path: Path, account_id: str, *, mode: int = 0o600, exp: float = FIXED_NOW + 86_400) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "tokens": {
                    "account_id": account_id,
                    "access_token": _fake_jwt(account_id, exp=exp),
                    "refresh_token": f"refresh-{account_id}-secret",
                    "id_token": _fake_jwt(account_id, exp=exp),
                }
            }
        ),
        encoding="utf-8",
    )
    os.chmod(path, mode)


def _write_codex_fixture(widget_dir: Path, auth_path: Path) -> None:
    reg_path = widget_dir / "codex_accounts.json"
    snap_path = widget_dir / "codex_quota_snapshots.json"
    accounts_dir = widget_dir / "codex-accounts"
    accounts_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(accounts_dir, 0o700)

    _write_codex_auth(accounts_dir / "acct-alpha-1111" / "auth.json", "acct-alpha-1111", mode=0o600)
    os.chmod(accounts_dir / "acct-alpha-1111", 0o700)
    _write_codex_auth(accounts_dir / "acct-dead-2222" / "auth.json", "acct-dead-2222", mode=0o600)
    os.chmod(accounts_dir / "acct-dead-2222", 0o700)
    _write_codex_auth(auth_path, "acct-alpha-1111", mode=0o600)

    reg_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "accounts": [
                    {"account_id": "acct-alpha-1111", "alias": "codex-main", "enabled": True, "order": 0},
                    {"account_id": "acct-dead-2222", "alias": "codex-dead", "enabled": True, "order": 1},
                ],
            }
        ),
        encoding="utf-8",
    )
    os.chmod(reg_path, 0o600)

    snap_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "desktop_account_id": "acct-alpha-1111",
                "accounts": {
                    "acct-alpha-1111": {
                        "note": "",
                        "note_kind": "",
                        "quota": {
                            "account_id": "acct-alpha-1111",
                            "fetched_at": FIXED_NOW - 30.0,
                            "plan_type": "pro",
                            "allowed": True,
                            "limit_reached": False,
                            "five_hour": {"used_percent": 15.0, "window_seconds": 18000, "reset_at": FIXED_NOW + 7200.0},
                            "seven_day": {"used_percent": 32.0, "window_seconds": 604800, "reset_at": FIXED_NOW + 86_400.0},
                            "reset_credits_available": 2,
                            "reset_credits_usable": 1,
                        },
                    },
                    "acct-dead-2222": {
                        "note": "relogin",
                        "note_kind": "warn",
                        "quota": {
                            "account_id": "acct-dead-2222",
                            "fetched_at": FIXED_NOW - 120.0,
                            "plan_type": "plus",
                            "allowed": False,
                            "limit_reached": False,
                            "seven_day": {"used_percent": 90.0, "window_seconds": 604800, "reset_at": FIXED_NOW + 172_800.0},
                            "reset_credits_available": 1,
                            "reset_credits_usable": 0,
                        },
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    os.chmod(snap_path, 0o600)


@contextlib.contextmanager
def _env_patch(overrides: dict[str, str | None]):
    saved = {k: os.environ.get(k) for k in overrides}
    try:
        for k, v in overrides.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        yield
    finally:
        for k, orig in saved.items():
            if orig is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = orig


@contextlib.contextmanager
def _isolated_mc(
    root: Path,
    *,
    cswap_version: str | None = "1.3.0",
    fake_source: Any | None = None,
    fake_snap: Any | None = None,
):
    widget_dir = root / "widget"
    widget_dir.mkdir(parents=True, exist_ok=True)
    backup_dir = root / "backup"
    backup_dir.mkdir(parents=True, exist_ok=True)
    agents_dir = root / "LaunchAgents"
    agents_dir.mkdir(parents=True, exist_ok=True)
    local_bin = root / "local_bin"
    local_bin.mkdir(parents=True, exist_ok=True)
    sessions_dir = root / "sessions"
    sessions_dir.mkdir(parents=True, exist_ok=True)
    claude_cfg = root / ".claude.json"
    codex_auth = root / ".codex" / "auth.json"

    saved = {
        "WIDGET_DIR": bswap_cli.WIDGET_DIR,
        "SHIMS_DIR": bswap_cli.SHIMS_DIR,
        "_backup_dir": bswap_cli._backup_dir,
        "_claude_config_path": bswap_cli._claude_config_path,
        "_codex_auth_path": bswap_cli._codex_auth_path,
        "_launch_agents_dir": bswap_cli._launch_agents_dir,
        "_local_bin_dir": bswap_cli._local_bin_dir,
        "_installed_claude_swap_version": bswap_cli._installed_claude_swap_version,
        "_now_ts": bswap_cli._now_ts,
        "_sleep": bswap_cli._sleep,
        "create_account_source": accounts_mod.create_account_source,
        "fleet_collect": fleet_mod.collect,
    }
    env_overrides = {
        "CC_USAGE_WIDGET_SESSIONS_DIR": str(sessions_dir),
        "CC_USAGE_WIDGET_UPDATE_CHECK": None,
        "BELKINS_MOCK_UPDATE_VERSION": None,
        "BELKINS_TEST_LAUNCHCTL": "1",
    }

    try:
        bswap_cli.WIDGET_DIR = widget_dir
        bswap_cli.SHIMS_DIR = widget_dir / "shims"
        bswap_cli._backup_dir = lambda: backup_dir  # type: ignore[assignment]
        bswap_cli._claude_config_path = lambda _s=None: claude_cfg  # type: ignore[assignment]
        bswap_cli._codex_auth_path = lambda: codex_auth  # type: ignore[assignment]
        bswap_cli._launch_agents_dir = lambda: agents_dir  # type: ignore[assignment]
        bswap_cli._local_bin_dir = lambda: local_bin  # type: ignore[assignment]
        bswap_cli._installed_claude_swap_version = lambda: cswap_version  # type: ignore[assignment]
        bswap_cli._now_ts = lambda: FIXED_NOW  # type: ignore[assignment]
        bswap_cli._sleep = lambda _s: None  # type: ignore[assignment]
        if fake_source is not None:
            accounts_mod.create_account_source = lambda *_a, **_kw: fake_source  # type: ignore[assignment]
        else:
            accounts_mod.create_account_source = lambda *_a, **_kw: SimpleNamespace(  # type: ignore[assignment]
                refresh=lambda **_k: None,
                rows=lambda: (),
                active=lambda: None,
                sentinels=lambda: {},
                recent_events=lambda: (),
                autoswitch_threshold=lambda: 88.0,
                autoswitch_weekly_threshold=lambda: 88.0,
                autoswitch_model=lambda: "all",
                autoswitch_strategy=lambda: "best",
                autoswitch_enabled=lambda: True,
                set_autoswitch_threshold=lambda _v: True,
                set_autoswitch_weekly_threshold=lambda _v: True,
                set_autoswitch_model=lambda _v: True,
                set_autoswitch_strategy=lambda _v: True,
                switch_to=lambda _t: True,
                last_error=None,
            )
        if fake_snap is not None:
            fleet_mod.collect = lambda **_kw: fake_snap  # type: ignore[assignment]
        else:
            fleet_mod.collect = lambda **_kw: fleet_mod.FleetSnapshot()  # type: ignore[assignment]

        with _env_patch(env_overrides):
            yield SimpleNamespace(
                root=root,
                widget_dir=widget_dir,
                backup_dir=backup_dir,
                agents_dir=agents_dir,
                local_bin=local_bin,
                claude_cfg=claude_cfg,
                codex_auth=codex_auth,
            )
    finally:
        bswap_cli.WIDGET_DIR = saved["WIDGET_DIR"]
        bswap_cli.SHIMS_DIR = saved["SHIMS_DIR"]
        bswap_cli._backup_dir = saved["_backup_dir"]
        bswap_cli._claude_config_path = saved["_claude_config_path"]
        bswap_cli._codex_auth_path = saved["_codex_auth_path"]
        bswap_cli._launch_agents_dir = saved["_launch_agents_dir"]
        bswap_cli._local_bin_dir = saved["_local_bin_dir"]
        bswap_cli._installed_claude_swap_version = saved["_installed_claude_swap_version"]
        bswap_cli._now_ts = saved["_now_ts"]
        bswap_cli._sleep = saved["_sleep"]
        accounts_mod.create_account_source = saved["create_account_source"]
        fleet_mod.collect = saved["fleet_collect"]


# ---------------------------------------------------------------------------
# 1. Self-Contained `bswap bar` (Zero `~/.local/bin/usagebar` Dependency!)
# ---------------------------------------------------------------------------


def test_native_bswap_bar_all_subcommands_without_usagebar() -> None:
    """`bswap bar` handles status/on/off/restart/reload/refresh/logs/open/check-update natively."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with _isolated_mc(root) as env:
            _write_codex_fixture(env.widget_dir, env.codex_auth)
            log_path = env.widget_dir / "logs" / "widget.log"
            log_path.parent.mkdir(parents=True, exist_ok=True)
            log_path.write_text("\n".join(f"log-line-{i}" for i in range(1, 61)) + "\n", encoding="utf-8")

            # Confirm NO usagebar script exists anywhere in our isolated env
            assert not (env.local_bin / "usagebar").exists()

            loaded = [False]
            launchctl_cmds: list[list[str]] = []

            def _fake_run(cmd, **_kw):
                cmd_list = [str(c) for c in cmd]
                if cmd_list[0] == "launchctl":
                    launchctl_cmds.append(cmd_list)
                    sub = cmd_list[1]
                    if sub == "print":
                        if loaded[0]:
                            return SimpleNamespace(returncode=0, stdout="state = running\npid = 4242\n", stderr="")
                        return SimpleNamespace(returncode=113, stdout="", stderr="Could not find service")
                    if sub == "bootstrap":
                        loaded[0] = True
                        return SimpleNamespace(returncode=0, stdout="", stderr="")
                    if sub == "bootout":
                        loaded[0] = False
                        return SimpleNamespace(returncode=0, stdout="", stderr="")
                    if sub == "kickstart":
                        if "-k" in cmd_list and not loaded[0]:
                            return SimpleNamespace(returncode=113, stdout="", stderr="not loaded")
                        loaded[0] = True
                        return SimpleNamespace(returncode=0, stdout="", stderr="")
                return SimpleNamespace(returncode=0, stdout="", stderr="")

            orig_run = subprocess.run
            try:
                subprocess.run = _fake_run  # type: ignore[assignment]

                # 1. `bswap bar on` creates plist (0600) + bootstraps + kickstarts
                buf_on = io.StringIO()
                with contextlib.redirect_stdout(buf_on):
                    assert bswap_cli.main(["bar", "on"]) == 0
                assert "started" in _plain(buf_on.getvalue()) and "4242" in _plain(buf_on.getvalue())
                plist = env.agents_dir / "com.cc-usage-widget.plist"
                assert plist.is_file() and _mode(plist) == 0o600
                assert (env.widget_dir / "run.sh").is_file()

                # 2. `bswap bar status` & `--json`
                buf_st = io.StringIO()
                with contextlib.redirect_stdout(buf_st):
                    assert bswap_cli.main(["bar", "status"]) == 0
                out_st = _plain(buf_st.getvalue())
                assert "RUNNING (PID 4242)" in out_st and "com.cc-usage-widget" in out_st, out_st
                assert "0o600" in out_st and str(log_path) in out_st, out_st

                buf_js = io.StringIO()
                with contextlib.redirect_stdout(buf_js):
                    assert bswap_cli.main(["bar", "status", "--json"]) == 0
                st_data = json.loads(buf_js.getvalue())
                assert st_data["running"] is True and st_data["pid"] == 4242
                assert st_data["plist_mode"] == "0o600" and st_data["plist_drifted"] is False
                assert st_data["fleet"]["codex_active"] == "codex-main"

                # 3. `bswap bar reload` performs bootout + bootstrap
                launchctl_cmds.clear()
                buf_rl = io.StringIO()
                with contextlib.redirect_stdout(buf_rl):
                    assert bswap_cli.main(["bar", "reload"]) == 0
                subs = [c[1] for c in launchctl_cmds]
                assert "bootout" in subs and "bootstrap" in subs, launchctl_cmds

                # 4. `bswap bar off` boots out cleanly
                buf_off = io.StringIO()
                with contextlib.redirect_stdout(buf_off):
                    assert bswap_cli.main(["bar", "off"]) == 0
                assert loaded[0] is False and "stopped" in _plain(buf_off.getvalue())

                # 5. `bswap bar restart` when unloaded falls back cleanly to bootstrap + kickstart!
                launchctl_cmds.clear()
                buf_rs = io.StringIO()
                with contextlib.redirect_stdout(buf_rs):
                    assert bswap_cli.main(["bar", "restart"]) == 0
                subs_rs = [c[1] for c in launchctl_cmds]
                assert subs_rs[0] == "kickstart" and "bootstrap" in subs_rs, launchctl_cmds
                assert loaded[0] is True

                # 6. `bswap bar refresh` writes `.widget_wake.json` with ["all"]
                buf_rf = io.StringIO()
                with contextlib.redirect_stdout(buf_rf):
                    assert bswap_cli.main(["bar", "refresh"]) == 0
                wake_p = wake.wake_file_path(env.widget_dir)
                assert wake_p.is_file() and _mode(wake_p) == 0o600
                assert json.loads(wake_p.read_text(encoding="utf-8"))["scopes"] == ["all"]

                # 7. `bswap bar logs -n 5` prints last 5 lines
                buf_lg = io.StringIO()
                with contextlib.redirect_stdout(buf_lg):
                    assert bswap_cli.main(["bar", "logs", "-n", "5"]) == 0
                log_lines = buf_lg.getvalue().strip().splitlines()
                assert log_lines == ["log-line-56", "log-line-57", "log-line-58", "log-line-59", "log-line-60"]

                # 8. `bswap bar open --no-open` generates fresh dashboard HTML
                buf_op = io.StringIO()
                with contextlib.redirect_stdout(buf_op):
                    assert bswap_cli.main(["bar", "open", "--no-open"]) == 0
                assert (env.widget_dir / "dashboard.html").is_file()

                # 9. `bswap bar check-update` forces update check + emits wake("update")
                with _env_patch({"BELKINS_MOCK_UPDATE_VERSION": "1.9.0"}):
                    buf_cu = io.StringIO()
                    with contextlib.redirect_stdout(buf_cu):
                        assert bswap_cli.main(["bar", "check-update"]) == 0
                    assert "v1.9.0" in _plain(buf_cu.getvalue())
                    assert json.loads(wake_p.read_text(encoding="utf-8"))["scopes"] == ["update"]

                # 10. Unknown subcommand exits 2 with clean usage (never mentions usagebar)
                err_bad = io.StringIO()
                with contextlib.redirect_stderr(err_bad):
                    assert bswap_cli.main(["bar", "nonexistent"]) == 2
                assert "usagebar" not in err_bad.getvalue().lower()
            finally:
                subprocess.run = orig_run


# ---------------------------------------------------------------------------
# 2. On-the-Fly `bswap dashboard`
# ---------------------------------------------------------------------------


def test_bswap_dashboard_builds_fresh_html_on_the_fly() -> None:
    """`bswap dashboard --no-open --path ...` builds fresh 0600 HTML even when absent."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        claude_rows = [
            AccountRow(
                slot=1,
                alias="vlad",
                email=EMAIL_CANARY,
                is_active=True,
                five_hour_pct=15.0,
                seven_day_pct=28.0,
                scoped_windows=(("Fable", 22.0),),
                vendor=VENDOR_CLAUDE,
            )
        ]
        fake_src = SimpleNamespace(
            refresh=lambda **_k: None,
            rows=lambda: tuple(claude_rows),
            active=lambda: claude_rows[0],
            sentinels=lambda: {},
            recent_events=lambda: (),
            autoswitch_threshold=lambda: 88.0,
        )
        with _isolated_mc(root, fake_source=fake_src) as env:
            _write_codex_fixture(env.widget_dir, env.codex_auth)
            custom_html = root / "exports" / "custom-command-center.html"
            assert not custom_html.exists()

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = bswap_cli.main(["dashboard", "--no-open", "--path", str(custom_html)])
            assert rc == 0, buf.getvalue()
            assert custom_html.is_file()
            assert _mode(custom_html) == 0o600
            html = custom_html.read_text(encoding="utf-8")
            assert f"{APP_BRAND} — Command Center" in html
            assert "Usage Bar dashboard" not in html
            assert EMAIL_CANARY not in html
            assert TOKEN_CANARY not in html


# ---------------------------------------------------------------------------
# 3. Launchd-Minimal-PATH `_cmd_update` + Plist Drift Reload + Tarball Sync
# ---------------------------------------------------------------------------


def test_cmd_update_launchd_minimal_path_plist_reload_and_tarball_fallback() -> None:
    """`_cmd_update` finds `uv` under minimal launchd PATH, verifies rumps+AppKit, reloads drifted plist."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with _isolated_mc(root, cswap_version="1.2.0") as env:
            # Put executable `uv` ONLY in a custom search dir (NOT on PATH!)
            brew_dir = root / "fake_homebrew_bin"
            brew_dir.mkdir(parents=True, exist_ok=True)
            fake_uv = brew_dir / "uv"
            fake_uv.write_text("#!/bin/sh\n", encoding="utf-8")
            os.chmod(fake_uv, 0o755)

            fake_uv_py = root / "uv_tools" / "claude-swap" / "bin" / "python"
            fake_uv_py.parent.mkdir(parents=True, exist_ok=True)
            fake_uv_py.write_text("#!/bin/sh\n", encoding="utf-8")
            os.chmod(fake_uv_py, 0o755)
            fake_cswap = fake_uv_py.parent / "cswap"
            fake_cswap.write_text("#!/bin/sh\n", encoding="utf-8")
            os.chmod(fake_cswap, 0o755)

            # Seed drifted plist (mode 0o644 + ExitTimeOut=5) so update must rewrite + reload!
            plist_path = env.agents_dir / "com.cc-usage-widget.plist"
            with open(plist_path, "wb") as fh:
                plistlib.dump(
                    {
                        "Label": "com.cc-usage-widget",
                        "ProgramArguments": ["/nonexistent/run.sh"],
                        "ExitTimeOut": 5,
                        "ThrottleInterval": 10,
                    },
                    fh,
                )
            os.chmod(plist_path, 0o644)

            # Build a real mini tarball containing full repo files (uninstall.sh, package.sh, docs/, etc.)
            archive_src = root / "archive_src" / "belkins-usage-bar-main"
            (archive_src / "cc_usage_widget").mkdir(parents=True, exist_ok=True)
            (archive_src / "cc_usage_widget" / "__init__.py").write_text("", encoding="utf-8")
            (archive_src / "docs").mkdir(parents=True, exist_ok=True)
            (archive_src / "docs" / "GUIDE.md").write_text("# Guide\n", encoding="utf-8")
            (archive_src / "tools").mkdir(parents=True, exist_ok=True)
            (archive_src / "tools" / "agent_memory_gate.py").write_text("# gate\n", encoding="utf-8")
            for fname in ("install.sh", "uninstall.sh", "package.sh", "README.md", "CHANGELOG.md", "CONTRIBUTING.md", "LICENSE"):
                (archive_src / fname).write_text(f"# {fname}\n", encoding="utf-8")
            mini_tar = root / "mini.tar.gz"
            with tarfile.open(mini_tar, "w:gz") as tf:
                tf.add(archive_src, arcname="belkins-usage-bar-main")

            sub_calls: list[tuple[list[str], dict[str, Any]]] = []
            spawn_calls: list[list[str]] = []
            loaded = [True]

            def _fake_sub_run(cmd, **kw):
                cmd_list = [str(c) for c in cmd]
                sub_calls.append((cmd_list, dict(kw)))
                if cmd_list[0] == "curl":
                    out_idx = cmd_list.index("-o") + 1
                    Path(cmd_list[out_idx]).write_bytes(mini_tar.read_bytes())
                    return SimpleNamespace(returncode=0, stdout="", stderr="")
                if cmd_list[0] == "tar":
                    return orig_sub_run(cmd, **kw)
                if cmd_list[0] == "launchctl":
                    sub = cmd_list[1]
                    if sub == "print":
                        return SimpleNamespace(
                            returncode=0 if loaded[0] else 113,
                            stdout="state = running\npid = 9191\n" if loaded[0] else "",
                            stderr="",
                        )
                    if sub == "bootout":
                        loaded[0] = False
                    elif sub in {"bootstrap", "kickstart"}:
                        loaded[0] = True
                    return SimpleNamespace(returncode=0, stdout="", stderr="")
                return SimpleNamespace(returncode=0, stdout="", stderr="")

            def _fake_spawn_run(cmd, **_kw):
                cmd_list = [str(c) for c in cmd]
                spawn_calls.append(cmd_list)
                if cmd_list[0] == str(fake_uv) and cmd_list[1:4] == ["tool", "upgrade", "claude-swap"]:
                    return SimpleNamespace(returncode=0, stdout="Updated claude-swap v1.2.0 -> v1.3.0\n", stderr="")
                if len(cmd_list) >= 3 and "importlib.metadata" in cmd_list[2]:
                    return SimpleNamespace(returncode=0, stdout="1.3.0\n", stderr="")
                if len(cmd_list) >= 3 and "import rumps, AppKit" in cmd_list[2]:
                    return SimpleNamespace(returncode=0, stdout="", stderr="")
                return SimpleNamespace(returncode=0, stdout="", stderr="")

            orig_sub_run = subprocess.run
            orig_spawn = bswap_cli.spawn_run
            orig_which = bswap_cli.shutil.which
            orig_dirs = bswap_cli._tool_search_dirs
            orig_find = bswap_cli._find_cswap
            orig_uv_py = bswap_cli._uv_tool_python

            try:
                subprocess.run = _fake_sub_run  # type: ignore[assignment]
                bswap_cli.spawn_run = _fake_spawn_run  # type: ignore[assignment]
                bswap_cli.shutil.which = lambda _name: None  # minimal launchd PATH! # type: ignore[assignment]
                bswap_cli._tool_search_dirs = lambda: (brew_dir,)  # type: ignore[assignment]
                bswap_cli._find_cswap = lambda: fake_cswap  # type: ignore[assignment]
                bswap_cli._uv_tool_python = lambda: fake_uv_py  # type: ignore[assignment]

                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = bswap_cli.main(["update"])
                out = _plain(buf.getvalue())
                assert rc == 0, out

                # 1. `uv` resolved from fallback dir despite minimal PATH
                assert any(c == [str(fake_uv), "tool", "upgrade", "claude-swap"] for c in spawn_calls), spawn_calls
                # 2. Checked BOTH rumps AND AppKit
                assert any("import rumps, AppKit" in " ".join(c) for c in spawn_calls), spawn_calls
                # 3. Fixed policy print (no stale 96% / 98%)
                assert "96%" not in out and "98%" not in out, out
                assert "88%" in out and "90s" in out, out
                # 4. Explicit timeout passed to curl & tar
                curl_calls = [kw for c, kw in sub_calls if c and c[0] == "curl"]
                tar_calls = [kw for c, kw in sub_calls if c and c[0] == "tar"]
                assert curl_calls and curl_calls[0].get("timeout", 0) >= 30
                assert tar_calls and tar_calls[0].get("timeout", 0) >= 30
                # 5. Full tarball file list synced
                for fname in ("uninstall.sh", "package.sh", "CHANGELOG.md", "CONTRIBUTING.md", "LICENSE"):
                    assert (env.widget_dir / fname).is_file(), fname
                assert (env.widget_dir / "docs" / "GUIDE.md").is_file()
                # The agent gate runs from the install's tools/ (SPEC-CAPACITY 16.2): an archive
                # upgrade that skipped it would leave the hook missing or stale forever.
                assert (env.widget_dir / "tools" / "agent_memory_gate.py").is_file()
                # 6. Launchers & drifted plist refreshed + full bootout/bootstrap reload executed
                assert (env.local_bin / "bswap").is_file() and (env.local_bin / "belkins").is_file()
                assert (env.widget_dir / "run.sh").is_file()
                assert _mode(plist_path) == 0o600
                with open(plist_path, "rb") as fh:
                    repaired_pl = plistlib.load(fh)
                assert repaired_pl["ExitTimeOut"] == 20 and repaired_pl["ThrottleInterval"] == 60
                lctl_subs = [c[1] for c, _kw in sub_calls if c and c[0] == "launchctl"]
                assert "bootout" in lctl_subs and "bootstrap" in lctl_subs, lctl_subs
            finally:
                subprocess.run = orig_sub_run
                bswap_cli.spawn_run = orig_spawn
                bswap_cli.shutil.which = orig_which
                bswap_cli._tool_search_dirs = orig_dirs
                bswap_cli._find_cswap = orig_find
                bswap_cli._uv_tool_python = orig_uv_py


def test_the_archive_upgrade_copies_every_folder_the_release_ships() -> None:
    """The non-git `bswap upgrade` copies only `_TARBALL_SYNC_ITEMS` from the archive. Wave 4
    taught package.sh to ship `tools/` (the agent gate, SPEC-CAPACITY 16.2) and the list was
    not told: an install upgraded from the archive never got the gate nor any fix to it. The
    folders are read from package.sh's own file list (`--dry-run`), so a folder the release
    ships later fails here until the upgrade copies it too."""
    repo = Path(__file__).resolve().parents[1]
    proc = subprocess.run(
        ["/bin/bash", str(repo / "package.sh"), "--dry-run"],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=str(repo),
    )
    assert proc.returncode == 0, proc.stderr
    shipped = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    folders = {line.split("/", 1)[0] for line in shipped if "/" in line}
    # The release's folders on this tree (docs/ only where the SPECs live under it).
    assert {"cc_usage_widget", "tests", "tools"} <= folders, sorted(folders)
    missing = sorted(folders - set(bswap_cli._TARBALL_SYNC_ITEMS))
    assert not missing, f"package.sh ships folders the archive upgrade never copies: {missing}"


# ---------------------------------------------------------------------------
# 4. Unified `bswap status` & `bswap status --json`
# ---------------------------------------------------------------------------


def test_unified_bswap_status_text_and_enriched_json() -> None:
    """`bswap status` renders Codex fleet + Panel footer; `--json` enriches without breaking upstream keys."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with _isolated_mc(root) as env:
            _write_codex_fixture(env.widget_dir, env.codex_auth)
            (env.backup_dir / "settings.json").write_text(
                json.dumps(
                    {
                        "autoswitch": {
                            "enabled": True,
                            "strategy": "weekly-first",
                            "threshold": 85.0,
                            "weeklyThreshold": 88.0,
                            "model": "all",
                        }
                    }
                ),
                encoding="utf-8",
            )

            orig_run_cswap = bswap_cli._run_cswap
            orig_probe_rt = bswap_cli._probe_panel_runtime
            try:
                def _stub_cswap(args: list[str], *, show_banner: bool = False) -> int:
                    _ = show_banner
                    if "--json" in args:
                        print(json.dumps({"activeAccount": 2, "customUpstreamKey": "preserved"}))
                    else:
                        print("Active Claude slot: #2 (vlad)")
                    return 0

                bswap_cli._run_cswap = _stub_cswap  # type: ignore[assignment]
                bswap_cli._probe_panel_runtime = lambda **_kw: {  # type: ignore[assignment]
                    "brand": APP_BRAND,
                    "version": contracts.WIDGET_VERSION,
                    "runtime_version": "1.3.0",
                    "running": True,
                    "status": "running",
                    "pid": 7777,
                    "update_available": False,
                    "latest_version": None,
                    "fable_guard": True,
                }

                # 1. Text mode
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = bswap_cli.main(["status"])
                out = _plain(buf.getvalue())
                assert rc == 0, out
                assert "Codex Fleet (2):" in out, out
                assert "codex-main" in out and "7d 32%" in out and "2× credit (1× usable)" in out, out
                assert "codex-dead" in out and "bswap codex login codex-dead" in out, out
                assert "Panel: running (PID 7777)" in out, out
                assert f"v{contracts.WIDGET_VERSION}" in out and "Fable Guard ON" in out, out
                assert "weekly-first @ 85%" in out, out
                assert EMAIL_CANARY not in out and TOKEN_CANARY not in out

                # 2. `--json` mode preserves upstream keys + adds all 5 enriched sections
                buf_j = io.StringIO()
                with contextlib.redirect_stdout(buf_j):
                    rc_j = bswap_cli.main(["status", "--json"])
                raw_j = buf_j.getvalue()
                assert rc_j == 0 and "\x1b[" not in raw_j
                assert EMAIL_CANARY not in raw_j and TOKEN_CANARY not in raw_j
                data = json.loads(raw_j)
                assert data["activeAccount"] == 2 and data["customUpstreamKey"] == "preserved"
                assert data["codex"]["active_account"] == "codex-main"
                assert len(data["codex"]["accounts"]) == 2
                dead_entry = next(a for a in data["codex"]["accounts"] if a["alias"] == "codex-dead")
                assert dead_entry["needs_relogin"] is True
                assert dead_entry["relogin_hint"] == "bswap codex login codex-dead"
                assert data["panel"]["pid"] == 7777 and data["panel"]["running"] is True
                assert data["policy"]["strategy"] == "weekly-first" and data["policy"]["fable_guard"] is True
                assert "reset_radar" in data and "antigravity" in data
            finally:
                bswap_cli._run_cswap = orig_run_cswap
                bswap_cli._probe_panel_runtime = orig_probe_rt


# ---------------------------------------------------------------------------
# 5. First-Class `bswap codex` Parity & `codex_login.py` Brand + Wake Hook
# ---------------------------------------------------------------------------


def test_bswap_codex_parity_and_codex_login_brand_wake() -> None:
    """`bswap codex --help|login|add|enable|disable|alias|switch|adopt` + `codex_login.py` brand & wake."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with _isolated_mc(root) as env:
            _write_codex_fixture(env.widget_dir, env.codex_auth)
            wakes: list[tuple[str, ...]] = []
            orig_wake = bswap_cli._notify_panel_wake
            orig_resolve_cx = codex_login.resolve_codex_binary
            try:
                bswap_cli._notify_panel_wake = lambda scopes, **_kw: (wakes.append(tuple(scopes)), True)[1]  # type: ignore[assignment]
                codex_login.resolve_codex_binary = lambda *_a, **_kw: "/usr/local/bin/codex"  # type: ignore[assignment]

                # 1. Branded `--help`
                buf_h = io.StringIO()
                with contextlib.redirect_stdout(buf_h):
                    assert bswap_cli.main(["codex", "--help"]) == 0
                out_h = _plain(buf_h.getvalue())
                assert APP_BRAND in out_h and "python -m cc_usage_widget.codex_accounts" not in out_h
                for kw in ("login", "add", "enable", "disable", "alias", "switch", "adopt"):
                    assert kw in out_h, (kw, out_h)

                # 2. `bswap codex disable` & `enable`
                buf_dis = io.StringIO()
                with contextlib.redirect_stdout(buf_dis):
                    assert bswap_cli.main(["codex", "disable", "codex-dead"]) == 0
                entries = cx_mod.Registry(env.widget_dir / "codex_accounts.json").entries()
                assert any(e.alias == "codex-dead" and not e.enabled for e in entries)
                assert wakes[-1] == ("codex",)

                buf_en = io.StringIO()
                with contextlib.redirect_stdout(buf_en):
                    assert bswap_cli.main(["codex", "enable", "codex-dead"]) == 0
                entries = cx_mod.Registry(env.widget_dir / "codex_accounts.json").entries()
                assert any(e.alias == "codex-dead" and e.enabled for e in entries)
                assert wakes[-1] == ("codex",)

                # 3. `bswap codex alias <old> <new>`
                buf_al = io.StringIO()
                with contextlib.redirect_stdout(buf_al):
                    assert bswap_cli.main(["codex", "alias", "codex-dead", "codex-backup"]) == 0
                entries = cx_mod.Registry(env.widget_dir / "codex_accounts.json").entries()
                assert any(e.alias == "codex-backup" for e in entries)
                assert wakes[-1] == ("codex",)

                # 4. `bswap codex switch <alias>`
                buf_sw = io.StringIO()
                with contextlib.redirect_stdout(buf_sw):
                    assert bswap_cli.main(["codex", "switch", "codex-backup"]) == 0
                active_auth = json.loads(env.codex_auth.read_text(encoding="utf-8"))
                assert active_auth["tokens"]["account_id"] == "acct-dead-2222"
                assert wakes[-1] == ("codex",)

                # 5. `bswap codex login` & `bswap codex add` write branded 0700 `.command` with wake hook!
                for sub_cmd in (["codex", "login", "codex-main", "--no-open"], ["codex", "add", "--no-open"]):
                    buf_lg = io.StringIO()
                    with contextlib.redirect_stdout(buf_lg):
                        assert bswap_cli.main(sub_cmd) == 0
                scripts = sorted((env.widget_dir / "codex-accounts").glob("login-*.command"))
                assert len(scripts) >= 2, scripts
                body = scripts[0].read_text(encoding="utf-8")
                assert _mode(scripts[0]) == 0o700
                assert APP_BRAND in body and "Usage Bar" not in body, body
                assert 'notify_widget_wake(("codex",))' in body, body
                assert EMAIL_CANARY not in body and "refresh-" not in body
                # Valid bash syntax
                syntax = subprocess.run(["bash", "-n", str(scripts[0])], capture_output=True, text=True)
                assert syntax.returncode == 0, syntax.stderr

                # 6. `codex_login.main(["adopt", "--replace"])` triggers wake helper
                staged = env.widget_dir / "codex-accounts" / "new-test-adopt" / "auth.json"
                _write_codex_auth(staged, "acct-new-3333", mode=0o644)
                cx_wakes: list[bool] = []
                orig_cx_wake = codex_login._notify_codex_wake
                try:
                    codex_login._notify_codex_wake = lambda **_kw: (cx_wakes.append(True), True)[1]  # type: ignore[assignment]
                    out_ad = io.StringIO()
                    assert codex_login.main(
                        ["adopt", "--replace"],
                        accounts_dir=env.widget_dir / "codex-accounts",
                        registry_path=env.widget_dir / "codex_accounts.json",
                        out=out_ad,
                    ) == 0
                    assert cx_wakes == [True]
                finally:
                    codex_login._notify_codex_wake = orig_cx_wake
            finally:
                bswap_cli._notify_panel_wake = orig_wake
                codex_login.resolve_codex_binary = orig_resolve_cx


# ---------------------------------------------------------------------------
# 6. Expanded `bswap doctor [--fix] [--json] [--strict]` Self-Healing
# ---------------------------------------------------------------------------


def test_expanded_bswap_doctor_fix_json_strict_and_idempotency() -> None:
    """`bswap doctor --fix` heals plist, rival agent, perms, tmp orphans, Codex adopt, AGY key, venv."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with _isolated_mc(root, cswap_version="1.2.1") as env:
            _write_codex_fixture(env.widget_dir, env.codex_auth)

            # 1. Drifted LaunchAgent plist (0644, ExitTimeOut=5, ThrottleInterval=15, dead prog)
            plist_path = env.agents_dir / "com.cc-usage-widget.plist"
            with open(plist_path, "wb") as fh:
                plistlib.dump(
                    {
                        "Label": "com.cc-usage-widget",
                        "ProgramArguments": ["/dead/path/run.sh"],
                        "ExitTimeOut": 5,
                        "ThrottleInterval": 15,
                    },
                    fh,
                )
            os.chmod(plist_path, 0o644)

            # 2. Rival LaunchAgent plist
            rival_plist = env.agents_dir / "com.claude-swap.menubar.plist"
            rival_plist.write_text("<plist/>", encoding="utf-8")

            # 3. Stale ~/.local/bin/bswap launcher
            stale_bswap = env.local_bin / "bswap"
            stale_bswap.write_text("#!/bin/bash\npython3 -c \"sys.path.insert(0, '/old')\"\n", encoding="utf-8")
            os.chmod(stale_bswap, 0o755)

            # 4. Insecure state & credential permissions (0o644 / 0o755) + symlink that MUST NOT be chmodded
            (env.widget_dir / "settings.json").write_text(json.dumps({"belkins_fable_guard": True}), encoding="utf-8")
            os.chmod(env.widget_dir / "settings.json", 0o644)
            (env.widget_dir / "notify.json").write_text("{}", encoding="utf-8")
            os.chmod(env.widget_dir / "notify.json", 0o644)
            (env.widget_dir / "update_check.json").write_text("{}", encoding="utf-8")
            os.chmod(env.widget_dir / "update_check.json", 0o644)
            ext_target = root / "external_symlink_target.json"
            ext_target.write_text("{}", encoding="utf-8")
            os.chmod(ext_target, 0o644)
            (env.widget_dir / "history.json").symlink_to(ext_target)
            key_file = env.widget_dir / "gemini_api_key.json"
            key_file.write_text(json.dumps({"api_key": API_KEY_CANARY}), encoding="utf-8")
            os.chmod(key_file, 0o644)
            logs_dir = env.widget_dir / "logs"
            logs_dir.mkdir(parents=True, exist_ok=True)
            os.chmod(logs_dir, 0o755)
            cx_auth = env.widget_dir / "codex-accounts" / "acct-alpha-1111" / "auth.json"
            os.chmod(cx_auth, 0o644)
            os.chmod(cx_auth.parent, 0o755)

            # 5. Stale temp orphans (>24h old)
            old_ts = FIXED_NOW - 100_000.0
            orphan_top = env.widget_dir / "scan_state_dedup.json.tmp.999991"
            orphan_top.write_text("stale", encoding="utf-8")
            os.utime(orphan_top, (old_ts, old_ts))
            orphan_relogin = env.widget_dir / "belkins_claude_relogin.command"
            orphan_relogin.write_text("#!/bin/bash\n", encoding="utf-8")
            os.utime(orphan_relogin, (old_ts, old_ts))
            orphan_cx_tmp = env.widget_dir / "codex-accounts" / "acct-alpha-1111" / "auth.json.tmp.999991_abc"
            orphan_cx_tmp.write_text("stale", encoding="utf-8")
            os.utime(orphan_cx_tmp, (old_ts, old_ts))

            # 6. Pending settled Codex new-*/auth.json
            pending_auth = env.widget_dir / "codex-accounts" / "new-settled-1" / "auth.json"
            _write_codex_auth(pending_auth, "acct-adopted-5555", mode=0o644)
            os.utime(pending_auth, (FIXED_NOW - 120.0, FIXED_NOW - 120.0))

            # 7. Corrupt settings.local.json (must report settings.local.json accurately!)
            (env.backup_dir / "settings.json").write_text(
                json.dumps(
                    {
                        "autoswitch": {
                            "enabled": True,
                            "model": "all",
                            "weeklyThreshold": 88.0,
                            "cooldownSeconds": 120.0,
                            "intervalSeconds": 30.0,
                            "hysteresisPct": 10.0,
                        }
                    }
                ),
                encoding="utf-8",
            )
            (env.backup_dir / "settings.local.json").write_text("{corrupt", encoding="utf-8")

            # Mock launchctl + runtime venv health (missing rumps -> repaired)
            rumps_repaired = [False]
            launchctl_seen: list[list[str]] = []

            def _fake_sub(cmd, **_kw):
                c = [str(x) for x in cmd]
                if c[0] == "launchctl":
                    launchctl_seen.append(c)
                    if c[1] == "print" and "com.claude-swap.menubar" in c[-1]:
                        return SimpleNamespace(returncode=113, stdout="", stderr="")
                    if c[1] == "print":
                        return SimpleNamespace(returncode=0, stdout="state = running\npid = 5555\n", stderr="")
                    return SimpleNamespace(returncode=0, stdout="", stderr="")
                return SimpleNamespace(returncode=0, stdout="", stderr="")

            def _fake_venv_check():
                return {
                    "checked": True,
                    "python": "/fake/uv/python",
                    "version_ok": True,
                    "rumps_appkit_ok": rumps_repaired[0],
                    "error": "" if rumps_repaired[0] else "rumps/AppKit import failed in /fake/uv/python",
                }

            def _fake_spawn(cmd, **_kw):
                c = [str(x) for x in cmd]
                if "pip" in c and "rumps" in c:
                    rumps_repaired[0] = True
                return SimpleNamespace(returncode=0, stdout="", stderr="")

            orig_sub = subprocess.run
            orig_venv = bswap_cli._check_runtime_venv_health
            orig_spawn = bswap_cli.spawn_run
            orig_resolve_tool = bswap_cli._resolve_tool_bin
            wakes: list[tuple[str, ...]] = []
            orig_wake = bswap_cli._notify_panel_wake
            try:
                subprocess.run = _fake_sub  # type: ignore[assignment]
                bswap_cli._check_runtime_venv_health = _fake_venv_check  # type: ignore[assignment]
                bswap_cli.spawn_run = _fake_spawn  # type: ignore[assignment]
                bswap_cli._resolve_tool_bin = lambda name: "/fake/uv" if name == "uv" else None  # type: ignore[assignment]
                bswap_cli._notify_panel_wake = lambda scopes, **_kw: (wakes.append(tuple(scopes)), True)[1]  # type: ignore[assignment]

                # A. Pre-fix `bswap doctor --json --strict` detects all findings, exits 1, leaks zero secrets!
                buf_j = io.StringIO()
                with contextlib.redirect_stdout(buf_j):
                    rc_strict = bswap_cli.main(["doctor", "--json", "--strict"])
                assert rc_strict == 1
                raw_j = buf_j.getvalue()
                assert "\x1b[" not in raw_j
                assert API_KEY_CANARY not in raw_j and EMAIL_CANARY not in raw_j and TOKEN_CANARY not in raw_j
                doc = json.loads(raw_j)
                assert doc["ok"] is False
                assert doc["launchagent"]["plist_drifted"] is True
                assert doc["rival_launchagent"]["plist_present"] is True
                assert doc["permissions"]["bad_files_count"] >= 5
                assert doc["permissions"]["bad_dirs_count"] >= 2
                assert doc["temp_orphans"]["total"] >= 3
                assert doc["codex"]["pending_adopt"] is True
                assert len(doc["codex"]["needs_relogin"]) == 1
                assert doc["antigravity"]["key_bad_perms"] is True
                assert doc["v12_diagnostics"]["cswap_below_130"] is True
                assert doc["runtime_venv"]["rumps_appkit_ok"] is False
                assert any("settings.local.json" in iss for iss in doc["issues"]), doc["issues"]

                # Fix the corrupt settings.local.json before --fix so we verify clean healing
                (env.backup_dir / "settings.local.json").unlink()

                # B. Run `bswap doctor --fix`
                buf_fix = io.StringIO()
                with contextlib.redirect_stdout(buf_fix):
                    rc_fix = bswap_cli.main(["doctor", "--fix"])
                out_fix = _plain(buf_fix.getvalue())
                assert rc_fix == 0, out_fix
                assert "4. Credit Cache, Runtime & Panel LaunchAgent" in out_fix, out_fix
                assert "claude-swap v1.2.1 installed (< 1.3.0)" in out_fix, out_fix
                assert "bswap codex login codex-dead" in out_fix, out_fix
                assert API_KEY_CANARY not in out_fix and EMAIL_CANARY not in out_fix

                # Verify all heals landed on disk!
                assert _mode(plist_path) == 0o600
                with open(plist_path, "rb") as fh:
                    healed_pl = plistlib.load(fh)
                assert healed_pl["ExitTimeOut"] == 20 and healed_pl["ThrottleInterval"] == 60
                assert not rival_plist.exists() and (env.agents_dir / "com.claude-swap.menubar.plist.disabled").is_file()
                assert any("com.claude-swap.menubar" in " ".join(c) and c[1] == "bootout" for c in launchctl_seen)
                assert _mode(key_file) == 0o600
                assert _mode(env.widget_dir / "notify.json") == 0o600
                assert _mode(env.widget_dir / "update_check.json") == 0o600
                assert _mode(ext_target) == 0o644  # symlink target MUST NOT be chmodded
                assert _mode(cx_auth) == 0o600 and _mode(cx_auth.parent) == 0o700
                assert _mode(logs_dir) == 0o700
                assert not orphan_top.exists() and not orphan_relogin.exists() and not orphan_cx_tmp.exists()
                assert not pending_auth.exists()
                assert (env.widget_dir / "codex-accounts" / "acct-adopted-5555" / "auth.json").is_file()
                assert rumps_repaired[0] is True
                assert wakes and set(wakes[-1]) == {"settings", "accounts", "codex", "antigravity"}

                # Post-fix JSON confirms launchers & plist are cleanly reconciled
                buf_j2 = io.StringIO()
                with contextlib.redirect_stdout(buf_j2):
                    assert bswap_cli.main(["doctor", "--json"]) == 0
                doc2 = json.loads(buf_j2.getvalue())
                assert doc2["launchers"]["stale_bswap"] is False
                assert doc2["launchers"]["stale_belkins"] is False
                assert doc2["launchagent"]["plist_drifted"] is False

                # C. Second `bswap doctor --fix` is idempotent ("Nothing needed fixing")!
                buf_fix2 = io.StringIO()
                with contextlib.redirect_stdout(buf_fix2):
                    rc_fix2 = bswap_cli.main(["doctor", "--fix"])
                assert rc_fix2 == 0
                assert "Nothing needed fixing" in _plain(buf_fix2.getvalue()), _plain(buf_fix2.getvalue())
            finally:
                subprocess.run = orig_sub
                bswap_cli._check_runtime_venv_health = orig_venv
                bswap_cli.spawn_run = orig_spawn
                bswap_cli._resolve_tool_bin = orig_resolve_tool
                bswap_cli._notify_panel_wake = orig_wake


# ---------------------------------------------------------------------------
# 7. Unified `bswap` TUI Mission Control
# ---------------------------------------------------------------------------


def test_tui_mission_control_modals_update_badge_watch_strip_and_wake() -> None:
    """`BelkinsTuiApp` exposes Codex/AGY/Doctor/Panel modals, update badge, AGY Watch strip & live wake."""
    try:
        import claude_swap.tui.dashboard as cswap_dash
        from claude_swap.tui.app import CswapApp
        from claude_swap.tui.theme import CSWAP_DARK
    except Exception:
        return  # Gracefully skip Textual TUI test under bare python3

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with _isolated_mc(root) as env:
            _write_codex_fixture(env.widget_dir, env.codex_auth)
            with _env_patch({"BELKINS_MOCK_UPDATE_VERSION": "1.9.5"}):
                app = bswap_cli._build_belkins_tui_app(SimpleNamespace(), start="dashboard", detected="dark")
                pushed: list[Any] = []
                orig_push = CswapApp.push_screen
                try:
                    CswapApp.push_screen = lambda self, scr, *a, **kw: pushed.append(scr)  # type: ignore[method-assign]
                    app.push_screen(cswap_dash.DashboardScreen())
                    app.push_screen(cswap_dash.WatchScreen())
                finally:
                    CswapApp.push_screen = orig_push  # type: ignore[method-assign]

                dash_scr, watch_scr = pushed[0], pushed[1]
                binding_keys = {b.key for b in dash_scr.BINDINGS}
                for key in ("c", "a", "d", "p", "u", "v", "r", "m"):
                    assert key in binding_keys, binding_keys

                root_entries = dash_scr._root_entries()
                root_ids = [aid for _lbl, aid in root_entries]
                for aid in ("belkins-codex", "belkins-agy", "belkins-resets", "belkins-doctor", "belkins-panel", "belkins-cyber-forge"):
                    assert aid in root_ids, root_ids
                # Menu readability gate: no repetitive category prefix spam on every row,
                # visual section headers exist, and clean original wording is preserved.
                root_labels = [lbl for lbl, _aid in root_entries]
                for spam in ("Fleet ·", "Panel & Policy ·", "Cyber-Forge ·"):
                    assert not any(spam in lbl for lbl in root_labels), root_labels
                assert any(lbl == "FLEET" and aid.startswith("__section__:") for lbl, aid in root_entries)
                assert any(lbl == "PANEL & TOOLS" and aid.startswith("__section__:") for lbl, aid in root_entries)
                assert any(lbl == "ACCOUNTS" and aid.startswith("__section__:") for lbl, aid in root_entries)
                assert any("Switch account…" in lbl for lbl in root_labels), root_labels
                assert any("Watch accounts" in lbl for lbl in root_labels), root_labels
                # Verify section headers build disabled ListItems and first selectable index skips leading header
                menu_widgets = dash_scr._build_menu_widgets(root_entries)
                assert menu_widgets[0].disabled is True
                assert dash_scr._first_selectable_index(root_entries, 0) == 1
                # Verify Cyber-Forge submenu holds all 5 companion entries cleanly
                forge_ids = [aid for _lbl, aid in dash_scr._cyber_forge_entries()]
                for aid in ("belkins-claim", "belkins-vault", "belkins-raid", "belkins-morph", "belkins-trophies", "back"):
                    assert aid in forge_ids, forge_ids

                # Verify submenu entry builders populate cleanly with zero emails
                codex_entries = dash_scr._codex_entries()
                assert any("codex-switch:acct-alpha-1111" == aid for _l, aid in codex_entries), codex_entries
                assert any("codex-login" == aid for _l, aid in codex_entries)
                assert all(EMAIL_CANARY not in lbl for lbl, _ in codex_entries)

                agy_entries = dash_scr._agy_entries()
                assert any("Plan:" in lbl for lbl, _ in agy_entries), agy_entries

                doc_entries = dash_scr._doctor_entries()
                assert any(aid == "doctor-toggle-fable" for _l, aid in doc_entries)
                assert any(aid == "doctor-run-fix" for _l, aid in doc_entries)

                panel_entries = dash_scr._panel_entries()
                assert any(aid == "panel-wake" for _l, aid in panel_entries)
                assert any(aid == "panel-reload" for _l, aid in panel_entries)

                # Verify BelkinsHudPanel shows update-ready indicator (`⬆ v1.9.5 ready`)
                hud = next(w for w in dash_scr.compose() if getattr(w, "id", None) == "belkins-hud")
                hud._app_override = SimpleNamespace(current_theme=CSWAP_DARK)  # type: ignore[attr-defined]
                hud_cls = type(hud)
                orig_hud_app = hud_cls.app
                try:
                    hud_cls.app = property(lambda self: self._app_override)  # type: ignore[assignment]
                    hud_txt = hud.render().plain
                finally:
                    hud_cls.app = orig_hud_app  # type: ignore[assignment]
                assert "v1.9.5 ready" in hud_txt, hud_txt

                # Verify Watch strip includes active Codex alias + AGY status
                watch_panel = next(w for w in watch_scr.compose() if getattr(w, "id", None) == "belkins-reset-radar")
                watch_panel._app_override = SimpleNamespace(current_theme=CSWAP_DARK)  # type: ignore[attr-defined]
                wp_cls = type(watch_panel)
                orig_wp_app = wp_cls.app
                try:
                    wp_cls.app = property(lambda self: self._app_override)  # type: ignore[assignment]
                    wp_txt = watch_panel.render().plain
                finally:
                    wp_cls.app = orig_wp_app  # type: ignore[assignment]
                assert "codex-main" in wp_txt and "AGY" in wp_txt, wp_txt
                assert EMAIL_CANARY not in wp_txt

                # Verify TUI mutations emit live wake!
                tui_wakes: list[tuple[str, ...]] = []
                notifs: list[str] = []
                orig_wake = bswap_cli._notify_panel_wake
                dash_scr._app_override = SimpleNamespace(notify=lambda msg, **_k: notifs.append(str(msg)))  # type: ignore[attr-defined]
                dash_cls = type(dash_scr)
                orig_dash_app = dash_cls.app

                async def _noop_refresh(_entries):
                    return None

                dash_scr._refresh_current_menu = _noop_refresh  # type: ignore[method-assign]
                dash_scr._refresh_hud = lambda: None  # type: ignore[method-assign]
                try:
                    dash_cls.app = property(lambda self: self._app_override)  # type: ignore[assignment]
                    bswap_cli._notify_panel_wake = lambda scopes, **_kw: (tui_wakes.append(tuple(scopes)), True)[1]  # type: ignore[assignment]
                    asyncio.run(dash_scr._dispatch("doctor-toggle-fable"))
                    asyncio.run(dash_scr._dispatch("codex-switch:acct-dead-2222"))
                    asyncio.run(dash_scr._dispatch("raid-strike:1"))
                finally:
                    dash_cls.app = orig_dash_app  # type: ignore[assignment]
                    bswap_cli._notify_panel_wake = orig_wake

                assert ("settings", "accounts") in tui_wakes, tui_wakes
                assert ("codex",) in tui_wakes, tui_wakes
                assert ("game",) in tui_wakes, tui_wakes


# ---------------------------------------------------------------------------
# 8. P2 Ergonomics: Completions, Grouped Help, Uninstall & Quoting in Shims
# ---------------------------------------------------------------------------


def test_completions_grouped_help_uninstall_and_shim_quoting() -> None:
    """`bswap completions zsh|bash|fish`, grouped `--help`, `bswap uninstall`, and quoted shims."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with _isolated_mc(root) as env:
            # 1. Completions for zsh, bash, fish (no stderr pollution even with mock update!)
            with _env_patch({"BELKINS_MOCK_UPDATE_VERSION": "1.9.9"}):
                for shell, marker in (
                    ("zsh", "#compdef bswap belkins"),
                    ("bash", "complete -F _bswap_complete bswap belkins"),
                    ("fish", "complete -c bswap"),
                ):
                    out_c, err_c = io.StringIO(), io.StringIO()
                    with contextlib.redirect_stdout(out_c), contextlib.redirect_stderr(err_c):
                        rc = bswap_cli.main(["completions", shell])
                    assert rc == 0, (shell, err_c.getvalue())
                    assert err_c.getvalue() == "", (shell, err_c.getvalue())
                    txt = out_c.getvalue()
                    assert marker in txt, (shell, txt[:200])
                    for sub in ("doctor", "codex", "bar", "completions", "uninstall", "check-update"):
                        assert sub in txt, (shell, sub)

                err_bad = io.StringIO()
                with contextlib.redirect_stderr(err_bad):
                    assert bswap_cli.main(["completions", "tcsh"]) == 2

            # 2. Grouped `--help`
            buf_h = io.StringIO()
            with contextlib.redirect_stdout(buf_h):
                assert bswap_cli.main(["--help"]) == 0
            help_txt = _plain(buf_h.getvalue())
            for heading in ("Fleet (", "Panel & System:", "Auto-Switch & Safety:", "Companion & Cyber-Forge:"):
                assert heading in help_txt, heading
            assert "(claude-swap v1.2+)" not in help_txt and "Belkins Usage Bar" not in help_txt
            assert "bswap completions [zsh|bash|fish]" in help_txt
            assert "bswap uninstall [--purge-data]" in help_txt

            # 3. `bswap uninstall [--purge-data]` delegates to `uninstall.sh`
            uninst = env.widget_dir / "uninstall.sh"
            uninst.write_text("#!/usr/bin/env bash\necho UNINST_ARGS:$*\n", encoding="utf-8")
            os.chmod(uninst, 0o755)
            seen_u: list[list[str]] = []
            orig_run = subprocess.run
            try:
                subprocess.run = lambda cmd, **_k: (seen_u.append(list(cmd)), SimpleNamespace(returncode=0))[1]  # type: ignore[assignment]
                assert bswap_cli.main(["uninstall"]) == 0
                assert seen_u[-1] == ["bash", str(uninst)]
                assert bswap_cli.main(["uninstall", "--purge-data"]) == 0
                assert seen_u[-1] == ["bash", str(uninst), "--purge-data"]
                err_u = io.StringIO()
                with contextlib.redirect_stderr(err_u):
                    assert bswap_cli.main(["uninstall", "--bad-flag"]) == 2
            finally:
                subprocess.run = orig_run

            # 4. `_cmd_shim on` with spaces & single quote in WIDGET_DIR / SHIMS_DIR passes `bash -n`
            tricky_dir = root / "O'Brien's Workspace" / "panel dir"
            tricky_dir.mkdir(parents=True, exist_ok=True)
            bswap_cli.WIDGET_DIR = tricky_dir
            bswap_cli.SHIMS_DIR = tricky_dir / "shims"
            buf_sh = io.StringIO()
            with contextlib.redirect_stdout(buf_sh):
                assert bswap_cli.main(["shim", "on"]) == 0
            for shim_name in ("claude", "codex"):
                shim_p = tricky_dir / "shims" / shim_name
                assert shim_p.is_file()
                shim_txt = shim_p.read_text(encoding="utf-8")
                assert '"$UV_BIN" tool dir' in shim_txt, shim_txt
                chk = subprocess.run(["bash", "-n", str(shim_p)], capture_output=True, text=True)
                assert chk.returncode == 0, (shim_name, chk.stderr)


# ---------------------------------------------------------------------------
# 9. Exhaustive Live-Wake Scope Audit Across Mutating CLI Commands
# ---------------------------------------------------------------------------


def test_live_wake_emitted_for_every_mutating_cli_command() -> None:
    """Every mutating `bswap` CLI command emits the exact required wake scope(s)."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with _isolated_mc(root) as env:
            _write_codex_fixture(env.widget_dir, env.codex_auth)
            (env.backup_dir / "sequence.json").write_text(
                json.dumps({"activeAccountNumber": 1, "accounts": {"1": {"alias": "vlad"}}}),
                encoding="utf-8",
            )
            (env.backup_dir / "settings.json").write_text(
                json.dumps({"autoswitch": {"enabled": True, "strategy": "best"}}),
                encoding="utf-8",
            )

            recorded: list[tuple[str, ...]] = []
            orig_wake = bswap_cli._notify_panel_wake
            orig_run_cswap = bswap_cli._run_cswap
            try:
                bswap_cli._notify_panel_wake = lambda scopes, **_kw: (recorded.append(tuple(scopes)), True)[1]  # type: ignore[assignment]
                bswap_cli._run_cswap = lambda _args, **_kw: 0  # type: ignore[assignment]

                def _expect(argv: list[str], expected_scopes: set[str], *, stdin_text: str | None = None) -> None:
                    recorded.clear()
                    out_b, err_b = io.StringIO(), io.StringIO()
                    orig_stdin = sys.stdin
                    try:
                        if stdin_text is not None:
                            sys.stdin = io.StringIO(stdin_text)
                        with contextlib.redirect_stdout(out_b), contextlib.redirect_stderr(err_b):
                            rc = bswap_cli.main(argv)
                    finally:
                        sys.stdin = orig_stdin
                    assert rc == 0, (argv, rc, out_b.getvalue(), err_b.getvalue())
                    assert recorded, f"Expected live wake for {argv}, got none"
                    assert set(recorded[-1]) == expected_scopes, (argv, recorded, expected_scopes)

                # Accounts mutations
                for argv in (
                    ["switch", "1"],
                    ["1"],
                    ["enable", "1"],
                    ["disable", "1"],
                    ["priority", "1", "200"],
                    ["add"],
                    ["login", "1"],
                    ["add-token"],
                    ["remove", "1"],
                    ["alias", "1", "v"],
                    ["map", "."],
                ):
                    _expect(argv, {"accounts"})

                # Accounts + Settings mutations
                for argv in (
                    ["strategy", "weekly-first"],
                    ["threshold", "85"],
                    ["model", "all"],
                    ["config", "set", "usage.headerProbe", "true"],
                ):
                    _expect(argv, {"accounts", "settings"})

                # Fable Guard & ROI mutations
                _expect(["fable-guard", "off"], {"settings", "accounts"})
                _expect(["fable-guard", "on"], {"settings", "accounts"})
                _expect(["roi", "400"], {"settings", "accounts"})

                # Codex mutations
                _expect(["codex", "switch", "codex-main"], {"codex"})
                _expect(["codex", "disable", "codex-dead"], {"codex"})
                _expect(["codex", "enable", "codex-dead"], {"codex"})
                _expect(["codex", "alias", "codex-dead", "codex-2"], {"codex"})

                # Antigravity mutations
                _expect(["agy", "key", "set", "--stdin"], {"antigravity"}, stdin_text=API_KEY_CANARY + "\n")
                _expect(["agy", "key", "clear"], {"antigravity"})

                # Game mutations
                _expect(["raid", "1"], {"game"})
                _expect(["morph", "auto"], {"game"})

                # Doctor --fix
                _expect(["doctor", "--fix"], {"settings", "accounts", "codex", "antigravity"})

                # Bar refresh & check-update
                _expect(["bar", "refresh"], {"all"})
                _expect(["bar", "check-update"], {"update"})
            finally:
                bswap_cli._notify_panel_wake = orig_wake
                bswap_cli._run_cswap = orig_run_cswap

            # Verify CC_USAGE_WIDGET_NO_REVEAL=1 suppresses real wake unless BELKINS_FORCE_WAKE=1
            wake_p = wake.wake_file_path(env.widget_dir)
            wake_p.unlink(missing_ok=True)
            with _env_patch({"CC_USAGE_WIDGET_NO_REVEAL": "1", "BELKINS_FORCE_WAKE": None}):
                assert bswap_cli._notify_panel_wake(("accounts",)) is False
                assert not wake_p.exists()
            with _env_patch({"CC_USAGE_WIDGET_NO_REVEAL": "1", "BELKINS_FORCE_WAKE": "1"}):
                bswap_cli._notify_panel_wake(("accounts",))
                assert wake_p.is_file() and _mode(wake_p) == 0o600
                assert json.loads(wake_p.read_text(encoding="utf-8"))["scopes"] == ["accounts"]


# ---------------------------------------------------------------------------
# 10. Bare `python3 -W error` Subprocess Compatibility
# ---------------------------------------------------------------------------


def test_bare_python3_w_error_mission_control_smoke() -> None:
    """Mission Control commands run cleanly in bare `python3 -W error` with `claude_swap`/`rumps` masked."""
    repo_root = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        widget_dir = root / "widget"
        widget_dir.mkdir(parents=True, exist_ok=True)
        backup_dir = root / "backup"
        backup_dir.mkdir(parents=True, exist_ok=True)
        agents_dir = root / "LaunchAgents"
        agents_dir.mkdir(parents=True, exist_ok=True)
        local_bin = root / "local_bin"
        local_bin.mkdir(parents=True, exist_ok=True)

        script = f"""
import contextlib, io, json, os, sys
from pathlib import Path
sys.path.insert(0, {str(repo_root)!r})
sys.modules["claude_swap"] = None
sys.modules["rumps"] = None
from cc_usage_widget import bswap_cli

bswap_cli.WIDGET_DIR = Path({str(widget_dir)!r})
bswap_cli.SHIMS_DIR = Path({str(widget_dir / 'shims')!r})
bswap_cli._backup_dir = lambda: Path({str(backup_dir)!r})
bswap_cli._claude_config_path = lambda _s=None: Path({str(root / '.claude.json')!r})
bswap_cli._launch_agents_dir = lambda: Path({str(agents_dir)!r})
bswap_cli._local_bin_dir = lambda: Path({str(local_bin)!r})
bswap_cli._run_cswap = lambda args, **_kw: (print(json.dumps({{"activeAccount": 1}})) if "--json" in args else None, 0)[1]

# 1. bar refresh + bar status --json
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    assert bswap_cli.main(["bar", "refresh"]) == 0
    assert bswap_cli.main(["bar", "status", "--json"]) == 0
# The JSON starts at the first brace: `bar refresh` prints none. (A captured stdout is not a
# terminal, so no colour code comes before it since wave 6: SPEC-CAPACITY 18.4.)
assert "\x1b" not in buf.getvalue(), buf.getvalue()
assert json.loads("{{" + buf.getvalue().split("{{", 1)[1])["brand"] == "Belkins Usage Panel"

# 2. dashboard --no-open
buf_d = io.StringIO()
with contextlib.redirect_stdout(buf_d):
    assert bswap_cli.main(["dashboard", "--no-open"]) == 0
assert (Path({str(widget_dir)!r}) / "dashboard.html").is_file()

# 3. codex --help, doctor --json, status --json, completions zsh/bash/fish
for argv in (["codex", "--help"], ["doctor", "--json"], ["status", "--json"], ["completions", "zsh"], ["completions", "bash"], ["completions", "fish"]):
    b = io.StringIO()
    with contextlib.redirect_stdout(b):
        assert bswap_cli.main(argv) == 0, argv
    if "--json" in argv:
        json.loads(b.getvalue())

print("BARE_PYTHON3_MISSION_CONTROL_W_ERROR_OK")
"""
        env = dict(os.environ)
        env["CC_USAGE_WIDGET_NO_REVEAL"] = "1"
        env["HOME"] = str(root / "fake_home")
        (root / "fake_home").mkdir(parents=True, exist_ok=True)
        proc = subprocess.run(
            ["python3", "-W", "error", "-c", script],
            capture_output=True,
            text=True,
            env=env,
            timeout=25,
        )
        assert proc.returncode == 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
        assert "BARE_PYTHON3_MISSION_CONTROL_W_ERROR_OK" in proc.stdout, proc.stdout


# ---------------------------------------------------------------------------
# Standalone Test Runner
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
    total = len(tests)
    print(f"\n{total - len(failures)} passed, {len(failures)} failed, out of {total}")
    if failures:
        print("failed: " + ", ".join(failures))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
