"""Standalone test suite for `bswap agy` (Antigravity & Gemini Models CLI) & `bswap status` integration.

Covers:
  - `bswap agy`, `bswap antigravity`, `bswap gemini` aliases + `status`/`models` subcommands
  - Default Gemini-only table vs `--all` (including Partner models: Claude Opus/Sonnet 5.5)
  - `--plan <auto|free|pro|ultra|enterprise>` override + invalid flag exit code 2
  - `--live` / `--refresh` bypassing cached snapshot
  - `--json`: valid JSON via `antigravity.snapshot_to_dict`, round-trip via `snapshot_from_dict`,
    zero ANSI escape sequences, zero banner, zero secret keys/emails/placeholders
  - `bswap agy key [status|set|clear]` (`--stdin` + interactive `getpass`, rejecting positional
    CLI key arg, verifying `0o600` file permissions, and blunt canary check that the API key
    NEVER appears in stdout/stderr!)
  - `bswap agy hook` printing `antigravity.statusline_hook_snippet()` for `~/.gemini/antigravity-cli/settings.json`
  - `bswap status` 1-line Antigravity & Gemini summary (text mode only; skipped when disabled;
    pure JSON preserved for `bswap status --json`)
  - `bswap help` documentation of `agy` and `priority`
  - Bare `python3` subprocess compatibility with `claude_swap` and `rumps` masked

Run directly::

    CC_USAGE_WIDGET_NO_REVEAL=1 python3 tests/test_antigravity_cli.py
"""

from __future__ import annotations

import contextlib
import datetime as dt
import getpass
import io
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path
from types import SimpleNamespace
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")

from cc_usage_widget import accounts as accounts_mod  # noqa: E402
from cc_usage_widget import antigravity as agy_mod  # noqa: E402
from cc_usage_widget import bswap_cli  # noqa: E402

ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
API_KEY_CANARY = "AIzaSyAGY_CLI_CANARY_KEY_74192_NEVER_ECHO"
EMAIL_CANARY = "secret.agy.user@belkins-private.example"


def _plain(text: str) -> str:
    return ANSI_RE.sub("", text)


def _sample_snapshot(
    *,
    probe_mode: str = "live_api",
    plan_tier: str = "pro",
    health_status: str = "operational",
    health_headline: str = "Vertex Gemini API operational",
    with_buckets: bool = True,
    now: float | None = None,
) -> agy_mod.AntigravitySnapshot:
    now_ts = dt.datetime.now().timestamp() if now is None else float(now)
    buckets = (
        (
            agy_mod.AntigravityQuotaBucket(
                bucket_id="gemini-weekly",
                label="Gemini 7d",
                remaining_fraction=0.72,
                used_pct=28.0,
                remaining_amount=None,
                resets_at_epoch=now_ts + 4 * 3600,
                reset_label="16:00",
                disabled=False,
            ),
        )
        if with_buckets
        else ()
    )
    service_health = agy_mod.AntigravityServiceHealth(
        status=health_status,
        active_incidents=0 if health_status == "operational" else 1,
        headline=health_headline,
        checked_at=now_ts,
    )
    live_models = (
        {
            "gemini-4-neon": {"display_name": "Gemini 4 Neon", "input_token_limit": 1_048_576, "output_token_limit": 65_536},
            "gemini-4-carbon": {"display_name": "Gemini 4 Carbon", "input_token_limit": 1_048_576, "output_token_limit": 65_536},
            "gemini-4-hydrogen": {"display_name": "Gemini 4 Hydrogen", "input_token_limit": 1_048_576, "output_token_limit": 65_536},
        }
        if probe_mode in {"live_api", "live_api+cli"}
        else None
    )
    models = agy_mod.resolve_model_matrix(
        plan_tier=plan_tier,
        live_api_models=live_models,
        cli_models=("gemini-4-neon", "claude-opus-5-5") if probe_mode == "live_api+cli" else None,
        quota_buckets=buckets,
        service_health=service_health,
        api_key_configured=(probe_mode in {"live_api", "live_api+cli"}),
        api_http_status=200 if probe_mode in {"live_api", "live_api+cli"} else None,
        now=now_ts,
    )
    return agy_mod.AntigravitySnapshot(
        generated_at=now_ts,
        probe_mode=probe_mode,
        plan_tier=plan_tier,
        api_key_configured=(probe_mode in {"live_api", "live_api+cli"}),
        api_http_status=200 if probe_mode in {"live_api", "live_api+cli"} else None,
        api_latency_ms=42.5 if probe_mode in {"live_api", "live_api+cli"} else None,
        api_error="",
        service_health=service_health,
        activity=agy_mod.AntigravityLocalActivity(
            app_installed=True,
            app_version="2.35.2",
            ide_installed=True,
            ide_version="2.5.5",
            cli_installed=(probe_mode == "live_api+cli"),
            cli_version="1.0.4" if probe_mode == "live_api+cli" else "",
            total_conversations=442,
            running_conversations=4,
            active_24h=124,
            active_7d=251,
            configured_model="Gemini 4 Neon",
            model_provider="google",
            use_g1_credits=True,
            plugin_count=10,
        ),
        quota_buckets=buckets,
        models=models,
        notes=("Catalog mode: set GEMINI_API_KEY or install agy CLI for live probes",)
        if probe_mode == "local_catalog"
        else (),
    )


