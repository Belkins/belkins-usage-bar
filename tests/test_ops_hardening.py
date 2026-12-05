"""Hermetic ops, installer, uninstaller, packaging, and temp-hygiene tests.

Covers:
  1. `install.sh`:
     - Tricky install paths with spaces, single quotes (`'`), and `&`
       (valid XML plist at `0o600`, quote-safe `run.sh` / `bswap` / `belkins`,
       identical execution of `bswap` and `belkins`, `logs/` at `0o700`,
       Belkins Usage Panel branding, proxy/CA/profile forwarding).
     - Non-default `UV_TOOL_DIR` resolution and automatic `rumps` repair inside
       an existing `claude-swap` venv (instead of silently falling back to an
       isolated venv without `claude_swap`), plus Python `< 3.12` rejection.
     - `~/.local/bin` missing-`PATH` notice and macOS TCC folder warnings
       (`~/Desktop`, `~/Documents`, `~/Downloads`).
  2. `uninstall.sh`:
     - Default mode removes LaunchAgent, venv, launchers (including `$HOME`-form
       and quoted-path launchers), shims, caches, `*.command`, and `*.tmp*`
       while preserving credentials, `history.sqlite*`, and `backup-state-*/`
       with a clear summary — and never touches another install's launchers.
     - `--purge-data` deletes credentials, history, and backups cleanly.
  3. `package.sh` + `.gitignore` + `updater.py` hygiene parity:
     - Default version derives from `contracts.WIDGET_VERSION` (not `1.0.0`),
       and explicit CLI versions still override it.
     - `--dry-run` enforces the runtime-state leak guard (negative control).
     - Every state/credential/helper path in `contracts.py` and runtime writers
       is covered by both `.gitignore` (`git check-ignore`) and `package.sh`.
     - `updater.py` temp files (`.update_check.json.*.tmp.json`) match
       `__main__._TMP_ORPHAN_RE` and are swept by `_sweep_tmp_orphans()`.

All tests run hermetically in temporary directories — never touching real
`~/Library/LaunchAgents`, `~/.local/bin`, credentials, or the network.

Run directly::

    CC_USAGE_WIDGET_NO_REVEAL=1 python3 -W error tests/test_ops_hardening.py
"""

from __future__ import annotations

import json
import os
import plistlib
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path
from typing import Any

os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from cc_usage_widget import __main__ as main_mod  # noqa: E402
from cc_usage_widget import contracts  # noqa: E402
from cc_usage_widget import updater  # noqa: E402

_FAKE_LAUNCHCTL = """#!/bin/sh
echo "$*" >> "${FAKE_LAUNCHCTL_LOG:-/dev/null}"
case "$1" in
  print) exit 113 ;;
  bootout) exit 0 ;;
  bootstrap) exit 0 ;;
esac
exit 0
"""


def _write_exec(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)
    return path


def _make_stub_python(
    py_path: Path,
    site_dir: Path,
    *,
    with_rumps: bool = True,
    fake_version: tuple[int, int] | None = None,
) -> Path:
    """Create a hermetic Python wrapper backed by ``sys.executable``."""
    site_dir.mkdir(parents=True, exist_ok=True)
    if with_rumps:
        (site_dir / "rumps.py").write_text("", encoding="utf-8")
        (site_dir / "AppKit.py").write_text("", encoding="utf-8")
    if fake_version is not None:
        maj, min_v = fake_version
        body = (
            "#!/bin/sh\n"
            f'if [ "${{1:-}}" = "-c" ] && printf "%s" "${{2:-}}" | grep -q "version_info"; then\n'
            f'  exec "{sys.executable}" -c "import sys; sys.exit(0 if ({maj}, {min_v}) >= (3, 12) else 1)"\n'
            "fi\n"
            f'PYTHONPATH="{site_dir}${{PYTHONPATH:+:$PYTHONPATH}}" exec "{sys.executable}" "$@"\n'
        )
    else:
        body = (
            "#!/bin/sh\n"
            f'PYTHONPATH="{site_dir}${{PYTHONPATH:+:$PYTHONPATH}}" exec "{sys.executable}" "$@"\n'
        )
    return _write_exec(py_path, body)


