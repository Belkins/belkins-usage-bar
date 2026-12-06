"""Standalone test suite for Belkins Usage Panel CLI branding, update flow & claude-swap v1.3.0 CLI fixes.

Covers:
  - `sanitize_cswap_output`: strips ANSI/plain upstream `claude-swap` update notices,
    rebrands `claude-swap` -> `Belkins Usage Panel` & `cswap` -> `bswap`, preserves
    `--json` untouched, and preserves emails (`foo-cswap@bar.com`), URLs, and
    `.claude-swap-backup` paths
  - `prompt_interactive` path for `bswap add`, `bswap login`, `bswap remove`: strips
    leaked upstream stderr update banner while keeping stdin/stdout live & unblocked
  - `_maybe_print_update_notice`: prints Belkins Usage Panel banner on `bswap status` /
    `bswap add` with `BELKINS_MOCK_UPDATE_VERSION=1.5.0` (and fresh cache), stays silent
    on `--json`, `update`/`upgrade`/`help`, `BELKINS_UPDATE_CHECK=0`, and offline
    `CC_USAGE_WIDGET_NO_REVEAL=1`
  - First-class `bswap version` / `--version` / `-V` (text + `--json`, with & without runtime)
  - Friendly typo suggestions (`bswap upgrage` -> exit 2 + suggests `bswap upgrade` / `bswap update`)
  - Unified `_cmd_update` / `bswap upgrade`: pulls repo, upgrades runtime engine (`uv` / `pipx`),
    verifies/repairs `rumps` in uv venv, clears update cache, restarts LaunchAgent (all mocked)
  - `claude-swap v1.3.0` CLI fixes: dynamic `bswap threshold 42` floor (`lo=40.0`, weekly stays
    `50.0`) and 0-byte / overlaid `settings.local.json` across policy, strategy, and doctor
  - Bare `python3 -W error` subprocess compatibility (zero ResourceWarnings, zero real I/O)

Run directly::

    CC_USAGE_WIDGET_NO_REVEAL=1 python3 -W error tests/test_bswap_brand_update.py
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
import time
import traceback
import types
from pathlib import Path
from types import SimpleNamespace
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")

from cc_usage_widget import accounts as accounts_mod  # noqa: E402
from cc_usage_widget import bswap_cli  # noqa: E402
from cc_usage_widget import contracts  # noqa: E402
from cc_usage_widget import fleet as fleet_mod  # noqa: E402
from cc_usage_widget import updater  # noqa: E402
from cc_usage_widget.contracts import VENDOR_CLAUDE, AccountRow  # noqa: E402

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
SECRET_CANARY = "SECRET_TOKEN_CANARY_BRAND_CLI_88412"


def _plain(text: str) -> str:
    return ANSI_RE.sub("", text)


def _write_executable(path: Path, body: str) -> Path:
    path.write_text(body, encoding="utf-8")
    os.chmod(path, 0o755)
    return path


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
def _isolated_brand_cli(root: Path, *, cswap_version: str | None = "1.3.0"):
    widget_dir = root / "widget"
    widget_dir.mkdir(parents=True, exist_ok=True)
    backup_dir = root / "backup"
    backup_dir.mkdir(parents=True, exist_ok=True)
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
    orig_sessions_env = os.environ.get("CC_USAGE_WIDGET_SESSIONS_DIR")
    orig_upd_path = os.environ.get("CC_USAGE_WIDGET_UPDATE_CHECK")

    try:
        bswap_cli.WIDGET_DIR = widget_dir
        bswap_cli.SHIMS_DIR = widget_dir / "shims"
        bswap_cli._backup_dir = lambda: backup_dir  # type: ignore[assignment]
        bswap_cli._claude_config_path = lambda _s=None: claude_cfg  # type: ignore[assignment]
        bswap_cli._installed_claude_swap_version = lambda: cswap_version  # type: ignore[assignment]
        os.environ["CC_USAGE_WIDGET_SESSIONS_DIR"] = str(sessions_dir)
        os.environ.pop("CC_USAGE_WIDGET_UPDATE_CHECK", None)
        yield SimpleNamespace(
            root=root,
            widget_dir=widget_dir,
            backup_dir=backup_dir,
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
        if orig_sessions_env is None:
            os.environ.pop("CC_USAGE_WIDGET_SESSIONS_DIR", None)
        else:
            os.environ["CC_USAGE_WIDGET_SESSIONS_DIR"] = orig_sessions_env
        if orig_upd_path is None:
            os.environ.pop("CC_USAGE_WIDGET_UPDATE_CHECK", None)
        else:
            os.environ["CC_USAGE_WIDGET_UPDATE_CHECK"] = orig_upd_path


# ---------------------------------------------------------------------------
# 1. sanitize_cswap_output
# ---------------------------------------------------------------------------


def test_sanitize_cswap_output_strips_banner_rebrands_safely_and_preserves_json() -> None:
    """Upstream update banners are stripped, cswap/claude-swap safely rebranded, JSON & emails/paths intact."""
    # ANSI-muted upstream notice (exact format from claude_swap/cli.py:2144)
    leaked_only = (
        "\n\x1b[2mA newer version of claude-swap is available (1.3.0). "
        "You are using 1.2.0. Run `cswap upgrade` to update.\x1b[0m\n"
    )
    assert bswap_cli.sanitize_cswap_output(leaked_only) == ""

    # Variants: uv tool, pipx, and legacy Belkins Swap (bswap) wording
    for variant in (
        "A newer version of claude-swap is available (1.3.0). You are using 1.2.0. Run `uv tool upgrade claude-swap` to update.\n",
        "A newer version of claude-swap is available (1.3.0). You are using 1.2.0. Run `pipx upgrade claude-swap` to update.\n",
        "A newer version of Belkins Swap (bswap) is available (1.3.0). You are using 1.2.0. Run `bswap upgrade` for upgrade instructions.\n",
    ):
        assert bswap_cli.sanitize_cswap_output(f"\n{variant}") == "", variant

    # Genuine output alongside banner: banner & separator removed, real text kept & safely rebranded
    mixed = (
        "Account foo-cswap@bar.com (user@cswap.io) backed up under ~/.claude-swap-backup/sequence.json\n"
        "Docs: https://github.com/org/claude-swap/issues  bin: /usr/local/bin/cswap\n"
        "Welcome to claude-swap! Run `cswap status` or `cswap login 2` next.\n"
        "\n"
        "\x1b[2mA newer version of claude-swap is available (1.3.0). "
        "You are using 1.2.0. Run `cswap upgrade` to update.\x1b[0m\n"
    )
    cleaned = bswap_cli.sanitize_cswap_output(mixed)
    assert "A newer version" not in cleaned, cleaned
    assert "cswap upgrade" not in cleaned, cleaned
    assert "Belkins Usage Panel!" in cleaned, cleaned
    assert "`bswap status`" in cleaned and "`bswap login 2`" in cleaned, cleaned
    # Email, URL, and backup path must remain 100% untouched!
    assert "foo-cswap@bar.com" in cleaned, cleaned
    assert "user@cswap.io" in cleaned, cleaned
    assert "~/.claude-swap-backup/sequence.json" in cleaned, cleaned
    assert "https://github.com/org/claude-swap/issues" in cleaned, cleaned
    assert "/usr/local/bin/cswap" in cleaned, cleaned

    # Own Belkins Usage Panel notice must NOT be stripped by upstream regex
    own_notice = (
        "A newer version of Belkins Usage Panel is available (v1.5.0). "
        "You are using v1.4.0. Run `bswap update` to update.\n"
    )
    assert bswap_cli.sanitize_cswap_output(own_notice) == own_notice

    # JSON output must pass through byte-for-byte untouched!
    raw_json = json.dumps(
        {
            "tool": "claude-swap",
            "cli": "cswap",
            "note": "A newer version of claude-swap is available (1.3.0). Run `cswap upgrade` to update.",
            "email": "foo-cswap@bar.com",
        }
    )
    assert bswap_cli.sanitize_cswap_output(raw_json, is_json=True) == raw_json


# ---------------------------------------------------------------------------
# 2. prompt_interactive path (`bswap add`, `bswap login`, `bswap remove`)
# ---------------------------------------------------------------------------


def test_prompt_interactive_add_and_login_strip_upstream_banner_without_blocking_stdio() -> None:
    """`bswap add` & `bswap login` inherit stdin/stdout while daemon thread strips leaked stderr banner."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        fake_cswap = _write_executable(
            root / "fake_cswap.py",
            f"#!{sys.executable}\n"
            "import sys\n"
            "cmd = sys.argv[1:]\n"
            "print('PROMPT_OK:' + ' '.join(cmd), flush=True)\n"
            "sys.stderr.write('Note: run cswap status for foo-cswap@bar.com (~/.claude-swap-backup/settings.json)\\n')\n"
            "sys.stderr.write('\\n\\x1b[2mA newer version of claude-swap is available (1.3.0). "
            "You are using 1.2.0. Run `cswap upgrade` to update.\\x1b[0m\\n')\n"
            "sys.stderr.flush()\n",
        )

        orig_find = bswap_cli._find_cswap
        orig_popen = subprocess.Popen
        popen_kwargs_seen: list[dict[str, Any]] = []

        def _spy_popen(cmd, **kw):
            popen_kwargs_seen.append(dict(kw))
            return orig_popen(cmd, **kw)

        try:
            bswap_cli._find_cswap = lambda: fake_cswap  # type: ignore[assignment]
            subprocess.Popen = _spy_popen  # type: ignore[assignment]

            with _isolated_brand_cli(root):
                with _env_patch({"BELKINS_MOCK_UPDATE_VERSION": None, "CC_USAGE_WIDGET_NO_REVEAL": "1"}):
                    for argv in (["add"], ["login", "2", "--browser"], ["remove", "3"]):
                        err_buf = io.StringIO()
                        with contextlib.redirect_stderr(err_buf):
                            rc = bswap_cli.main(argv)
                        assert rc == 0, (argv, rc)
                        err_txt = _plain(err_buf.getvalue())
                        assert "A newer version of claude-swap" not in err_txt, (argv, err_txt)
                        assert "cswap upgrade" not in err_txt, (argv, err_txt)
                        assert "bswap status" in err_txt, (argv, err_txt)
                        assert "foo-cswap@bar.com" in err_txt, (argv, err_txt)
                        assert "~/.claude-swap-backup/settings.json" in err_txt, (argv, err_txt)

            assert len(popen_kwargs_seen) == 3
            for kw in popen_kwargs_seen:
                assert kw.get("stdin") is None, kw
                assert kw.get("stdout") is None, kw
                assert kw.get("stderr") == subprocess.PIPE, kw
        finally:
            bswap_cli._find_cswap = orig_find
            subprocess.Popen = orig_popen