@contextlib.contextmanager
def _isolated_agy_cli(root: Path):
    widget_dir = root / "widget"
    widget_dir.mkdir(parents=True, exist_ok=True)
    backup_dir = root / "backup"
    backup_dir.mkdir(parents=True, exist_ok=True)

    orig_widget_dir = bswap_cli.WIDGET_DIR
    orig_backup_dir = bswap_cli._backup_dir
    orig_key_env = os.environ.get("CC_USAGE_WIDGET_GEMINI_API_KEY_PATH")
    orig_snap_env = os.environ.get("CC_USAGE_WIDGET_ANTIGRAVITY_SNAPSHOT")
    orig_sl_env = os.environ.get("CC_USAGE_WIDGET_ANTIGRAVITY_STATUSLINE")
    orig_gem_key = os.environ.get("GEMINI_API_KEY")
    orig_goog_key = os.environ.get("GOOGLE_API_KEY")

    key_path = widget_dir / "gemini_api_key.json"
    snap_path = widget_dir / "antigravity_snapshot.json"
    sl_path = widget_dir / "antigravity_statusline.json"

    try:
        bswap_cli.WIDGET_DIR = widget_dir
        bswap_cli._backup_dir = lambda: backup_dir  # type: ignore[assignment]
        os.environ["CC_USAGE_WIDGET_GEMINI_API_KEY_PATH"] = str(key_path)
        os.environ["CC_USAGE_WIDGET_ANTIGRAVITY_SNAPSHOT"] = str(snap_path)
        os.environ["CC_USAGE_WIDGET_ANTIGRAVITY_STATUSLINE"] = str(sl_path)
        os.environ.pop("GEMINI_API_KEY", None)
        os.environ.pop("GOOGLE_API_KEY", None)
        yield SimpleNamespace(
            root=root,
            widget_dir=widget_dir,
            backup_dir=backup_dir,
            key_path=key_path,
            snap_path=snap_path,
            sl_path=sl_path,
        )
    finally:
        bswap_cli.WIDGET_DIR = orig_widget_dir
        bswap_cli._backup_dir = orig_backup_dir
        for var, orig in (
            ("CC_USAGE_WIDGET_GEMINI_API_KEY_PATH", orig_key_env),
            ("CC_USAGE_WIDGET_ANTIGRAVITY_SNAPSHOT", orig_snap_env),
            ("CC_USAGE_WIDGET_ANTIGRAVITY_STATUSLINE", orig_sl_env),
            ("GEMINI_API_KEY", orig_gem_key),
            ("GOOGLE_API_KEY", orig_goog_key),
        ):
            if orig is None:
                os.environ.pop(var, None)
            else:
                os.environ[var] = orig