def _copy_widget_for_install(dest: Path) -> Path:
    shutil.copytree(
        REPO_ROOT / "cc_usage_widget",
        dest / "cc_usage_widget",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    shutil.copy2(REPO_ROOT / "install.sh", dest / "install.sh")
    (dest / "install.sh").chmod(0o755)
    return dest


# ---------------------------------------------------------------------------
# 1. install.sh: tricky paths, XML safety, branding, bswap/belkins parity
# ---------------------------------------------------------------------------


def test_install_sh_handles_spaces_quotes_and_ampersand_with_launcher_parity() -> None:
    if sys.platform != "darwin":
        return
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        home = root / "home"
        home.mkdir()
        # Tricky path: space + single quote + ampersand
        here = _copy_widget_for_install(home / "O'Connor & Co" / "usage bar")
        venv = root / "venv's & py"
        _make_stub_python(venv / "bin" / "python", root / "stub_site", with_rumps=True)

        fakebin = root / "fakebin"
        _write_exec(fakebin / "launchctl", _FAKE_LAUNCHCTL)

        proxy_secret = "http://user&1:p<a's>@proxy.example.test:8080/?x=1&y=2"
        env = {
            "HOME": str(home),
            "PATH": f"{fakebin}:/usr/bin:/bin:/usr/sbin:/sbin",
            "CC_WIDGET_VENV": str(venv),
            "HTTPS_PROXY": proxy_secret,
            "https_proxy": "",
            "SSL_CERT_FILE": "/etc/ssl/corp & ca.pem",
            "CC_USAGE_WIDGET_NO_REVEAL": "1",
        }
        proc = subprocess.run(
            ["/bin/bash", str(here / "install.sh"), "--launch-agent"],
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert proc.returncode == 0, (proc.returncode, proc.stdout, proc.stderr)
        combined = proc.stdout + proc.stderr
        assert "Belkins Usage Panel" in combined, combined
        assert "bar-chart icon" not in combined, combined
        assert "cc-usage-widget installer" not in combined, combined
        assert proxy_secret not in combined, "proxy secret echoed to output"

        # logs/ created at 0o700
        logs_dir = here / "logs"
        assert logs_dir.is_dir()
        assert stat.S_IMODE(logs_dir.stat().st_mode) == 0o700, oct(logs_dir.stat().st_mode)

        # Plist is 0o600, valid XML even with & and ' in $HERE, and forwards env
        plist_path = home / "Library" / "LaunchAgents" / "com.cc-usage-widget.plist"
        assert plist_path.is_file()
        assert stat.S_IMODE(plist_path.stat().st_mode) == 0o600, oct(plist_path.stat().st_mode)
        plist_bytes = plist_path.read_bytes()
        assert b"&amp;" in plist_bytes
        plist = plistlib.loads(plist_bytes)
        assert plist["Label"] == "com.cc-usage-widget"
        assert plist["ProgramArguments"] == [str(here / "run.sh")]
        assert plist["StandardOutPath"] == str(here / "logs" / "widget.log")
        assert plist["StandardErrorPath"] == str(here / "logs" / "widget.log")
        assert plist["ExitTimeOut"] >= 20
        assert plist["ThrottleInterval"] >= 60
        assert plist["EnvironmentVariables"]["HTTPS_PROXY"] == proxy_secret
        assert plist["EnvironmentVariables"]["https_proxy"] == ""
        assert plist["EnvironmentVariables"]["SSL_CERT_FILE"] == "/etc/ssl/corp & ca.pem"

        # Launchers exist, executable, quote-safe (no `sys.path.insert(0, '...')`)
        bswap_bin = home / ".local" / "bin" / "bswap"
        belkins_bin = home / ".local" / "bin" / "belkins"
        run_sh = here / "run.sh"
        for script_path in (run_sh, bswap_bin, belkins_bin):
            assert script_path.is_file(), script_path
            assert stat.S_IMODE(script_path.stat().st_mode) == 0o755, script_path
            chk = subprocess.run(["/bin/bash", "-n", str(script_path)], capture_output=True, text=True)
            assert chk.returncode == 0, (script_path, chk.stderr)

        bswap_src = bswap_bin.read_text(encoding="utf-8")
        assert "sys.path.insert" not in bswap_src, bswap_src
        assert "PYTHONSAFEPATH=1" in bswap_src, bswap_src
        assert "-m cc_usage_widget.bswap_cli" in bswap_src, bswap_src

        # Even if cwd contains a shadow `cc_usage_widget/` package (e.g. a dev repo clone),
        # `PYTHONSAFEPATH=1` ensures `bswap` imports the installed copy instead of cwd.
        shadow_dir = root / "shadow-clone"
        shadow_pkg = shadow_dir / "cc_usage_widget"
        shadow_pkg.mkdir(parents=True)
        (shadow_pkg / "__init__.py").write_text("", encoding="utf-8")
        (shadow_pkg / "bswap_cli.py").write_text(
            "raise SystemExit('SHADOW_CWD_HIJACK')\n", encoding="utf-8"
        )

        # Both `bswap` and `belkins` execute cleanly from the shadow cwd and match
        cli_env = {
            "HOME": str(home),
            "PATH": "/usr/bin:/bin",
            "CC_USAGE_WIDGET_NO_REVEAL": "1",
        }
        r_bswap = subprocess.run(
            [str(bswap_bin), "version", "--json"],
            cwd=str(shadow_dir),
            env=cli_env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        r_belkins = subprocess.run(
            [str(belkins_bin), "version", "--json"],
            cwd=str(shadow_dir),
            env=cli_env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert r_bswap.returncode == 0, (r_bswap.stdout, r_bswap.stderr)
        assert r_belkins.returncode == 0, (r_belkins.stdout, r_belkins.stderr)
        assert r_bswap.stdout == r_belkins.stdout
        ver_data = json.loads(r_bswap.stdout)
        assert ver_data["brand"] == contracts.APP_BRAND
        assert ver_data["version"] == contracts.WIDGET_VERSION


# ---------------------------------------------------------------------------
# 2. install.sh: claude-swap venv rumps auto-repair & Python < 3.12 guard
# ---------------------------------------------------------------------------


def test_install_sh_repairs_cswap_venv_missing_rumps_and_honors_uv_tool_dir() -> None:
    if sys.platform != "darwin":
        return
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        home = root / "home"
        home.mkdir()
        here = _copy_widget_for_install(home / ".claude" / "cc-usage-widget")

        # Non-default UV_TOOL_DIR with claude-swap venv initially missing rumps
        custom_tools = root / "custom-uv-tools"
        cswap_site = root / "cswap_site"
        cswap_py = custom_tools / "claude-swap" / "bin" / "python"
        _make_stub_python(cswap_py, cswap_site, with_rumps=False)
        # Mask any real rumps/AppKit from host sys.executable so first probe fails
        (cswap_site / "rumps.py").write_text('raise ImportError("rumps absent")\n', encoding="utf-8")

        uv_log = root / "uv.log"
        fakebin = root / "fakebin"
        _write_exec(
            fakebin / "uv",
            "#!/bin/sh\n"
            f'echo "$*" >> "{uv_log}"\n'
            'if [ "${1:-}" = "tool" ] && [ "${2:-}" = "dir" ]; then\n'
            f'  printf "%s\\n" "{custom_tools}"\n'
            "  exit 0\n"
            "fi\n"
            'if [ "${1:-}" = "pip" ] && [ "${2:-}" = "install" ]; then\n'
            f'  printf "" > "{cswap_site}/rumps.py"\n'
            f'  printf "" > "{cswap_site}/AppKit.py"\n'
            "  exit 0\n"
            "fi\n"
            "exit 1\n",
        )

        env = {
            "HOME": str(home),
            "PATH": f"{fakebin}:/usr/bin:/bin:/usr/sbin:/sbin",
            "CC_USAGE_WIDGET_NO_REVEAL": "1",
        }
        proc = subprocess.run(
            ["/bin/bash", str(here / "install.sh")],
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert proc.returncode == 0, (proc.returncode, proc.stdout, proc.stderr)
        assert "repaired claude-swap's venv with rumps" in proc.stdout, proc.stdout
        assert not (here / ".venv").exists(), "should adopt repaired cswap venv, not create local .venv"
        assert str(cswap_py) in (here / "run.sh").read_text(encoding="utf-8")
        uv_calls = uv_log.read_text(encoding="utf-8")
        assert "tool dir" in uv_calls and "pip install --quiet --python" in uv_calls, uv_calls


def test_install_sh_rejects_python_under_312_in_cswap_venv() -> None:
    if sys.platform != "darwin":
        return
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        home = root / "home"
        home.mkdir()
        here = _copy_widget_for_install(home / ".claude" / "cc-usage-widget")

        custom_tools = root / "tools"
        cswap_py = custom_tools / "claude-swap" / "bin" / "python"
        _make_stub_python(cswap_py, root / "cswap_site", with_rumps=True, fake_version=(3, 9))

        local_venv = root / "good_venv"
        _make_stub_python(local_venv / "bin" / "python", root / "good_site", with_rumps=True)

        fakebin = root / "fakebin"
        _write_exec(
            fakebin / "uv",
            "#!/bin/sh\n"
            'if [ "${1:-}" = "tool" ] && [ "${2:-}" = "dir" ]; then\n'
            f'  printf "%s\\n" "{custom_tools}"\n'
            "  exit 0\n"
            "fi\n"
            "exit 1\n",
        )
        env = {
            "HOME": str(home),
            "PATH": f"{fakebin}:/usr/bin:/bin:/usr/sbin:/sbin",
            "CC_WIDGET_VENV": str(local_venv),
            "CC_USAGE_WIDGET_NO_REVEAL": "1",
        }
        proc = subprocess.run(
            ["/bin/bash", str(here / "install.sh")],
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert proc.returncode == 0, (proc.returncode, proc.stdout, proc.stderr)
        assert "Python < 3.12" in proc.stdout, proc.stdout
        run_src = (here / "run.sh").read_text(encoding="utf-8")
        assert str(local_venv / "bin" / "python") in run_src
        assert str(cswap_py) not in run_src


# ---------------------------------------------------------------------------
# 3. install.sh: PATH warning & macOS TCC folder warning
# ---------------------------------------------------------------------------


def test_install_sh_path_notice_and_tcc_folder_warning() -> None:
    if sys.platform != "darwin":
        return
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        home = root / "home"
        home.mkdir()
        venv = root / "venv"
        _make_stub_python(venv / "bin" / "python", root / "stub_site", with_rumps=True)
        fakebin = root / "fakebin"
        _write_exec(fakebin / "launchctl", _FAKE_LAUNCHCTL)

        # Case A: Desktop TCC path + ~/.local/bin missing from PATH -> both warnings shown
        desktop_here = _copy_widget_for_install(home / "Desktop" / "usagebar")
        env_a = {
            "HOME": str(home),
            "PATH": f"{fakebin}:/usr/bin:/bin:/usr/sbin:/sbin",
            "CC_WIDGET_VENV": str(venv),
            "CC_USAGE_WIDGET_NO_REVEAL": "1",
        }
        proc_a = subprocess.run(
            ["/bin/bash", str(desktop_here / "install.sh"), "--launch-agent"],
            env=env_a,
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert proc_a.returncode == 0, (proc_a.stdout, proc_a.stderr)
        assert "TCC-protected folder" in proc_a.stdout, proc_a.stdout
        assert "not on your PATH" in proc_a.stdout, proc_a.stdout
        assert 'export PATH="$HOME/.local/bin:$PATH"' in proc_a.stdout, proc_a.stdout

        # Case B: ~/.claude/cc-usage-widget + ~/.local/bin on PATH -> neither warning shown
        clean_here = _copy_widget_for_install(home / ".claude" / "cc-usage-widget")
        env_b = {
            "HOME": str(home),
            "PATH": f"{home / '.local' / 'bin'}:{fakebin}:/usr/bin:/bin:/usr/sbin:/sbin",
            "CC_WIDGET_VENV": str(venv),
            "CC_USAGE_WIDGET_NO_REVEAL": "1",
        }
        proc_b = subprocess.run(
            ["/bin/bash", str(clean_here / "install.sh"), "--launch-agent"],
            env=env_b,
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert proc_b.returncode == 0, (proc_b.stdout, proc_b.stderr)
        assert "TCC-protected folder" not in proc_b.stdout, proc_b.stdout
        assert "not on your PATH" not in proc_b.stdout, proc_b.stdout


# ---------------------------------------------------------------------------
# 4. uninstall.sh: default cache cleanup vs --purge-data & $HOME launcher match
# ---------------------------------------------------------------------------


def test_uninstall_sh_default_preserves_data_and_purge_data_removes_all() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        home = root / "home"
        here = home / ".claude" / "cc-usage-widget"
        here.mkdir(parents=True)
        shutil.copy2(REPO_ROOT / "uninstall.sh", here / "uninstall.sh")
        (here / "uninstall.sh").chmod(0o755)

        fakebin = root / "fakebin"
        lc_log = root / "launchctl.log"
        _write_exec(fakebin / "launchctl", _FAKE_LAUNCHCTL)

        # Populate LaunchAgent plist + $HOME-form bswap launcher + belkins launcher
        plist = home / "Library" / "LaunchAgents" / "com.cc-usage-widget.plist"
        plist.parent.mkdir(parents=True)
        plist.write_text("<plist/>", encoding="utf-8")

        bswap_bin = home / ".local" / "bin" / "bswap"
        belkins_bin = home / ".local" / "bin" / "belkins"
        _write_exec(
            bswap_bin,
            "#!/usr/bin/env bash\n"
            'exec python3 -c "import sys; sys.path.insert(0, \'$HOME/.claude/cc-usage-widget\')" "$@"\n',
        )
        _write_exec(belkins_bin, '#!/usr/bin/env bash\nexec "$HOME/.local/bin/bswap" "$@"\n')

        # Caches, helpers, shims, temp orphans (MUST be deleted by default)
        cache_files = [
            "scan_state.json",
            "scan_state_dedup.json",
            "codex_scan_state.json",
            "codex_scan_state_quota.json",
            "codex_quota_snapshots.json",
            "rollups.json",
            "settings.json",
            ".codex_accounts.json.lock",
            "run.sh",
            ".bswap_last_switch.json",
            ".widget_wake.json",
            "attribution.json",
            "worktree_sizes.json",
            "room.json",
            "audit_state.json",
            "notify_state.json",
            "dashboard.html",
            "belkins_shop.json",
            "antigravity_snapshot.json",
            "antigravity_statusline.json",
            "update_check.json",
            "belkins_claude_relogin.command",
            ".update_check.json.abc123.tmp.json",
            "scan_state.json.tmp.99999",
            "belkins_shop.tmp",
        ]
        for rel in cache_files:
            (here / rel).write_text("{}", encoding="utf-8")
        (here / ".venv" / "bin").mkdir(parents=True)
        (here / "logs").mkdir(parents=True)
        (here / "logs" / "widget.log").write_text("log\n", encoding="utf-8")
        (here / "shims").mkdir(parents=True)
        (here / "shims" / "claude").write_text("#!/bin/sh\n", encoding="utf-8")

        # User credentials, history, backups (MUST be preserved by default)
        preserved_files = [
            "notify.json",
            "gemini_api_key.json",
            "codex_accounts.json",
            "history.sqlite",
            "history.sqlite-wal",
            "history.sqlite-shm",
            "codex-accounts/acct-1/auth.json",
            "backup-state-20261130-120000/rollups.json",
        ]
        for rel in preserved_files:
            p = here / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("KEEP", encoding="utf-8")

        env = {
            "HOME": str(home),
            "PATH": f"{fakebin}:/usr/bin:/bin:/usr/sbin:/sbin",
            "FAKE_LAUNCHCTL_LOG": str(lc_log),
        }

        # 1. Default uninstall
        proc = subprocess.run(
            ["/bin/bash", str(here / "uninstall.sh")],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert "Belkins Usage Panel" in proc.stdout, proc.stdout
        assert "--purge-data" in proc.stdout, proc.stdout
        assert "bootout" in lc_log.read_text(encoding="utf-8")
        assert not plist.exists()
        assert not bswap_bin.exists(), "$HOME-form bswap launcher should be removed"
        assert not belkins_bin.exists(), "belkins launcher should be removed with bswap"
        for rel in cache_files:
            assert not (here / rel).exists(), f"cache/helper survived default uninstall: {rel}"
        for d in (".venv", "logs", "shims"):
            assert not (here / d).exists(), f"dir survived default uninstall: {d}"
        for rel in preserved_files:
            assert (here / rel).exists(), f"user data unexpectedly removed without --purge-data: {rel}"

        # 2. Unrelated launcher belonging to another install must NOT be removed
        _write_exec(bswap_bin, "#!/usr/bin/env bash\nWIDGET_DIR='/some/other/install'\n")
        _write_exec(belkins_bin, '#!/usr/bin/env bash\nexec "$HOME/.local/bin/bswap" "$@"\n')

        # 3. --purge-data removes preserved credentials, history & backups
        proc_purge = subprocess.run(
            ["/bin/bash", str(here / "uninstall.sh"), "--purge-data"],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert proc_purge.returncode == 0, (proc_purge.stdout, proc_purge.stderr)
        assert "--purge-data" in proc_purge.stdout
        for rel in preserved_files:
            assert not (here / rel).exists(), f"user data survived --purge-data: {rel}"
        assert not (here / "codex-accounts").exists()
        assert not (here / "backup-state-20261130-120000").exists()
        assert bswap_bin.exists() and belkins_bin.exists(), "other install's launchers must stay untouched"

        # 4. --help exits 0; unknown flag exits 2
        h_proc = subprocess.run(["/bin/bash", str(here / "uninstall.sh"), "--help"], capture_output=True, text=True)
        assert h_proc.returncode == 0 and "--purge-data" in h_proc.stdout
        bad_proc = subprocess.run(["/bin/bash", str(here / "uninstall.sh"), "--nope"], capture_output=True, text=True)
        assert bad_proc.returncode == 2


# ---------------------------------------------------------------------------
# 5. package.sh version, --dry-run leak guard, hygiene parity, updater tmp sweep
# ---------------------------------------------------------------------------


def test_package_sh_default_version_and_dry_run_leak_guard() -> None:
    # Default version matches contracts.WIDGET_VERSION (not hardcoded 1.0.0)
    proc = subprocess.run(
        ["/bin/bash", str(REPO_ROOT / "package.sh"), "--dry-run"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    expected_zip = f"dist/cc-usage-widget-{contracts.WIDGET_VERSION}.zip"
    assert expected_zip in proc.stderr, proc.stderr

    # Explicit CLI version still overrides default
    proc_custom = subprocess.run(
        ["/bin/bash", str(REPO_ROOT / "package.sh"), "--dry-run", "9.9.9"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc_custom.returncode == 0, (proc_custom.stdout, proc_custom.stderr)
    assert "dist/cc-usage-widget-9.9.9.zip" in proc_custom.stderr, proc_custom.stderr

    # Negative control: --dry-run MUST fail if a runtime state/secret file enters FILES
    with tempfile.TemporaryDirectory() as tmp:
        tree = Path(tmp) / "pkg_tree"
        shutil.copytree(
            REPO_ROOT / "cc_usage_widget",
            tree / "cc_usage_widget",
            ignore=shutil.ignore_patterns("__pycache__"),
        )
        shutil.copytree(
            REPO_ROOT / "tests",
            tree / "tests",
            ignore=shutil.ignore_patterns("__pycache__"),
        )
        for top in (
            "SPEC.md",
            "SPEC-CODEX.md",
            "README.md",
            "CHANGELOG.md",
            "CONTRIBUTING.md",
            "LICENSE",
            "install.sh",
            "uninstall.sh",
            "package.sh",
        ):
            src = REPO_ROOT / top
            if src.exists():
                shutil.copy2(src, tree / top)

        for leaked_name in (
            ".widget_wake.json",
            "gemini_api_key.json",
            "belkins_claude_relogin.command",
            "shims/claude",
            "codex-accounts/acct-1/auth.json",
        ):
            leaked_file = tree / leaked_name
            leaked_file.parent.mkdir(parents=True, exist_ok=True)
            leaked_file.write_text("SYNTHETIC", encoding="utf-8")

            pkg_copy = (REPO_ROOT / "package.sh").read_text(encoding="utf-8")
            poisoned = pkg_copy.replace(
                "  package.sh\n)",
                f"  package.sh\n  {leaked_name}\n)",
            )
            assert poisoned != pkg_copy
            (tree / "package.sh").write_text(poisoned, encoding="utf-8")
            (tree / "package.sh").chmod(0o755)

            res = subprocess.run(
                ["/bin/bash", str(tree / "package.sh"), "--dry-run"],
                cwd=str(tree),
                capture_output=True,
                text=True,
                timeout=60,
            )
            assert res.returncode != 0, f"--dry-run failed to catch leak: {leaked_name}"
            assert "PRIVATE RUNTIME STATE LEAKED" in res.stderr, (leaked_name, res.stderr)


def test_repo_hygiene_parity_across_contracts_gitignore_and_package_sh() -> None:
    """Every runtime state, credential, helper, and temp filename in contracts.py
    and the package writers must be covered by `.gitignore` and `package.sh`."""
    pkg_text = (REPO_ROOT / "package.sh").read_text(encoding="utf-8")
    m = re.search(r"^LEAK_GUARD_REGEX='([^']+)'$", pkg_text, re.MULTILINE)
    assert m, "package.sh missing LEAK_GUARD_REGEX"
    leak_re = re.compile(m.group(1))

    contract_runtime_paths = [
        contracts.SETTINGS_PATH.name,
        contracts.SCAN_STATE_PATH.name,
        contracts.ROLLUPS_PATH.name,
        contracts.AUDIT_STATE_PATH.name,
        contracts.HISTORY_DB_PATH.name,
        contracts.CODEX_SCAN_STATE_PATH.name,
        contracts.CODEX_ACCOUNTS_DIR.name + "/acct-1/auth.json",
        contracts.CODEX_ACCOUNTS_REGISTRY_PATH.name,
        contracts.CODEX_QUOTA_SNAPSHOTS_PATH.name,
        contracts.ANTIGRAVITY_SNAPSHOT_PATH.name,
        contracts.ANTIGRAVITY_STATUSLINE_PATH.name,
        contracts.GEMINI_API_KEY_PATH.name,
        contracts.UPDATE_CHECK_PATH.name,
    ]
    extra_runtime_paths = [
        "settings.local.json",
        "scan_state_dedup.json",
        "codex_scan_state_quota.json",
        "widget.lock",
        ".codex_accounts.json.lock",
        "run.sh",
        "logs/widget.log",
        "shims/claude",
        "belkins_shop.json",
        ".bswap_last_switch.json",
        ".widget_wake.json",
        "attribution.json",
        "worktree_sizes.json",
        "room.json",
        "notify.json",
        "notify_state.json",
        "dashboard.html",
        "history.sqlite-wal",
        "history.sqlite-shm",
        "history.sqlite.corrupt",
        "backup-state-20261130-120000/rollups.json",
        "belkins_claude_relogin.command",
        "custom_login.command",
        ".update_check.json.abc123.tmp.json",
        "scan_state.json.tmp.99999",
        "belkins_shop.tmp",
    ]
    all_runtime = contract_runtime_paths + extra_runtime_paths

    # 1. package.sh LEAK_GUARD_REGEX must match every single one
    missed_pkg = [p for p in all_runtime if not leak_re.search(p)]
    assert not missed_pkg, f"package.sh leak guard missed: {missed_pkg}"

    # 2. `.gitignore` must ignore every single one (checked via git check-ignore)
    if shutil.which("git") and (REPO_ROOT / ".git").exists():
        chk = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "check-ignore", "--no-index", "--stdin"],
            input="\n".join(all_runtime) + "\n",
            capture_output=True,
            text=True,
            timeout=15,
        )
        ignored = set(chk.stdout.splitlines())
        missed_git = [p for p in all_runtime if p not in ignored]
        assert not missed_git, f".gitignore missed runtime paths: {missed_git}"


def test_updater_temp_prefix_matches_orphan_sweep_and_sweeps_cleanly() -> None:
    """`updater.py` uses `.update_check.json.*.tmp.json` so `_sweep_tmp_orphans()`
    actually matches and removes crashed update-cache temp files."""
    updater_src = (REPO_ROOT / "cc_usage_widget" / "updater.py").read_text(encoding="utf-8")
    assert 'prefix=".update_check.json."' in updater_src

    sample = ".update_check.json.abc123.tmp.json"
    assert main_mod._TMP_ORPHAN_RE.match(sample), f"_TMP_ORPHAN_RE missed {sample}"

    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        orphan = home / sample
        orphan.write_text("{}", encoding="utf-8")
        two_days_ago = time.time() - (2 * 86_400)
        os.utime(orphan, (two_days_ago, two_days_ago))

        real_cache = home / "update_check.json"
        assert updater._atomic_write_cache(real_cache, {"checked_at": time.time(), "ok": True})
        assert stat.S_IMODE(real_cache.stat().st_mode) == 0o600
        os.utime(real_cache, (two_days_ago, two_days_ago))

        main_mod._sweep_tmp_orphans(home=home)
        assert not orphan.exists(), "aged updater temp orphan was not swept"
        assert real_cache.exists(), "real update_check.json must never be swept"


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
    total = len(tests)
    print(f"\n{total - len(failures)} passed, {len(failures)} failed, out of {total}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