def test_non_interactive_json_passthrough_and_stderr_sanitization() -> None:
    """`bswap list --json` keeps JSON stdout verbatim while stripping upstream stderr banner."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        fake_cswap = _write_executable(
            root / "fake_cswap_json.py",
            f"#!{sys.executable}\n"
            "import json, sys\n"
            "print(json.dumps({'tool': 'claude-swap', 'cmd': 'cswap', 'ok': True}))\n"
            "sys.stderr.write('\\nA newer version of claude-swap is available (1.3.0). "
            "You are using 1.2.0. Run `cswap upgrade` to update.\\n')\n",
        )
        orig_find = bswap_cli._find_cswap
        try:
            bswap_cli._find_cswap = lambda: fake_cswap  # type: ignore[assignment]
            with _isolated_brand_cli(root):
                with _env_patch({"BELKINS_MOCK_UPDATE_VERSION": "1.5.0", "CC_USAGE_WIDGET_NO_REVEAL": "1"}):
                    out_buf = io.StringIO()
                    err_buf = io.StringIO()
                    with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
                        rc = bswap_cli.main(["list", "--json"])
                    assert rc == 0
                    parsed = json.loads(out_buf.getvalue())
                    assert parsed == {"tool": "claude-swap", "cmd": "cswap", "ok": True}, parsed
                    assert err_buf.getvalue() == "", repr(err_buf.getvalue())
        finally:
            bswap_cli._find_cswap = orig_find


# ---------------------------------------------------------------------------
# 3. Belkins Usage Panel CLI update notice (`_maybe_print_update_notice`)
# ---------------------------------------------------------------------------


def test_maybe_print_update_notice_mock_cache_and_skip_rules() -> None:
    """Update notice prints on normal commands, respects mock/cache/disable, stays silent on --json/update/help."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        fake_cswap = _write_executable(
            root / "fake_cswap_banner.py",
            f"#!{sys.executable}\n"
            "import json, sys\n"
            "if '--json' in sys.argv:\n"
            "    print(json.dumps({'status': 'ok'}))\n"
            "else:\n"
            "    print('Active slot #1')\n"
            "sys.stderr.write('\\nA newer version of claude-swap is available (1.3.0). "
            "You are using 1.2.0. Run `cswap upgrade` to update.\\n')\n",
        )
        orig_find = bswap_cli._find_cswap
        orig_load_radar = bswap_cli._load_live_reset_radar
        orig_load_agy = bswap_cli._load_antigravity_snapshot
        try:
            bswap_cli._find_cswap = lambda: fake_cswap  # type: ignore[assignment]
            bswap_cli._load_live_reset_radar = lambda **_kw: (_ for _ in ()).throw(RuntimeError("skip"))  # type: ignore[assignment]
            bswap_cli._load_antigravity_snapshot = lambda **_kw: None  # type: ignore[assignment]

            with _isolated_brand_cli(root) as env:
                accounts_mod.create_account_source = lambda *_a, **_kw: SimpleNamespace(  # type: ignore[assignment]
                    refresh=lambda **_k: None,
                    rows=lambda: (),
                    recent_events=lambda: (),
                    autoswitch_threshold=lambda: None,
                )
                expected_notice = (
                    f"A newer version of Belkins Usage Panel is available (v1.5.0). "
                    f"You are using v{contracts.WIDGET_VERSION}. Run `bswap update` to update."
                )

                # 1. BELKINS_MOCK_UPDATE_VERSION=1.5.0 on `bswap status` -> prints Belkins banner, strips upstream!
                with _env_patch({"BELKINS_MOCK_UPDATE_VERSION": "1.5.0", "CC_USAGE_WIDGET_NO_REVEAL": "1"}):
                    out_s, err_s = io.StringIO(), io.StringIO()
                    with contextlib.redirect_stdout(out_s), contextlib.redirect_stderr(err_s):
                        rc = bswap_cli.main(["status"])
                    assert rc == 0
                    err_plain = _plain(err_s.getvalue())
                    assert expected_notice in err_plain, err_plain
                    assert "claude-swap is available" not in err_plain, err_plain

                    # 2. `bswap add` strips upstream banner AND prints Belkins Usage Panel notice!
                    err_add = io.StringIO()
                    with contextlib.redirect_stderr(err_add):
                        rc_add = bswap_cli.main(["add"])
                    assert rc_add == 0
                    err_add_plain = _plain(err_add.getvalue())
                    assert expected_notice in err_add_plain, err_add_plain
                    assert "claude-swap is available" not in err_add_plain, err_add_plain

                    # 3. Silent on `--json`, `update --help`, `upgrade --help`, `help`, `--help`, `version --json`
                    for quiet_args in (
                        ["status", "--json"],
                        ["version", "--json"],
                        ["update", "--help"],
                        ["upgrade", "--help"],
                        ["help"],
                        ["--help"],
                    ):
                        q_out, q_err = io.StringIO(), io.StringIO()
                        with contextlib.redirect_stdout(q_out), contextlib.redirect_stderr(q_err):
                            bswap_cli.main(quiet_args)
                        assert _plain(q_err.getvalue()).strip() == "", (quiet_args, q_err.getvalue())

                    # 4. Direct call skips `update`, `upgrade`, `self-update`, `tui`, `watch`, `run`, `purge`, `--json`
                    for skip_args in (
                        ["update"],
                        ["upgrade"],
                        ["self-update"],
                        ["tui"],
                        ["watch"],
                        ["run", "1"],
                        ["purge"],
                        ["list", "--json"],
                        ["-h"],
                    ):
                        s_err = io.StringIO()
                        with contextlib.redirect_stderr(s_err):
                            bswap_cli._maybe_print_update_notice(skip_args)
                        assert s_err.getvalue() == "", (skip_args, s_err.getvalue())

                # 5. Offline guard (`CC_USAGE_WIDGET_NO_REVEAL=1`, no mock, no cache) -> silent
                with _env_patch({"BELKINS_MOCK_UPDATE_VERSION": None, "CC_USAGE_WIDGET_NO_REVEAL": "1"}):
                    err_off = io.StringIO()
                    with contextlib.redirect_stderr(err_off):
                        bswap_cli._maybe_print_update_notice(["status"])
                    assert err_off.getvalue() == "", err_off.getvalue()

                # 6. Fresh cache file triggers notice unless BELKINS_UPDATE_CHECK=0
                cache_file = env.widget_dir / "update_check.json"
                # A cached release that is NEWER than this build, whatever this build is: the
                # literal 1.6.0 that stood here stopped being newer the day the panel became
                # 1.6.0, and the notice this test expects was rightly not printed.
                major, minor, _patch = (int(part) for part in contracts.WIDGET_VERSION.split("."))
                newer = f"{major}.{minor + 1}.0"
                cache_file.write_text(
                    json.dumps(
                        {
                            "schema_version": 1,
                            "checked_at": time.time(),
                            "ok": True,
                            "latest_version": newer,
                            "release_url": f"https://github.com/Belkins/belkins-usage-bar/releases/tag/v{newer}",
                            "release_name": f"Belkins Usage Panel v{newer}",
                            "engine_latest_version": None,
                        }
                    ),
                    encoding="utf-8",
                )
                with _env_patch(
                    {
                        "BELKINS_MOCK_UPDATE_VERSION": None,
                        "BELKINS_UPDATE_CHECK": None,
                        "CC_USAGE_WIDGET_NO_REVEAL": "1",
                    }
                ):
                    err_cached = io.StringIO()
                    with contextlib.redirect_stderr(err_cached):
                        bswap_cli._maybe_print_update_notice(["status"])
                    assert f"v{newer}" in _plain(err_cached.getvalue()), err_cached.getvalue()

                with _env_patch(
                    {
                        "BELKINS_MOCK_UPDATE_VERSION": None,
                        "BELKINS_UPDATE_CHECK": "0",
                        "CC_USAGE_WIDGET_NO_REVEAL": "1",
                    }
                ):
                    err_dis = io.StringIO()
                    with contextlib.redirect_stderr(err_dis):
                        bswap_cli._maybe_print_update_notice(["status"])
                    assert err_dis.getvalue() == "", err_dis.getvalue()
        finally:
            bswap_cli._find_cswap = orig_find
            bswap_cli._load_live_reset_radar = orig_load_radar
            bswap_cli._load_antigravity_snapshot = orig_load_agy