def test_bswap_agy_aliases_text_table_and_all_partner_filter() -> None:
    """`bswap agy`, `antigravity`, `gemini` render header, models table, quota buckets & `--all` partner toggle."""
    snap = _sample_snapshot(probe_mode="live_api", plan_tier="pro", with_buckets=True)
    orig_loader = bswap_cli._load_antigravity_snapshot
    orig_banner = bswap_cli._print_banner
    calls: list[dict[str, Any]] = []

    def _stub_loader(*, plan=None, live=False, respect_disabled=False, probe_gcp=True):
        calls.append({"plan": plan, "live": live, "respect_disabled": respect_disabled, "probe_gcp": probe_gcp})
        return snap

    try:
        bswap_cli._load_antigravity_snapshot = _stub_loader  # type: ignore[assignment]
        bswap_cli._print_banner = lambda: None  # type: ignore[assignment]
        with tempfile.TemporaryDirectory() as tmp:
            with _isolated_agy_cli(Path(tmp)):
                # Default `bswap agy` hides Partner models and renders header + Gemini table
                for alias in ("agy", "antigravity", "gemini"):
                    buf = io.StringIO()
                    with contextlib.redirect_stdout(buf):
                        rc = bswap_cli.main([alias])
                    out = _plain(buf.getvalue())
                    assert rc == 0, out
                    assert "ANTIGRAVITY & GEMINI MODELS AVAILABILITY" in out, out
                    assert "Plan Tier: Pro" in out, out
                    assert "Live API (200 · 42ms)" in out or "Live API (200 · 43ms)" in out, out
                    assert "App v2.35.2" in out and "IDE v2.5.5" in out, out
                    assert "124 active (24h)" in out and "4 running" in out, out
                    assert "GCP Gemini Health:" in out and "Operational" in out, out
                    assert "Gemini 7d" in out and "28.0% used" in out, out
                    assert "Gemini 4 Neon" in out, out
                    assert "Gemini 4 Hydrogen" in out, out
                    assert "Claude Opus 5.5" not in out, f"Partner model must be hidden without --all ({alias})"
                    assert "--all" in out, out

                # `bswap agy models --all --plan ultra --live` includes Partner models & passes flags through
                calls.clear()
                buf_all = io.StringIO()
                with contextlib.redirect_stdout(buf_all):
                    rc_all = bswap_cli.main(["agy", "models", "--all", "--plan", "ultra", "--live"])
                out_all = _plain(buf_all.getvalue())
                assert rc_all == 0, out_all
                assert "Claude Opus 5.5" in out_all and "Claude Sonnet 5.5" in out_all, out_all
                assert calls == [{"plan": "ultra", "live": True, "respect_disabled": False, "probe_gcp": True}], calls

                # Local catalog mode prints concise setup hint
                snap_cat = _sample_snapshot(probe_mode="local_catalog", plan_tier="auto", with_buckets=False)
                bswap_cli._load_antigravity_snapshot = lambda **_kw: snap_cat  # type: ignore[assignment]
                buf_cat = io.StringIO()
                with contextlib.redirect_stdout(buf_cat):
                    rc_cat = bswap_cli.main(["agy", "status"])
                out_cat = _plain(buf_cat.getvalue())
                assert rc_cat == 0, out_cat
                assert "Local Catalog" in out_cat, out_cat
                assert "bswap agy key set" in out_cat and "bswap agy hook" in out_cat, out_cat
    finally:
        bswap_cli._load_antigravity_snapshot = orig_loader  # type: ignore[assignment]
        bswap_cli._print_banner = orig_banner  # type: ignore[assignment]


def test_bswap_agy_json_output_clean_ansi_free_and_secret_free() -> None:
    """`bswap agy --json` emits pure valid JSON via `snapshot_to_dict`, zero ANSI/secrets/emails."""
    snap = _sample_snapshot(probe_mode="live_api+cli", plan_tier="enterprise", with_buckets=True)
    orig_loader = bswap_cli._load_antigravity_snapshot
    try:
        bswap_cli._load_antigravity_snapshot = lambda **_kw: snap  # type: ignore[assignment]
        with tempfile.TemporaryDirectory() as tmp:
            with _isolated_agy_cli(Path(tmp)):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = bswap_cli.main(["gemini", "models", "--json", "--all"])
                raw = buf.getvalue()
                assert rc == 0, raw
                assert "\x1b[" not in raw, "JSON output must never contain ANSI escapes"
                assert "BELKINS AI SQUAD" not in raw, "JSON output must not contain banner"

                data = json.loads(raw)
                assert data["probe_mode"] == "live_api+cli"
                assert data["plan_tier"] == "enterprise"
                assert data["activity"]["app_version"] == "2.35.2"
                assert any(m["model_id"] == "gemini-4-neon" and m["status"] == "ready" for m in data["models"])
                assert any(m["model_id"] == "claude-opus-5-5" for m in data["models"])

                # Round-trip contract check
                restored = agy_mod.snapshot_from_dict(data)
                assert restored is not None
                assert restored.probe_mode == snap.probe_mode
                assert len(restored.models) == len(snap.models)

                # Zero secrets, emails, or MODEL_PLACEHOLDER tokens
                for forbidden in (API_KEY_CANARY, EMAIL_CANARY, "MODEL_PLACEHOLDER_", "api_key\""):
                    assert forbidden not in raw, f"Forbidden token {forbidden!r} in --json output!"
                assert "@" not in raw, f"Unexpected email-like token in --json output: {raw}"
    finally:
        bswap_cli._load_antigravity_snapshot = orig_loader  # type: ignore[assignment]