# ---------------------------------------------------------------------------
# 4. First-class `bswap version` / `--version` / `-V`
# ---------------------------------------------------------------------------


def test_bswap_version_text_and_json_with_and_without_runtime() -> None:
    """`bswap version`, `--version`, and `-V` print Belkins Usage Panel version (text & --json)."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        orig_run_cswap = bswap_cli._run_cswap
        try:
            # Must NEVER fall through to raw `cswap --version`!
            bswap_cli._run_cswap = lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("must not call _run_cswap"))  # type: ignore[assignment]

            # A. With runtime v1.3.0
            with _isolated_brand_cli(root, cswap_version="1.3.0"):
                with _env_patch({"BELKINS_MOCK_UPDATE_VERSION": None, "CC_USAGE_WIDGET_NO_REVEAL": "1"}):
                    for flag in ("version", "--version", "-V"):
                        out_buf = io.StringIO()
                        with contextlib.redirect_stdout(out_buf):
                            rc = bswap_cli.main([flag])
                        assert rc == 0
                        assert out_buf.getvalue().strip() == (
                            f"Belkins Usage Panel v{contracts.WIDGET_VERSION} (runtime v1.3.0)"
                        ), (flag, out_buf.getvalue())

                        j_out, j_err = io.StringIO(), io.StringIO()
                        with contextlib.redirect_stdout(j_out), contextlib.redirect_stderr(j_err):
                            rc_j = bswap_cli.main([flag, "--json"])
                        assert rc_j == 0
                        payload = json.loads(j_out.getvalue())
                        assert payload == {
                            "brand": "Belkins Usage Panel",
                            "version": contracts.WIDGET_VERSION,
                            "runtime_version": "1.3.0",
                        }, payload
                        assert j_err.getvalue() == ""

            # B. Without runtime (`claude_swap` absent)
            with _isolated_brand_cli(root, cswap_version=None):
                with _env_patch({"BELKINS_MOCK_UPDATE_VERSION": None, "CC_USAGE_WIDGET_NO_REVEAL": "1"}):
                    out_no = io.StringIO()
                    with contextlib.redirect_stdout(out_no):
                        rc_no = bswap_cli.main(["version"])
                    assert rc_no == 0
                    assert out_no.getvalue().strip() == f"Belkins Usage Panel v{contracts.WIDGET_VERSION}"
                    assert "runtime" not in out_no.getvalue()

                    j_no = io.StringIO()
                    with contextlib.redirect_stdout(j_no):
                        rc_jno = bswap_cli.main(["--version", "--json"])
                    assert rc_jno == 0
                    assert json.loads(j_no.getvalue()) == {
                        "brand": "Belkins Usage Panel",
                        "version": contracts.WIDGET_VERSION,
                        "runtime_version": None,
                    }
        finally:
            bswap_cli._run_cswap = orig_run_cswap


# ---------------------------------------------------------------------------
# 5. Friendly typo suggestions
# ---------------------------------------------------------------------------


def test_friendly_typo_suggestions_and_passthrough_boundaries() -> None:
    """Typos like `bswap upgrage` exit 2 with close suggestions; valid commands & flags pass through."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        cswap_calls: list[list[str]] = []
        orig_run_cswap = bswap_cli._run_cswap
        try:
            bswap_cli._run_cswap = lambda args, **_kw: (cswap_calls.append(list(args)), 0)[1]  # type: ignore[assignment]
            with _isolated_brand_cli(root):
                with _env_patch({"BELKINS_MOCK_UPDATE_VERSION": "1.5.0", "CC_USAGE_WIDGET_NO_REVEAL": "1"}):
                    # 1. `bswap upgrage` -> exit 2 + suggests `bswap upgrade` or `bswap update`
                    err1 = io.StringIO()
                    with contextlib.redirect_stderr(err1):
                        rc1 = bswap_cli.main(["upgrage"])
                    assert rc1 == 2, rc1
                    txt1 = _plain(err1.getvalue())
                    assert "Unknown command 'upgrage'" in txt1, txt1
                    assert "`bswap upgrade`" in txt1 and "`bswap update`" in txt1, txt1
                    assert "A newer version" not in txt1, txt1
                    assert cswap_calls == []

                    # 2. Other typos
                    for typo, expected_cmd in (
                        ("staus", "status"),
                        ("logni", "login"),
                        ("versoin", "version"),
                        ("doctr", "doctor"),
                    ):
                        err_t = io.StringIO()
                        with contextlib.redirect_stderr(err_t):
                            rc_t = bswap_cli.main([typo])
                        assert rc_t == 2, (typo, rc_t)
                        assert f"`bswap {expected_cmd}`" in _plain(err_t.getvalue()), (typo, err_t.getvalue())

                    # 3. Valid `cswap` commands (`list`, `login`, `config`) and `-` flags pass through cleanly
                    for ok_args in (["list"], ["login", "2"], ["--list"]):
                        err_ok = io.StringIO()
                        with contextlib.redirect_stderr(err_ok):
                            rc_ok = bswap_cli.main(ok_args)
                        assert rc_ok == 0, ok_args
                    assert cswap_calls == [["list"], ["login", "2"], ["--list"]], cswap_calls
        finally:
            bswap_cli._run_cswap = orig_run_cswap