def test_bswap_agy_key_status_set_clear_0600_and_never_leaks_canary() -> None:
    """`bswap agy key status|set|clear` enforces 0o600, rejects CLI arg keys, NEVER echoes canary key."""
    with tempfile.TemporaryDirectory() as tmp:
        with _isolated_agy_cli(Path(tmp)) as env:
            # 1. Initial status: not configured
            buf_s0 = io.StringIO()
            with contextlib.redirect_stdout(buf_s0):
                rc_s0 = bswap_cli.main(["agy", "key", "status"])
            out_s0 = _plain(buf_s0.getvalue())
            assert rc_s0 == 0, out_s0
            assert "Not configured" in out_s0, out_s0

            # 2. Passing key directly as CLI positional arg is rejected (protects shell history)
            buf_pos_out, buf_pos_err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(buf_pos_out), contextlib.redirect_stderr(buf_pos_err):
                rc_pos = bswap_cli.main(["agy", "key", "set", API_KEY_CANARY])
            assert rc_pos == 2
            assert API_KEY_CANARY not in buf_pos_out.getvalue()
            assert API_KEY_CANARY not in buf_pos_err.getvalue()
            assert not env.key_path.exists()

            # 3. `bswap agy key set --stdin` writes atomically with 0o600 and NEVER prints canary
            buf_out, buf_err = io.StringIO(), io.StringIO()
            orig_stdin = sys.stdin
            try:
                sys.stdin = io.StringIO(f"{API_KEY_CANARY}\n")
                with contextlib.redirect_stdout(buf_out), contextlib.redirect_stderr(buf_err):
                    rc_set = bswap_cli.main(["agy", "key", "set", "--stdin"])
            finally:
                sys.stdin = orig_stdin
            assert rc_set == 0, (buf_out.getvalue(), buf_err.getvalue())
            assert env.key_path.is_file()
            assert stat.S_IMODE(env.key_path.stat().st_mode) == 0o600
            stored = json.loads(env.key_path.read_text(encoding="utf-8"))
            assert stored["api_key"] == API_KEY_CANARY
            assert API_KEY_CANARY not in buf_out.getvalue(), "Canary key leaked to stdout on set!"
            assert API_KEY_CANARY not in buf_err.getvalue(), "Canary key leaked to stderr on set!"
            assert "0600" in _plain(buf_out.getvalue())

            # 4. `bswap agy key status` shows Configured (source: file) and NEVER prints canary
            buf_s1 = io.StringIO()
            with contextlib.redirect_stdout(buf_s1):
                rc_s1 = bswap_cli.main(["agy", "key"])
            out_s1 = _plain(buf_s1.getvalue())
            assert rc_s1 == 0, out_s1
            assert "Configured" in out_s1 and "file" in out_s1, out_s1
            assert API_KEY_CANARY not in out_s1, "Canary key leaked on key status!"

            # 5. Interactive `bswap agy key set` via mocked getpass.getpass works and never leaks
            orig_getpass = getpass.getpass
            try:
                getpass.getpass = lambda _prompt="": API_KEY_CANARY  # type: ignore[assignment]
                buf_gp_out, buf_gp_err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(buf_gp_out), contextlib.redirect_stderr(buf_gp_err):
                    rc_gp = bswap_cli.main(["agy", "key", "set"])
            finally:
                getpass.getpass = orig_getpass  # type: ignore[assignment]
            assert rc_gp == 0
            assert API_KEY_CANARY not in buf_gp_out.getvalue()
            assert API_KEY_CANARY not in buf_gp_err.getvalue()
            assert stat.S_IMODE(env.key_path.stat().st_mode) == 0o600

            # 6. `bswap agy key clear` removes file and never leaks
            buf_clr = io.StringIO()
            with contextlib.redirect_stdout(buf_clr):
                rc_clr = bswap_cli.main(["agy", "key", "clear"])
            out_clr = _plain(buf_clr.getvalue())
            assert rc_clr == 0, out_clr
            assert not env.key_path.exists()
            assert API_KEY_CANARY not in out_clr
            assert "Removed" in out_clr, out_clr

            # 7. Empty stdin returns exit 2 cleanly
            orig_stdin = sys.stdin
            try:
                sys.stdin = io.StringIO("   \n")
                buf_e = io.StringIO()
                with contextlib.redirect_stderr(buf_e):
                    rc_empty = bswap_cli.main(["agy", "key", "set", "--stdin"])
            finally:
                sys.stdin = orig_stdin
            assert rc_empty == 2


def test_bswap_agy_hook_and_flag_validation() -> None:
    """`bswap agy hook` outputs the documented settings.json snippet; bad flags exit 2."""
    with tempfile.TemporaryDirectory() as tmp:
        with _isolated_agy_cli(Path(tmp)) as env:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = bswap_cli.main(["agy", "hook"])
            out = _plain(buf.getvalue())
            assert rc == 0, out
            assert "~/.gemini/antigravity-cli/settings.json" in out, out
            assert "statusLine" in out and "--ingest-statusline" in out, out
            assert str(env.sl_path) in out, out

            # `--json` emits exact parseable JSON matching `statusline_hook_snippet()`
            buf_j = io.StringIO()
            with contextlib.redirect_stdout(buf_j):
                rc_j = bswap_cli.main(["agy", "hook", "--json"])
            assert rc_j == 0
            expected = agy_mod.statusline_hook_snippet(target_path=env.sl_path)
            assert buf_j.getvalue().strip() == expected.strip()
            parsed = json.loads(buf_j.getvalue())
            assert parsed["statusLine"]["type"] == "command"
            assert parsed["statusLine"]["enabled"] is True

            # Validation errors
            for bad_argv in (
                ["agy", "--plan", "invalid-tier"],
                ["agy", "--plan"],
                ["agy", "--unknown-flag"],
                ["agy", "key", "bogus"],
            ):
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    rc_b = bswap_cli.main(bad_argv)
                assert rc_b == 2, (bad_argv, rc_b)

            # `--help` returns 0
            buf_h = io.StringIO()
            with contextlib.redirect_stdout(buf_h):
                assert bswap_cli.main(["agy", "--help"]) == 0
            assert "bswap agy" in _plain(buf_h.getvalue())


def test_bswap_status_antigravity_one_line_summary_and_disabled_skip() -> None:
    """`bswap status` appends concise 1-line Antigravity summary in text mode, skips when disabled, keeps --json pure."""
    snap = _sample_snapshot(probe_mode="live_api", plan_tier="pro", with_buckets=True)
    orig_run_cswap = bswap_cli._run_cswap
    orig_load_radar = bswap_cli._load_live_reset_radar
    orig_load_agy = bswap_cli._load_antigravity_snapshot

    def _stub_cswap(args: list[str], *, show_banner: bool = False) -> int:
        _ = show_banner
        if "--json" in args:
            print(json.dumps({"activeAccount": 1}))
        else:
            print("Active account: #1 (vlad)")
        return 0

    try:
        bswap_cli._run_cswap = _stub_cswap  # type: ignore[assignment]
        bswap_cli._load_live_reset_radar = lambda **_kw: (_ for _ in ()).throw(RuntimeError("skip radar"))  # type: ignore[assignment]
        with tempfile.TemporaryDirectory() as tmp:
            with _isolated_agy_cli(Path(tmp)) as env:
                # 1. Text mode includes concise 1-line Antigravity & Gemini summary
                bswap_cli._load_antigravity_snapshot = lambda **_kw: snap  # type: ignore[assignment]
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = bswap_cli.main(["status"])
                out = _plain(buf.getvalue())
                assert rc == 0, out
                agy_lines = [ln for ln in out.splitlines() if "Antigravity / Gemini:" in ln]
                assert len(agy_lines) == 1, out
                assert "Gemini 4" in agy_lines[0] and "App v2.35.2" in agy_lines[0], agy_lines[0]
                assert "GCP ok" in agy_lines[0] and "bswap agy" in agy_lines[0], agy_lines[0]

                # 2. `--json` preserves upstream keys AND enriches cleanly (zero ANSI/secrets)
                buf_j = io.StringIO()
                with contextlib.redirect_stdout(buf_j):
                    rc_j = bswap_cli.main(["status", "--json"])
                assert rc_j == 0
                raw_j = buf_j.getvalue()
                assert "\x1b[" not in raw_j, raw_j
                parsed_j = json.loads(raw_j)
                assert parsed_j["activeAccount"] == 1, parsed_j
                for key in ("codex", "antigravity", "reset_radar", "panel", "policy"):
                    assert key in parsed_j, (key, parsed_j)
                assert parsed_j["antigravity"]["probe_mode"] == "live_api", parsed_j["antigravity"]

                # 3. Disabled via widget settings -> gracefully skipped!
                bswap_cli._load_antigravity_snapshot = orig_load_agy  # type: ignore[assignment]
                (env.widget_dir / "settings.json").write_text(
                    json.dumps({"antigravity_enabled": False}), encoding="utf-8"
                )
                buf_off = io.StringIO()
                with contextlib.redirect_stdout(buf_off):
                    rc_off = bswap_cli.main(["status"])
                out_off = _plain(buf_off.getvalue())
                assert rc_off == 0, out_off
                assert "Antigravity / Gemini:" not in out_off, out_off
    finally:
        bswap_cli._run_cswap = orig_run_cswap  # type: ignore[assignment]
        bswap_cli._load_live_reset_radar = orig_load_radar  # type: ignore[assignment]
        bswap_cli._load_antigravity_snapshot = orig_load_agy  # type: ignore[assignment]