# ---------------------------------------------------------------------------
# 6. Unified `_cmd_update` / `bswap upgrade` (runtime upgrade + cache clear)
# ---------------------------------------------------------------------------


def test_cmd_update_runtime_engine_upgrade_rumps_check_and_cache_clear() -> None:
    """`bswap update` / `upgrade` upgrades panel + uv/pipx runtime, checks rumps, clears update cache."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with _isolated_brand_cli(root, cswap_version="1.2.0") as env:
            # Pretend widget_dir is a git repo with an existing update_check.json cache
            (env.widget_dir / ".git").mkdir(parents=True, exist_ok=True)
            cache_file = env.widget_dir / "update_check.json"
            fake_uv_py = root / "uv" / "tools" / "claude-swap" / "bin" / "python"
            fake_uv_py.parent.mkdir(parents=True, exist_ok=True)
            fake_uv_py.write_text("#!/bin/sh\n", encoding="utf-8")
            fake_cswap_bin = fake_uv_py.parent / "cswap"
            fake_cswap_bin.write_text("#!/bin/sh\n", encoding="utf-8")

            sub_calls: list[list[str]] = []
            spawn_calls: list[list[str]] = []

            def _fake_subprocess_run(cmd, **_kw):
                cmd_list = [str(c) for c in cmd]
                sub_calls.append(cmd_list)
                if "remote" in cmd_list:
                    return SimpleNamespace(returncode=0, stdout="origin\n", stderr="")
                if "rev-parse" in cmd_list:
                    return SimpleNamespace(returncode=0, stdout="deadbee\n", stderr="")
                return SimpleNamespace(returncode=0, stdout="", stderr="")

            runtime_disk_ver = ["1.3.0"]
            rumps_check_rcs = [0]

            def _fake_spawn_run(cmd, **_kw):
                cmd_list = [str(c) for c in cmd]
                spawn_calls.append(cmd_list)
                if cmd_list[:3] == ["uv", "tool", "upgrade"]:
                    return SimpleNamespace(
                        returncode=0,
                        stdout="Updated claude-swap v1.2.0 -> v1.3.0\n",
                        stderr="",
                    )
                if cmd_list[:2] == ["pipx", "upgrade"]:
                    return SimpleNamespace(returncode=0, stdout="upgraded claude-swap 1.2.0 -> 1.3.0\n", stderr="")
                if len(cmd_list) >= 3 and "importlib.metadata" in cmd_list[2]:
                    return SimpleNamespace(returncode=0, stdout=f"{runtime_disk_ver[0]}\n", stderr="")
                if len(cmd_list) >= 3 and "import rumps" in cmd_list[2]:
                    rc = rumps_check_rcs.pop(0) if rumps_check_rcs else 0
                    return SimpleNamespace(returncode=rc, stdout="", stderr="")
                if cmd_list[:3] == ["uv", "pip", "install"]:
                    return SimpleNamespace(returncode=0, stdout="", stderr="")
                return SimpleNamespace(returncode=0, stdout="", stderr="")

            orig_sub_run = subprocess.run
            orig_spawn_run = bswap_cli.spawn_run
            orig_which = bswap_cli.shutil.which
            orig_find = bswap_cli._find_cswap
            orig_uv_py = bswap_cli._uv_tool_python

            try:
                subprocess.run = _fake_subprocess_run  # type: ignore[assignment]
                bswap_cli.spawn_run = _fake_spawn_run  # type: ignore[assignment]
                bswap_cli.shutil.which = lambda name: f"/fake/bin/{name}" if name in {"git", "uv"} else None  # type: ignore[assignment]
                bswap_cli._find_cswap = lambda: fake_cswap_bin  # type: ignore[assignment]
                bswap_cli._uv_tool_python = lambda: fake_uv_py  # type: ignore[assignment]

                # Case A: Full `bswap update` upgrades runtime 1.2.0 -> 1.3.0, checks rumps, clears cache!
                cache_file.write_text(json.dumps({"checked_at": time.time(), "ok": True, "latest_version": "1.5.0"}), encoding="utf-8")
                buf_a = io.StringIO()
                with contextlib.redirect_stdout(buf_a):
                    rc_a = bswap_cli.main(["update"])
                out_a = _plain(buf_a.getvalue())
                assert rc_a == 0, out_a
                assert not cache_file.exists(), "update_check.json must be cleared by updater.clear_update_cache()"
                assert "Updating Belkins Usage Panel" in out_a, out_a
                assert "Belkins Usage Bar" not in out_a, out_a
                assert "Runtime engine upgraded: v1.2.0 -> v1.3.0" in out_a, out_a
                assert "Verified menu-bar runtime dependencies (rumps)" in out_a, out_a
                assert "Belkins Usage Panel updated & live in your macOS menu bar!" in out_a, out_a
                assert any(c[:4] == ["uv", "tool", "upgrade", "claude-swap"] for c in spawn_calls), spawn_calls
                assert any(c[0] == "launchctl" and "com.cc-usage-widget" in c[-1] for c in sub_calls), sub_calls

                # Case B: Already up to date (1.3.0 -> 1.3.0) via `bswap upgrade` alias
                spawn_calls.clear()
                bswap_cli._installed_claude_swap_version = lambda: "1.3.0"  # type: ignore[assignment]
                runtime_disk_ver[0] = "1.3.0"
                rumps_check_rcs[:] = [0]
                buf_b = io.StringIO()
                with contextlib.redirect_stdout(buf_b):
                    rc_b = bswap_cli.main(["upgrade"])
                out_b = _plain(buf_b.getvalue())
                assert rc_b == 0, out_b
                assert "Runtime engine already up to date (v1.3.0)" in out_b, out_b

                # Case C: `rumps` missing after uv upgrade -> auto-restored via `uv pip install`
                spawn_calls.clear()
                rumps_check_rcs[:] = [1, 0]
                buf_c = io.StringIO()
                with contextlib.redirect_stdout(buf_c):
                    rc_c = bswap_cli.main(["update"])
                out_c = _plain(buf_c.getvalue())
                assert rc_c == 0, out_c
                assert "Restored menu-bar runtime dependency (rumps)" in out_c, out_c
                assert any(c[:3] == ["uv", "pip", "install"] and "rumps" in c for c in spawn_calls), spawn_calls

                # Case D: `--no-runtime` skips engine upgrade while still clearing cache
                spawn_calls.clear()
                cache_file.write_text(json.dumps({"checked_at": time.time()}), encoding="utf-8")
                buf_d = io.StringIO()
                with contextlib.redirect_stdout(buf_d):
                    rc_d = bswap_cli.main(["update", "--no-runtime"])
                out_d = _plain(buf_d.getvalue())
                assert rc_d == 0, out_d
                assert not cache_file.exists()
                assert spawn_calls == [], spawn_calls
                assert "Skipped runtime engine upgrade" in out_d, out_d

                # Case E: `pipx` detection
                spawn_calls.clear()
                fake_pipx_bin = root / "pipx" / "venvs" / "claude-swap" / "bin" / "cswap"
                fake_pipx_bin.parent.mkdir(parents=True, exist_ok=True)
                fake_pipx_bin.write_text("#!/bin/sh\n", encoding="utf-8")
                bswap_cli.shutil.which = lambda name: f"/fake/bin/{name}" if name in {"git", "pipx"} else None  # type: ignore[assignment]
                bswap_cli._find_cswap = lambda: fake_pipx_bin  # type: ignore[assignment]
                bswap_cli._uv_tool_python = lambda: None  # type: ignore[assignment]
                bswap_cli._installed_claude_swap_version = lambda: "1.2.0"  # type: ignore[assignment]
                buf_e = io.StringIO()
                with contextlib.redirect_stdout(buf_e):
                    rc_e = bswap_cli.main(["update"])
                assert rc_e == 0
                assert any(c == ["pipx", "upgrade", "claude-swap"] for c in spawn_calls), spawn_calls
            finally:
                subprocess.run = orig_sub_run
                bswap_cli.spawn_run = orig_spawn_run
                bswap_cli.shutil.which = orig_which
                bswap_cli._find_cswap = orig_find
                bswap_cli._uv_tool_python = orig_uv_py


# ---------------------------------------------------------------------------
# 7. claude-swap v1.3.0 CLI fixes: threshold floor & settings.local.json overlay
# ---------------------------------------------------------------------------


def test_threshold_floor_v130_and_help_documentation() -> None:
    """`bswap threshold 42` prints `42%` on v1.3.0 (`lo=40.0`) while weekly floor stays `50.0`."""
    written: list[tuple[str, float]] = []

    class _FakeThresholdSource:
        last_error: str | None = None

        def autoswitch_threshold(self) -> float:
            return 42.0

        def autoswitch_weekly_threshold(self) -> float | None:
            return 88.0

        def autoswitch_model(self) -> str:
            return "all"

        def set_autoswitch_threshold(self, pct: float) -> bool:
            written.append(("5h", pct))
            return True

        def set_autoswitch_weekly_threshold(self, pct: float) -> bool:
            written.append(("7d", pct))
            return True

        def refresh(self, *, force: bool = False) -> None:
            _ = force

        def rows(self) -> tuple[AccountRow, ...]:
            return ()

        def recent_events(self) -> tuple[str, ...]:
            return ()

    orig_cswap_settings = sys.modules.get("claude_swap.settings")
    cswap_pkg = sys.modules.get("claude_swap")
    had_pkg_settings = cswap_pkg is not None and hasattr(cswap_pkg, "settings")
    orig_pkg_settings = getattr(cswap_pkg, "settings", None) if cswap_pkg is not None else None

    fake_settings = types.ModuleType("claude_swap.settings")
    fake_settings.SETTING_SPECS = {  # type: ignore[attr-defined]
        "autoswitch.threshold": SimpleNamespace(lo=40.0, hi=99.0),
        "autoswitch.weeklyThreshold": SimpleNamespace(lo=50.0, hi=99.0),
    }

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with _isolated_brand_cli(root):
            accounts_mod.create_account_source = lambda *_a, **_kw: _FakeThresholdSource()  # type: ignore[assignment]
            sys.modules["claude_swap.settings"] = fake_settings
            if cswap_pkg is not None:
                setattr(cswap_pkg, "settings", fake_settings)
            try:
                # 1. `bswap threshold 42` prints `42%`, NOT `50%`!
                buf1 = io.StringIO()
                with contextlib.redirect_stdout(buf1):
                    rc1 = bswap_cli.main(["threshold", "42"])
                out1 = _plain(buf1.getvalue())
                assert rc1 == 0, out1
                assert "42%" in out1 and "50%" not in out1, out1
                assert written[-1] == ("5h", 42.0)

                # 2. `bswap threshold 42 45` keeps 5h=42% and floors weekly at 50%!
                buf2 = io.StringIO()
                with contextlib.redirect_stdout(buf2):
                    rc2 = bswap_cli.main(["threshold", "42", "45"])
                out2 = _plain(buf2.getvalue())
                assert rc2 == 0, out2
                assert "42%" in out2 and "50%" in out2, out2

                # 3. Usage error reflects 40..99 for 5h and 50..99 for weekly
                err_bad = io.StringIO()
                with contextlib.redirect_stderr(err_bad):
                    rc_bad = bswap_cli.main(["threshold", "nope"])
                assert rc_bad == 2
                assert "<40..99>" in _plain(err_bad.getvalue()) and "weekly_50..99" in _plain(err_bad.getvalue())

                # 4. `bswap help` documents update/upgrade, version, login, and dynamic [40..99] floor
                buf_h = io.StringIO()
                with contextlib.redirect_stdout(buf_h):
                    rc_h = bswap_cli.main(["help"])
                out_h = _plain(buf_h.getvalue())
                assert rc_h == 0
                assert "Belkins Usage Bar" not in out_h, out_h
                assert "bswap update" in out_h and "bswap upgrade" in out_h, out_h
                assert "bswap version [--json]" in out_h, out_h
                assert "bswap login [slot]" in out_h, out_h
                assert "bswap threshold [40..99]" in out_h, out_h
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


def test_settings_local_json_overlay_and_zero_byte_file_handling() -> None:
    """0-byte and populated `settings.local.json` overlay works across policy, strategy, and doctor."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with _isolated_brand_cli(root, cswap_version="1.3.0") as env:
            base_path = env.backup_dir / "settings.json"
            local_path = env.backup_dir / "settings.local.json"

            base_orig = {
                "schemaVersion": 1,
                "autoswitch": {
                    "enabled": True,
                    "threshold": 85.0,
                    "weeklyThreshold": 96.0,
                    "intervalSeconds": 60.0,
                    "cooldownSeconds": 600.0,
                    "hysteresisPct": 5.0,
                    "model": "all",
                    "strategy": "best",
                },
                "usage": {"headerProbe": False, "fableProbe": False},
            }
            base_path.write_text(json.dumps(base_orig), encoding="utf-8")
            # Touch a 0-byte empty settings.local.json (#494 opt-in)
            local_path.write_text("", encoding="utf-8")

            # 1. `_read_autoswitch_policy` handles 0-byte settings.local.json with zero parse errors
            summary, warnings = bswap_cli._read_autoswitch_policy(env.backup_dir)
            assert not any("corrupt" in w or "unreadable" in w for w in warnings), warnings
            assert summary["path"] == str(local_path), summary
            assert summary["weeklyThreshold"] == 96.0, summary
            assert summary["model"] == "all", summary

            # 2. `_ensure_optimal_autoswitch_policy` writes ONLY to settings.local.json, leaving settings.json intact!
            changed = bswap_cli._ensure_optimal_autoswitch_policy(env.backup_dir)
            assert changed is True
            assert json.loads(base_path.read_text(encoding="utf-8")) == base_orig, "base settings.json must not be modified"
            local_saved = json.loads(local_path.read_text(encoding="utf-8"))
            assert local_saved["autoswitch"]["weeklyThreshold"] == 88.0, local_saved
            assert local_saved["autoswitch"]["cooldownSeconds"] == 120.0, local_saved
            assert local_saved["autoswitch"]["intervalSeconds"] == 30.0, local_saved
            assert local_saved["autoswitch"]["hysteresisPct"] == 10.0, local_saved
            # Second call is idempotent because effective merged policy is already optimal!
            assert bswap_cli._ensure_optimal_autoswitch_policy(env.backup_dir) is False

            # 3. `_write_strategy_to_settings` writes to settings.local.json (including when 0-byte)
            local_path.write_text("", encoding="utf-8")
            assert bswap_cli._write_strategy_to_settings(env.backup_dir, "weekly-first") is True
            assert json.loads(base_path.read_text(encoding="utf-8"))["autoswitch"]["strategy"] == "best"
            assert json.loads(local_path.read_text(encoding="utf-8"))["autoswitch"]["strategy"] == "weekly-first"

            # `_cmd_strategy([])` fallback reads `weekly-first` from settings.local.json overlay!
            orig_reader = getattr(accounts_mod, "read_autoswitch_strategy", None)
            had_reader = hasattr(accounts_mod, "read_autoswitch_strategy")
            try:
                if had_reader:
                    delattr(accounts_mod, "read_autoswitch_strategy")
                accounts_mod.create_account_source = lambda *_a, **_kw: SimpleNamespace(  # type: ignore[assignment]
                    autoswitch_strategy=lambda: "best"
                )
                buf_s = io.StringIO()
                with contextlib.redirect_stdout(buf_s):
                    assert bswap_cli.main(["strategy"]) == 0
                assert "weekly-first" in _plain(buf_s.getvalue()), buf_s.getvalue()
            finally:
                if had_reader:
                    setattr(accounts_mod, "read_autoswitch_strategy", orig_reader)

            # 4. `_collect_doctor_v12_diagnostics` reads usage.headerProbe/fableProbe from settings.local.json overlay
            local_data = json.loads(local_path.read_text(encoding="utf-8"))
            local_data["usage"] = {"headerProbe": True, "fableProbe": True}
            local_path.write_text(json.dumps(local_data), encoding="utf-8")
            diag = bswap_cli._collect_doctor_v12_diagnostics(env.backup_dir, [], {}, {"strategy": "weekly-first"})
            assert diag["header_probe_on"] is True and diag["fable_probe_on"] is True, diag