def test_bswap_help_documents_agy_and_priority() -> None:
    """`bswap --help` documents `bswap agy` (with aliases) and `bswap priority`."""
    orig_create = accounts_mod.create_account_source
    try:
        accounts_mod.create_account_source = lambda *_a, **_kw: SimpleNamespace(  # type: ignore[assignment]
            refresh=lambda **_k: None,
            rows=lambda: (),
            recent_events=lambda: (),
            autoswitch_threshold=lambda: None,
        )
        with tempfile.TemporaryDirectory() as tmp:
            with _isolated_agy_cli(Path(tmp)):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = bswap_cli.main(["--help"])
                out = _plain(buf.getvalue())
                assert rc == 0
                assert "bswap agy" in out and "antigravity" in out and "gemini" in out, out
                assert "bswap priority" in out, out
    finally:
        accounts_mod.create_account_source = orig_create  # type: ignore[assignment]


def test_bare_python3_agy_cli_no_claude_swap_and_no_network() -> None:
    """`bswap agy`, `--json`, `key`, and `hook` work cleanly in bare `python3` without `claude_swap`."""
    repo_root = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        widget_dir = root / "widget"
        widget_dir.mkdir(parents=True, exist_ok=True)
        snap = _sample_snapshot(probe_mode="local_catalog", plan_tier="pro", with_buckets=False)
        snap_path = widget_dir / "antigravity_snapshot.json"
        snap_path.write_text(json.dumps(agy_mod.snapshot_to_dict(snap)), encoding="utf-8")
        key_path = widget_dir / "gemini_api_key.json"
        sl_path = widget_dir / "antigravity_statusline.json"

        script = f"""
import contextlib, io, json, os, stat, sys
from pathlib import Path
sys.path.insert(0, {str(repo_root)!r})
sys.modules["claude_swap"] = None
sys.modules["rumps"] = None
os.environ["CC_USAGE_WIDGET_GEMINI_API_KEY_PATH"] = {str(key_path)!r}
os.environ["CC_USAGE_WIDGET_ANTIGRAVITY_SNAPSHOT"] = {str(snap_path)!r}
os.environ["CC_USAGE_WIDGET_ANTIGRAVITY_STATUSLINE"] = {str(sl_path)!r}
from cc_usage_widget import bswap_cli
bswap_cli.WIDGET_DIR = Path({str(widget_dir)!r})

buf_j = io.StringIO()
with contextlib.redirect_stdout(buf_j):
    assert bswap_cli.main(["agy", "--json"]) == 0
data = json.loads(buf_j.getvalue())
assert data["probe_mode"] == "local_catalog"
assert "\\x1b[" not in buf_j.getvalue()

sys.stdin = io.StringIO("{API_KEY_CANARY}\\n")
buf_k = io.StringIO()
with contextlib.redirect_stdout(buf_k):
    assert bswap_cli.main(["agy", "key", "set", "--stdin"]) == 0
assert "{API_KEY_CANARY}" not in buf_k.getvalue()
assert stat.S_IMODE(Path({str(key_path)!r}).stat().st_mode) == 0o600

buf_h = io.StringIO()
with contextlib.redirect_stdout(buf_h):
    assert bswap_cli.main(["agy", "hook", "--json"]) == 0
assert "statusLine" in json.loads(buf_h.getvalue())
print("BARE_PYTHON3_AGY_OK")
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
        assert "BARE_PYTHON3_AGY_OK" in proc.stdout, proc.stdout


def main() -> int:
    tests = [
        test_bswap_agy_aliases_text_table_and_all_partner_filter,
        test_bswap_agy_json_output_clean_ansi_free_and_secret_free,
        test_bswap_agy_key_status_set_clear_0600_and_never_leaks_canary,
        test_bswap_agy_hook_and_flag_validation,
        test_bswap_status_antigravity_one_line_summary_and_disabled_skip,
        test_bswap_help_documents_agy_and_priority,
        test_bare_python3_agy_cli_no_claude_swap_and_no_network,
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