# ---------------------------------------------------------------------------
# 8. Bare `python3 -W error` subprocess (zero ResourceWarnings, zero claude_swap)
# ---------------------------------------------------------------------------


def test_bare_python3_w_error_branding_update_and_interactive_filter() -> None:
    """End-to-end bare `python3 -W error` check with `claude_swap`/`rumps` masked."""
    repo_root = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        fake_cswap = _write_executable(
            root / "fake_cswap.py",
            f"#!{sys.executable}\n"
            "import sys\n"
            "print('LOGIN_FLOW_OK')\n"
            "sys.stderr.write('\\n\\x1b[2mA newer version of claude-swap is available (1.3.0). "
            "You are using 1.2.0. Run `cswap upgrade` to update.\\x1b[0m\\n')\n",
        )
        backup_dir = root / "backup"
        backup_dir.mkdir(parents=True, exist_ok=True)
        widget_dir = root / "widget"
        widget_dir.mkdir(parents=True, exist_ok=True)
        (backup_dir / "settings.json").write_text(
            json.dumps({"autoswitch": {"weeklyThreshold": 96.0}}), encoding="utf-8"
        )
        (backup_dir / "settings.local.json").write_text("", encoding="utf-8")

        script = f"""
import contextlib, io, json, os, sys
from pathlib import Path
sys.path.insert(0, {str(repo_root)!r})
sys.modules["claude_swap"] = None
sys.modules["rumps"] = None
from cc_usage_widget import bswap_cli, contracts

bswap_cli.WIDGET_DIR = Path({str(widget_dir)!r})
bswap_cli._backup_dir = lambda: Path({str(backup_dir)!r})
bswap_cli._find_cswap = lambda: Path({str(fake_cswap)!r})

# 1. Version without runtime
v_out = io.StringIO()
with contextlib.redirect_stdout(v_out):
    assert bswap_cli.main(["version"]) == 0
assert v_out.getvalue().strip() == f"Belkins Usage Panel v{{contracts.WIDGET_VERSION}}"

vj_out = io.StringIO()
with contextlib.redirect_stdout(vj_out):
    assert bswap_cli.main(["--version", "--json"]) == 0
assert json.loads(vj_out.getvalue())["runtime_version"] is None

# 2. Typo suggestion
t_err = io.StringIO()
with contextlib.redirect_stderr(t_err):
    assert bswap_cli.main(["upgrage"]) == 2
assert "`bswap upgrade`" in t_err.getvalue() and "`bswap update`" in t_err.getvalue()

# 3. Interactive `bswap login` strips leaked upstream banner + emits Belkins mock notice (zero ResourceWarning!)
os.environ["BELKINS_MOCK_UPDATE_VERSION"] = "1.5.0"
l_err = io.StringIO()
with contextlib.redirect_stderr(l_err):
    assert bswap_cli.main(["login"]) == 0
assert "claude-swap is available" not in l_err.getvalue()
assert "Belkins Usage Panel is available (v1.5.0)" in l_err.getvalue()
assert {SECRET_CANARY!r} not in l_err.getvalue()

# 4. 0-byte settings.local.json healed cleanly in bare python3
assert bswap_cli._ensure_optimal_autoswitch_policy(Path({str(backup_dir)!r})) is True
assert json.loads((Path({str(backup_dir)!r}) / "settings.local.json").read_text())["autoswitch"]["weeklyThreshold"] == 88.0
print("BARE_PYTHON3_BRAND_W_ERROR_OK")
"""
        env = dict(os.environ)
        env["CC_USAGE_WIDGET_NO_REVEAL"] = "1"
        env["HOME"] = str(root / "fake_home")
        (root / "fake_home").mkdir(parents=True, exist_ok=True)
        env["CANARY_SECRET_UNUSED"] = SECRET_CANARY
        proc = subprocess.run(
            ["python3", "-W", "error", "-c", script],
            capture_output=True,
            text=True,
            env=env,
            timeout=20,
        )
        assert proc.returncode == 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
        assert "BARE_PYTHON3_BRAND_W_ERROR_OK" in proc.stdout, proc.stdout
        assert SECRET_CANARY not in proc.stdout and SECRET_CANARY not in proc.stderr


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
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
