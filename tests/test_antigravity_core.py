"""Standalone comprehensive test suite for Antigravity & Gemini Models core,
contracts additions, fork-free ``spawn_run``, and Reset Radar integration.

Zero real ``~/.gemini``, ``/Applications``, or live network I/O — every test
uses ``TemporaryDirectory`` fixtures and injectable transports/runners/clocks.

Run directly (works in bare ``python3`` and claude-swap venv)::

    CC_USAGE_WIDGET_NO_REVEAL=1 python3 tests/test_antigravity_core.py
"""

from __future__ import annotations

import calendar
import datetime as dt
import json
import os
import plistlib
import sqlite3
import stat
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path
from typing import Any

os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cc_usage_widget import antigravity as agy_mod  # noqa: E402
from cc_usage_widget.antigravity import (  # noqa: E402
    OFFICIAL_MODELS,
    AntigravityLocalActivity,
    AntigravityModelRow,
    AntigravityMonitor,
    AntigravityQuotaBucket,
    AntigravityServiceHealth,
    AntigravitySnapshot,
    HttpResponse,
    clear_gemini_api_key,
    collect_antigravity_snapshot,
    gemini_api_key_status,
    ingest_statusline_json,
    normalize_plan_tier,
    parse_agy_models_output,
    parse_gcp_incidents_payload,
    parse_gemini_models_payload,
    parse_statusline_payload,
    resolve_model_matrix,
    save_gemini_api_key,
    scrub_statusline_payload,
    snapshot_from_dict,
    snapshot_to_dict,
    statusline_hook_snippet,
)
from cc_usage_widget.contracts import (  # noqa: E402
    ANTIGRAVITY_SNAPSHOT_PATH,
    ANTIGRAVITY_STATUSLINE_PATH,
    GEMINI_API_KEY_PATH,
    SETTINGS_BOUNDS,
    SETTINGS_CHOICES,
    SETTINGS_DEFAULTS,
    VENDOR_CLAUDE,
    VENDOR_CODEX,
    WIDGET_HOME,
    AccountRow,
    normalize_settings,
    spawn_run,
)
from cc_usage_widget.resets import build_fleet_reset_radar  # noqa: E402

FIXED_NOW = float(calendar.timegm((2026, 11, 27, 12, 0, 0)))


class _FakeTransport:
    """Deterministic HTTP mock recording every request."""

    def __init__(self, routes: dict[str, HttpResponse | Exception]) -> None:
        self.routes = routes
        self.calls: list[tuple[str, dict[str, str], float]] = []

    def get(self, url: str, headers: dict[str, str], timeout: float) -> HttpResponse:
        self.calls.append((url, dict(headers), timeout))
        for prefix, outcome in self.routes.items():
            if url.startswith(prefix):
                if isinstance(outcome, Exception):
                    raise outcome
                return outcome
        return HttpResponse(404, {}, b"{}")


def _make_summaries_db(db_path: Path, *, now: float, canary: str = "ordinary") -> None:
    con = sqlite3.connect(str(db_path))
    cur = con.cursor()
    cur.execute(
        """
        CREATE TABLE conversation_summaries (
            conversation_id TEXT PRIMARY KEY,
            title TEXT NOT NULL DEFAULT "",
            preview TEXT NOT NULL DEFAULT "",
            step_count INTEGER NOT NULL DEFAULT 0,
            last_modified_time DATETIME NOT NULL,
            workspace_uris TEXT NOT NULL DEFAULT "",
            status TEXT NOT NULL DEFAULT "",
            not_fully_idle NUMERIC NOT NULL DEFAULT 0,
            raw_summary BLOB
        )
        """
    )
    ts_recent = dt.datetime.fromtimestamp(now - 3600, dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    ts_3d = dt.datetime.fromtimestamp(now - 3 * 86400, dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    ts_old = dt.datetime.fromtimestamp(now - 20 * 86400, dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    rows = [
        ("c1", f"Secret title {canary}", f"Preview {canary}", 10, ts_recent, f"file:///Users/{canary}", "CASCADE_RUN_STATUS_RUNNING", 1, canary.encode()),
        ("c2", f"Another {canary}", f"Body {canary}", 5, ts_recent, f"file:///Users/{canary}/p2", "CASCADE_RUN_STATUS_IDLE", 0, b""),
        ("c3", "Week task", "Idle", 4, ts_3d, "", "CASCADE_RUN_STATUS_IDLE", 0, b""),
        ("c4", "Old task", "Archived", 2, ts_old, "", "CASCADE_RUN_STATUS_IDLE", 0, b""),
    ]
    cur.executemany("INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
    con.commit()
    con.close()


# ---------------------------------------------------------------------------
# 1. Contracts & spawn_run tests
# ---------------------------------------------------------------------------


def test_contracts_antigravity_settings_and_paths() -> None:
    assert ANTIGRAVITY_SNAPSHOT_PATH.parent == WIDGET_HOME
    assert ANTIGRAVITY_STATUSLINE_PATH.parent == WIDGET_HOME
    assert GEMINI_API_KEY_PATH.parent == WIDGET_HOME

    assert SETTINGS_DEFAULTS["antigravity_enabled"] is True
    assert SETTINGS_DEFAULTS["antigravity_plan"] == "auto"
    assert SETTINGS_DEFAULTS["antigravity_poll_interval_seconds"] == 300
    assert SETTINGS_DEFAULTS["title_show_antigravity"] is False

    assert SETTINGS_BOUNDS["antigravity_poll_interval_seconds"] == (60, 3600)
    assert SETTINGS_CHOICES["antigravity_plan"] == ("auto", "free", "pro", "ultra", "enterprise")

    norm = normalize_settings(
        {
            "antigravity_enabled": False,
            "antigravity_plan": "ultra",
            "antigravity_poll_interval_seconds": 15,  # below 60 clamp
            "title_show_antigravity": True,
        }
    )
    assert norm["antigravity_enabled"] is False
    assert norm["antigravity_plan"] == "ultra"
    assert norm["antigravity_poll_interval_seconds"] == 60
    assert norm["title_show_antigravity"] is True

    bad = normalize_settings(
        {
            "antigravity_plan": "galactic",
            "antigravity_poll_interval_seconds": 999_999,
        }
    )
    assert bad["antigravity_plan"] == "auto"
    assert bad["antigravity_poll_interval_seconds"] == 3600


def test_account_row_backward_compat_and_new_fields() -> None:
    # Legacy minimal positional construction keeps working unchanged
    legacy = AccountRow(1, "work", "work@example.test", True)
    assert legacy.login_expires_at is None
    assert legacy.plan_expired is False
    assert legacy.priority == 0
    assert legacy.per_account_threshold is None

    # New upstream claude-swap v0.29..v1.2 fields work via keywords
    modern = AccountRow(
        slot=2,
        alias="max",
        email="max@example.test",
        is_active=False,
        login_expires_at=FIXED_NOW + 86_400,
        plan_expired=True,
        priority=50,
        per_account_threshold=82.5,
    )
    assert modern.login_expires_at == FIXED_NOW + 86_400
    assert modern.plan_expired is True
    assert modern.priority == 50
    assert modern.per_account_threshold == 82.5


def test_spawn_run_basic_stdin_timeout_and_malloc_strip() -> None:
    res = spawn_run([sys.executable, "-c", "import sys; sys.stdout.write('ok'); sys.stderr.write('err')"])
    assert res.returncode == 0
    assert res.stdout == b"ok"
    assert res.stderr == b"err"

    # text=True mode + stdin bytes
    res_in = spawn_run(
        [sys.executable, "-c", "import sys; sys.stdout.write(sys.stdin.read().upper())"],
        input_bytes=b"hello-agy",
        text=True,
    )
    assert res_in.returncode == 0
    assert res_in.stdout == "HELLO-AGY"

    # MallocStackLogging vars are stripped from child environment
    env_with_malloc = dict(os.environ)
    env_with_malloc["MallocStackLogging"] = "1"
    env_with_malloc["MallocStackLoggingNoCompact"] = "1"
    res_env = spawn_run(
        [
            sys.executable,
            "-c",
            "import os; print(os.environ.get('MallocStackLogging', 'CLEAN'), os.environ.get('MallocStackLoggingNoCompact', 'CLEAN'))",
        ],
        env=env_with_malloc,
        text=True,
    )
    assert res_env.stdout.strip() == "CLEAN CLEAN", res_env.stdout

    # check=True raises CalledProcessError on nonzero exit
    raised_cpe = False
    try:
        spawn_run([sys.executable, "-c", "import sys; sys.exit(7)"], check=True)
    except subprocess.CalledProcessError as exc:
        raised_cpe = exc.returncode == 7
    assert raised_cpe

    # Timeout raises TimeoutExpired
    raised_to = False
    try:
        spawn_run([sys.executable, "-c", "import time; time.sleep(2.0)"], timeout=0.15)
    except subprocess.TimeoutExpired:
        raised_to = True
    assert raised_to

    # Missing executable raises FileNotFoundError
    raised_fnf = False
    try:
        spawn_run(["definitely_nonexistent_binary_agy_test_98765"])
    except FileNotFoundError:
        raised_fnf = True
    assert raised_fnf


# ---------------------------------------------------------------------------
# 2. Pure zero-I/O parser tests
# ---------------------------------------------------------------------------


def test_parse_gemini_models_payload_filters_and_deduplicates() -> None:
    payload = {
        "models": [
            {
                "name": "models/gemini-4-neon-001",
                "baseModelId": "gemini-4-neon",
                "displayName": "Gemini 4 Neon",
                "inputTokenLimit": 1048576,
                "outputTokenLimit": 65536,
                "supportedGenerationMethods": ["generateContent", "countTokens"],
            },
            {
                "name": "models/gemini-4-neon-002",
                "baseModelId": "gemini-4-neon",
                "displayName": "Gemini 4 Neon",
                "inputTokenLimit": 2097152,
                "outputTokenLimit": 65536,
                "supportedGenerationMethods": ["generateContent", "streamGenerateContent"],
            },
            {
                "name": "models/gemini-3.8-live",
                "displayName": "Gemini 3.8 Live",
                "inputTokenLimit": 1048576,
                "outputTokenLimit": 8192,
                "supportedGenerationMethods": ["bidiGenerateContent"],
            },
            {
                "name": "models/gemini-2.5-pro",
                "displayName": "Gemini 2.5 Pro",
                "inputTokenLimit": 1048576,
                "outputTokenLimit": 65536,
                "supportedGenerationMethods": ["generateContent"],
            },
            {
                # Embedding-only model must be filtered out
                "name": "models/gemini-embedding-001",
                "displayName": "Gemini Embedding",
                "supportedGenerationMethods": ["embedContent"],
            },
            {
                # Non-Gemini legacy model filtered out
                "name": "models/chat-bison-001",
                "supportedGenerationMethods": ["generateMessage"],
            },
            {
                # Placeholder must be ignored
                "name": "models/MODEL_PLACEHOLDER_M535",
                "supportedGenerationMethods": ["generateContent"],
            },
        ]
    }
    parsed = parse_gemini_models_payload(payload)
    assert set(parsed.keys()) == {"gemini-4-neon", "gemini-3.8-live", "gemini-2.5-pro"}, parsed
    assert parsed["gemini-4-neon"]["input_token_limit"] == 2097152
    assert "streamGenerateContent" in parsed["gemini-4-neon"]["supported_methods"]
    assert parse_gemini_models_payload("not json") == {}
    assert parse_gemini_models_payload(None) == {}


def test_parse_agy_models_output_formats() -> None:
    table_out = """
    Available models for your account:
    -----------------------------------
      gemini-4-neon-xhigh       Gemini 4 Neon (Extra)
      gemini-4-neon-medium      Gemini 4 Neon (Medium)
      gemini-4-hydrogen         Gemini 4 Hydrogen
      Orchestrator (Neon)
      claude-opus-5-5-high      Claude Opus 5.5 (High)
      MODEL_PLACEHOLDER_M535    internal
      user@example.com
    """
    parsed = parse_agy_models_output(table_out)
    assert parsed == (
        "gemini-4-neon",
        "gemini-4-hydrogen",
        "gemini-pro-orchestrator",
        "claude-opus-5-5",
    ), parsed

    json_out = json.dumps(
        {
            "models": [
                {"id": "gemini-4-carbon-high"},
                {"id": "gemini-3.8-flash"},
                {"id": "MODEL_PLACEHOLDER_M999"},
            ]
        }
    )
    assert parse_agy_models_output(json_out) == ("gemini-4-carbon", "gemini-3.8-flash")
    assert parse_agy_models_output("") == ()


def test_scrub_and_parse_statusline_payload() -> None:
    raw = {
        "email": "real.person@company.test",
        "user_email": "backup@company.test",
        "cwd": "/Users/alice/secret-repo",
        "workspace": {"current_dir": "/Users/alice/secret-repo", "project_dir": "/Users/alice/secret-repo"},
        "conversation_title": "Super secret deal memo",
        "title": "Secret",
        "transcript_path": "/Users/alice/.gemini/antigravity/brain/123/transcript.jsonl",
        "api_key": "AIzaSySecretKeyMaterial1234567890",
        "token": "tok_secret",
        "authorization": "Bearer secret_bearer",
        "cookie": "sid=abc",
        "plan_tier": "Google AI Pro",
        "model": {
            "id": "MODEL_PLACEHOLDER_M535",
            "display_name": "Gemini 4 Neon (High)",
            "effort": "high",
        },
        "quota": {
            "gemini-weekly": {
                "remaining_fraction": 0.12,
                "reset_time": "2026-11-28T15:00:00Z",
                "reset_in_seconds": 97200,
            },
            "gemini-5h": {
                "remaining_fraction": 0.75,
                "reset_in_seconds": 7200,
            },
            "ai-credits": {
                "remaining_amount": 42,
            },
        },
        "agent_state": "idle",
    }
    scrubbed = scrub_statusline_payload(raw)
    serialized = json.dumps(scrubbed)
    for forbidden in (
        "real.person@company.test",
        "backup@company.test",
        "secret-repo",
        "Super secret deal memo",
        "transcript.jsonl",
        "AIzaSySecretKeyMaterial",
        "tok_secret",
        "secret_bearer",
        "sid=abc",
        "MODEL_PLACEHOLDER_M535",
    ):
        assert forbidden not in serialized, f"leaked {forbidden!r} into {serialized}"

    plan, model, buckets = parse_statusline_payload(raw, now=FIXED_NOW)
    assert plan == "pro"
    assert model == "Gemini 4 Neon (High)"
    by_id = {b.bucket_id: b for b in buckets}
    assert set(by_id.keys()) == {"ai-credits", "gemini-5h", "gemini-weekly"}
    assert by_id["gemini-weekly"].label == "Gemini 7d"
    assert by_id["gemini-weekly"].used_pct == 88.0
    assert by_id["gemini-weekly"].resets_at_epoch == float(calendar.timegm((2026, 11, 28, 15, 0, 0)))
    assert by_id["gemini-5h"].used_pct == 25.0
    assert by_id["gemini-5h"].resets_at_epoch == FIXED_NOW + 7200.0
    assert by_id["ai-credits"].remaining_amount == 42.0


def test_parse_gcp_incidents_payload() -> None:
    resolved_only = [
        {
            "end": "2026-11-20T10:00:00Z",
            "status_impact": "SERVICE_DISRUPTION",
            "external_desc": "Old Gemini latency spike",
            "affected_products": [{"title": "Vertex Gemini API"}],
        }
    ]
    h_ok = parse_gcp_incidents_payload(resolved_only, now=FIXED_NOW)
    assert h_ok.status == "operational" and h_ok.active_incidents == 0

    active_other = [
        {
            "end": "",
            "status_impact": "SERVICE_OUTAGE",
            "external_desc": "Cloud Storage outage",
            "affected_products": [{"title": "Google Cloud Storage"}],
        }
    ]
    assert parse_gcp_incidents_payload(active_other, now=FIXED_NOW).status == "operational"

    active_degraded = [
        {
            "end": None,
            "status_impact": "SERVICE_DISRUPTION",
            "severity": "medium",
            "external_desc": "Elevated 503 errors on Gemini 4 models https://status.cloud.google.com/x",
            "affected_products": [{"title": "Vertex Gemini API"}],
        }
    ]
    h_deg = parse_gcp_incidents_payload(active_degraded, now=FIXED_NOW)
    assert h_deg.status == "degraded" and h_deg.active_incidents == 1
    assert "http" not in h_deg.headline.lower()
    assert "Elevated 503" in h_deg.headline

    active_outage = [
        {
            "end": None,
            "status_impact": "SERVICE_OUTAGE",
            "severity": "high",
            "external_desc": "Vertex Gemini API unavailable",
            "affected_products": [{"title": "Vertex Gemini API"}],
        }
    ]
    h_out = parse_gcp_incidents_payload(active_outage, now=FIXED_NOW)
    assert h_out.status == "outage" and h_out.active_incidents == 1

    assert parse_gcp_incidents_payload("corrupt", now=FIXED_NOW).status == "unknown"


def test_resolve_model_matrix_plans_live_api_cli_quota_and_health() -> None:
    ok_health = AntigravityServiceHealth("operational", 0, "Vertex Gemini API operational", FIXED_NOW)

    # 1. Free plan catalog mode: Hydrogen & 3.8 Flash plan_ok; Neon/Carbon/3.6 locked
    rows_free = resolve_model_matrix(
        plan_tier="free",
        live_api_models={},
        cli_models=(),
        quota_buckets=(),
        service_health=ok_health,
        api_key_configured=False,
        api_http_status=None,
        now=FIXED_NOW,
    )
    by_id = {r.model_id: r for r in rows_free}
    assert len(rows_free) == len(OFFICIAL_MODELS)
    assert by_id["gemini-4-hydrogen"].status == "plan_ok" and not by_id["gemini-4-hydrogen"].live_verified
    assert by_id["gemini-3.8-flash"].status == "plan_ok"
    assert by_id["gemini-3.8-flash"].deprecation_date == "2026-11-30"
    assert by_id["gemini-4-neon"].status == "locked"
    assert by_id["gemini-4-carbon"].status == "locked"
    assert by_id["gemini-3.6-flash"].status == "locked"

    # 2. Live API 200 + extra discovered model + CLI model
    rows_live = resolve_model_matrix(
        plan_tier="pro",
        live_api_models={
            "gemini-4-neon": {
                "model_id": "gemini-4-neon",
                "display_name": "Gemini 4 Neon",
                "input_token_limit": 2_000_000,
                "output_token_limit": 65_536,
            },
            "gemini-2.5-pro": {
                "model_id": "gemini-2.5-pro",
                "display_name": "Gemini 2.5 Pro",
                "input_token_limit": 1_048_576,
                "output_token_limit": 65_536,
            },
        },
        cli_models=("gemini-4-carbon", "claude-opus-5-5"),
        quota_buckets=(),
        service_health=ok_health,
        api_key_configured=True,
        api_http_status=200,
        now=FIXED_NOW,
    )
    by_live = {r.model_id: r for r in rows_live}
    assert by_live["gemini-4-neon"].status == "ready"
    assert by_live["gemini-4-neon"].status_label == "Live API"
    assert by_live["gemini-4-neon"].live_verified is True
    assert by_live["gemini-4-neon"].context_tokens == 2_000_000
    assert by_live["gemini-4-carbon"].status == "ready"
    assert by_live["gemini-4-carbon"].status_label == "Ready"
    assert by_live["claude-opus-5-5"].status == "ready"
    assert "gemini-2.5-pro" in by_live and by_live["gemini-2.5-pro"].status == "ready"
    # No duplicate model_ids
    assert len(rows_live) == len(by_live)

    # 3. Quota warning (>=85%) & capped (disabled / >=100%)
    warn_bucket = AntigravityQuotaBucket(
        "gemini-weekly", "Gemini 7d", 0.12, 88.0, None, FIXED_NOW + 3600, "13:00", False
    )
    cap_bucket = AntigravityQuotaBucket(
        "claude-weekly", "Claude 7d", 0.0, 100.0, None, FIXED_NOW + 7200, "14:00", True
    )
    rows_q = resolve_model_matrix(
        plan_tier="ultra",
        live_api_models={},
        cli_models=("gemini-4-neon", "claude-opus-5-5"),
        quota_buckets=(warn_bucket, cap_bucket),
        service_health=ok_health,
        api_key_configured=False,
        api_http_status=None,
        now=FIXED_NOW,
    )
    by_q = {r.model_id: r for r in rows_q}
    assert by_q["gemini-4-neon"].status == "warn"
    assert by_q["gemini-4-neon"].status_label == "88%"
    assert by_q["gemini-4-neon"].quota_bucket == "gemini-weekly"
    assert by_q["claude-opus-5-5"].status == "capped"
    assert by_q["claude-opus-5-5"].status_label == "Capped"

    # 4. GCP Gemini outage degrades Google models but not partner Claude models
    bad_health = AntigravityServiceHealth("outage", 1, "Vertex Gemini API outage", FIXED_NOW)
    rows_deg = resolve_model_matrix(
        plan_tier="ultra",
        live_api_models={},
        cli_models=("gemini-4-neon", "claude-opus-5-5"),
        quota_buckets=(),
        service_health=bad_health,
        api_key_configured=False,
        api_http_status=None,
        now=FIXED_NOW,
    )
    by_deg = {r.model_id: r for r in rows_deg}
    assert by_deg["gemini-4-neon"].status == "degraded"
    assert by_deg["gemini-4-neon"].status_label == "Outage"
    assert by_deg["claude-opus-5-5"].status == "ready"

    # 5. Live API 401 auth error marks Google models unavailable
    rows_401 = resolve_model_matrix(
        plan_tier="auto",
        live_api_models={},
        cli_models=(),
        quota_buckets=(),
        service_health=ok_health,
        api_key_configured=True,
        api_http_status=401,
        now=FIXED_NOW,
    )
    by_401 = {r.model_id: r for r in rows_401}
    assert by_401["gemini-4-neon"].status == "unavailable"
    assert by_401["gemini-4-neon"].status_label == "Auth err"


# ---------------------------------------------------------------------------
# 3. API key 0600 enforcement, header-only auth, local collectors & Monitor
# ---------------------------------------------------------------------------


def test_gemini_api_key_lifecycle_and_0600_enforcement() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        key_path = Path(tmp) / "gemini_api_key.json"
        save_gemini_api_key("TEST_GEMINI_KEY_XYZ_12345", path=key_path)
        assert stat.S_IMODE(key_path.stat().st_mode) == 0o600

        st = gemini_api_key_status(path=key_path, env={})
        assert st["configured"] is True
        assert st["source"] == "file"
        assert "TEST_GEMINI_KEY_XYZ_12345" not in json.dumps(st)

        # Insecure 0644 file MUST be refused and never trigger a network call
        key_path.chmod(0o644)
        st_bad = gemini_api_key_status(path=key_path, env={})
        assert st_bad["configured"] is False
        assert st_bad["source"] == "file_insecure"
        assert "0600" in st_bad["error"]

        transport = _FakeTransport({})
        snap = collect_antigravity_snapshot(
            api_key_path=key_path,
            app_plist_path=Path(tmp) / "missing_app.plist",
            ide_plist_path=Path(tmp) / "missing_ide.plist",
            config_json_path=Path(tmp) / "missing_cfg.json",
            cli_settings_path=Path(tmp) / "missing_cli.json",
            summaries_db_path=Path(tmp) / "missing.db",
            statusline_path=Path(tmp) / "missing_sl.json",
            discover_cli=False,
            transport=transport,
            probe_gcp=False,
            env={},
            now=FIXED_NOW,
        )
        assert snap.api_key_configured is False
        assert "0600" in snap.api_error
        assert transport.calls == [], "insecure key file must never issue a request"

        assert clear_gemini_api_key(path=key_path) is True
        assert clear_gemini_api_key(path=key_path) is False


def test_live_api_probe_uses_header_never_query_string() -> None:
    api_key = "SECRET_HEADER_ONLY_KEY_998877"
    transport = _FakeTransport(
        {
            "https://generativelanguage.googleapis.com/v1beta/models": HttpResponse(
                200,
                {},
                json.dumps(
                    {
                        "models": [
                            {
                                "name": "models/gemini-4-neon",
                                "displayName": "Gemini 4 Neon",
                                "inputTokenLimit": 1048576,
                                "outputTokenLimit": 65536,
                                "supportedGenerationMethods": ["generateContent"],
                            }
                        ]
                    }
                ).encode("utf-8"),
            ),
            "https://status.cloud.google.com/incidents.json": HttpResponse(200, {}, b"[]"),
        }
    )
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        snap = collect_antigravity_snapshot(
            api_key_path=root / "absent.json",
            app_plist_path=root / "absent1.plist",
            ide_plist_path=root / "absent2.plist",
            config_json_path=root / "absent3.json",
            cli_settings_path=root / "absent4.json",
            summaries_db_path=root / "absent5.db",
            statusline_path=root / "absent6.json",
            discover_cli=False,
            transport=transport,
            env={"GEMINI_API_KEY": api_key},
            now=FIXED_NOW,
        )
    assert snap.probe_mode == "live_api"
    assert snap.api_http_status == 200
    assert snap.service_health.status == "operational"
    api_calls = [c for c in transport.calls if "generativelanguage" in c[0]]
    assert len(api_calls) == 1
    url, headers, _ = api_calls[0]
    assert headers.get("x-goog-api-key") == api_key
    assert api_key not in url and "key=" not in url
    assert api_key not in json.dumps(snapshot_to_dict(snap))


def test_local_collectors_and_snapshot_roundtrip() -> None:
    canary = "LOCAL_CANARY_77441"
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        app_plist = root / "AppInfo.plist"
        with app_plist.open("wb") as fh:
            plistlib.dump({"CFBundleShortVersionString": "2.35.2"}, fh)
        ide_plist = root / "IdeInfo.plist"
        with ide_plist.open("wb") as fh:
            plistlib.dump({"CFBundleShortVersionString": "2.5.5"}, fh)

        cfg_json = root / "config.json"
        cfg_json.write_text(
            json.dumps(
                {
                    "plugins": {"p1": {"enabled": True}, "p2": {"enabled": False}, "p3": {}},
                    "userSettings": {"globalPermissionGrants": {"allow": [f"/Users/{canary}/secret"]}},
                }
            ),
            encoding="utf-8",
        )
        cli_settings = root / "cli_settings.json"
        cli_settings.write_text(
            json.dumps(
                {
                    "model": "MODEL_PLACEHOLDER_M535",
                    "modelProvider": "gemini",
                    "useG1Credits": True,
                }
            ),
            encoding="utf-8",
        )
        db_path = root / "conversation_summaries.db"
        _make_summaries_db(db_path, now=FIXED_NOW, canary=canary)

        fake_cli = root / "agy"
        fake_cli.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        fake_cli.chmod(0o755)

        def fake_runner(argv: list[str], *, timeout: float = 5.0) -> subprocess.CompletedProcess[bytes]:
            del timeout
            if "--version" in argv:
                return subprocess.CompletedProcess(argv, 0, b"agy 1.5.7\n", b"")
            if "models" in argv:
                return subprocess.CompletedProcess(argv, 0, b"gemini-4-neon-xhigh\ngemini-4-hydrogen\n", b"")
            return subprocess.CompletedProcess(argv, 1, b"", b"")

        transport = _FakeTransport(
            {
                "https://generativelanguage.googleapis.com/v1beta/models": HttpResponse(
                    200,
                    {},
                    json.dumps(
                        {
                            "models": [
                                {
                                    "name": "models/gemini-4-carbon",
                                    "displayName": "Gemini 4 Carbon",
                                    "inputTokenLimit": 1048576,
                                    "outputTokenLimit": 65536,
                                    "supportedGenerationMethods": ["generateContent"],
                                }
                            ]
                        }
                    ).encode("utf-8"),
                ),
                "https://status.cloud.google.com/incidents.json": HttpResponse(200, {}, b"[]"),
            }
        )

        snap = collect_antigravity_snapshot(
            configured_plan="ultra",
            app_plist_path=app_plist,
            ide_plist_path=ide_plist,
            config_json_path=cfg_json,
            cli_settings_path=cli_settings,
            summaries_db_path=db_path,
            statusline_path=root / "missing_sl.json",
            api_key_path=root / "missing_key.json",
            cli_bin=fake_cli,
            transport=transport,
            runner=fake_runner,
            env={"GEMINI_API_KEY": "KEY_TEST_ABC"},
            now=FIXED_NOW,
        )

    assert snap.probe_mode == "live_api+cli"
    assert snap.plan_tier == "ultra"
    assert snap.activity.app_installed is True and snap.activity.app_version == "2.35.2"
    assert snap.activity.ide_installed is True and snap.activity.ide_version == "2.5.5"
    assert snap.activity.cli_installed is True and snap.activity.cli_version == "1.5.7"
    assert snap.activity.total_conversations == 4
    assert snap.activity.running_conversations == 1
    assert snap.activity.active_24h == 2
    assert snap.activity.active_7d == 3
    assert snap.activity.plugin_count == 2  # p1 + p3 (p2 disabled)
    assert snap.activity.configured_model == ""  # MODEL_PLACEHOLDER_M535 stripped!
    assert snap.activity.model_provider == "gemini"
    assert snap.activity.use_g1_credits is True

    dumped = snapshot_to_dict(snap)
    blob = json.dumps(dumped)
    assert canary not in blob
    assert "MODEL_PLACEHOLDER" not in blob
    assert "KEY_TEST_ABC" not in blob

    restored = snapshot_from_dict(dumped)
    assert restored == snap


def test_monitor_pacing_disable_cache_and_statusline_hook() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        snap_path = root / "antigravity_snapshot.json"
        sl_path = root / "antigravity_statusline.json"
        now_box = [FIXED_NOW]
        cfg: dict[str, Any] = {
            "antigravity_enabled": True,
            "antigravity_plan": "auto",
            "antigravity_poll_interval_seconds": 300,
        }
        transport = _FakeTransport(
            {"https://status.cloud.google.com/incidents.json": HttpResponse(200, {}, b"[]")}
        )

        # Hook snippet + ingest_statusline_json
        snippet = statusline_hook_snippet(target_path=sl_path)
        parsed_snip = json.loads(snippet)
        assert parsed_snip["statusLine"]["type"] == "command"
        assert "--ingest-statusline" in parsed_snip["statusLine"]["command"]

        ingest_statusline_json(
            json.dumps(
                {
                    "email": "private@example.test",
                    "plan_tier": "Pro",
                    "quota": {
                        "gemini-weekly": {
                            "remaining_fraction": 0.60,
                            "reset_in_seconds": 14400,
                        }
                    },
                }
            ),
            target_path=sl_path,
            now=FIXED_NOW,
        )
        assert stat.S_IMODE(sl_path.stat().st_mode) == 0o600
        assert "private@example.test" not in sl_path.read_text(encoding="utf-8")

        mon = AntigravityMonitor(
            snapshot_path=snap_path,
            statusline_path=sl_path,
            api_key_path=root / "no_key.json",
            app_plist_path=root / "no_app.plist",
            ide_plist_path=root / "no_ide.plist",
            config_json_path=root / "no_cfg.json",
            cli_settings_path=root / "no_cli.json",
            summaries_db_path=root / "no.db",
            discover_cli=False,
            transport=transport,
            now=lambda: now_box[0],
            settings=lambda: cfg,
            env={},
        )
        s1 = mon.refresh()
        assert s1.probe_mode == "statusline"
        assert s1.plan_tier == "pro"
        assert len(transport.calls) == 1
        assert stat.S_IMODE(snap_path.stat().st_mode) == 0o600

        # Within 300s interval: paced (no second network call)
        now_box[0] += 60.0
        s2 = mon.refresh(force=False)
        assert s2 is s1 and len(transport.calls) == 1

        # force=True bypasses pacing
        s3 = mon.refresh(force=True)
        assert s3.generated_at == FIXED_NOW + 60.0 and len(transport.calls) == 2

        # Disabled setting performs zero network I/O
        cfg["antigravity_enabled"] = False
        now_box[0] += 600.0
        s4 = mon.refresh(force=True)
        assert s4.probe_mode == "disabled" and s4.models == ()
        assert len(transport.calls) == 2


# ---------------------------------------------------------------------------
# 4. Reset Radar integration (antigravity= + plan_expired=True)
# ---------------------------------------------------------------------------


def test_resets_radar_antigravity_buckets_and_plan_expired() -> None:
    claude_live = AccountRow(
        slot=1,
        alias="max-live",
        email="live@example.test",
        is_active=True,
        five_hour_pct=20.0,
        seven_day_pct=30.0,
        scoped_windows=(("Fable", 40.0),),
        seven_day_resets_at="Nov 29 12:00",
        scoped_resets_at=(("Fable", "Nov 29 12:00"),),
        vendor=VENDOR_CLAUDE,
        plan_type="claude_max_20x",
    )
    claude_lapsed = AccountRow(
        slot=2,
        alias="lapsed-max",
        email="lapsed@example.test",
        is_active=False,
        five_hour_pct=0.0,
        seven_day_pct=0.0,
        scoped_windows=(("Fable", 0.0),),
        seven_day_resets_at="Nov 29 12:00",
        scoped_resets_at=(("Fable", "Nov 29 12:00"),),
        vendor=VENDOR_CLAUDE,
        plan_type="claude_max_20x",
        plan_expired=True,
    )
    codex_live = AccountRow(
        slot=-1,
        alias="codex-pro",
        email="",
        is_active=True,
        seven_day_pct=50.0,
        seven_day_resets_at="Nov 30 12:00",
        vendor=VENDOR_CODEX,
        switchable=False,
        plan_type="pro",
    )

    agy_snap = AntigravitySnapshot(
        generated_at=FIXED_NOW,
        probe_mode="statusline",
        plan_tier="ultra",
        api_key_configured=False,
        api_http_status=None,
        api_latency_ms=None,
        api_error="",
        service_health=AntigravityServiceHealth("operational", 0, "", FIXED_NOW),
        activity=AntigravityLocalActivity(),
        quota_buckets=(
            AntigravityQuotaBucket(
                bucket_id="gemini-5h",
                label="Gemini 5h",
                remaining_fraction=0.05,
                used_pct=95.0,
                remaining_amount=None,
                resets_at_epoch=FIXED_NOW + 3600.0,
                reset_label="13:00",
                disabled=False,
            ),
            AntigravityQuotaBucket(
                bucket_id="gemini-weekly",
                label="Gemini 7d",
                remaining_fraction=0.60,
                used_pct=40.0,
                remaining_amount=None,
                resets_at_epoch=FIXED_NOW + 20 * 3600.0,
                reset_label="Tom 08:00",
                disabled=False,
            ),
            # Past bucket must be skipped
            AntigravityQuotaBucket(
                bucket_id="gemini-old",
                label="Gemini Old",
                remaining_fraction=0.0,
                used_pct=100.0,
                remaining_amount=None,
                resets_at_epoch=FIXED_NOW - 600.0,
                reset_label="11:50",
                disabled=False,
            ),
        ),
        models=(),
        notes=(),
    )

    radar_without_agy = build_fleet_reset_radar(
        (claude_live, claude_lapsed),
        (codex_live,),
        now=FIXED_NOW,
    )
    radar_with_agy = build_fleet_reset_radar(
        (claude_live, claude_lapsed),
        (codex_live,),
        now=FIXED_NOW,
        antigravity=agy_snap,
    )

    # plan_expired=True excludes slot #2 from ready Fable seats without marking it as relogin!
    assert radar_without_agy.capacity.claude_fable_total_seats == 1
    assert abs(radar_without_agy.capacity.claude_fable_free_seats - 0.6) < 1e-4
    assert radar_without_agy.capacity.claude_locked_relogin_seats == 0
    assert all(e.alias != "lapsed-max" for e in radar_without_agy.events)

    # Antigravity buckets appear in events/unlocks/perishable WITHOUT distorting Claude/Codex capacity!
    assert radar_with_agy.capacity == radar_without_agy.capacity
    agy_events = [e for e in radar_with_agy.events if e.vendor == "antigravity"]
    assert len(agy_events) == 2
    assert {e.window for e in agy_events} == {"Gemini 5h", "Gemini 7d"}
    assert any(e.vendor == "antigravity" and e.window == "Gemini 5h" and e.kind == "unlock" for e in radar_with_agy.unlocks)
    assert any(e.vendor == "antigravity" and e.window == "Gemini 7d" and e.kind == "perishable" for e in radar_with_agy.perishable)
    assert all(e.alias == "Antigravity" and e.slot == 0 and e.plan_label == "Ultra" for e in agy_events)


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


def _tests() -> list[tuple[str, Any]]:
    items = [
        (name, value)
        for name, value in globals().items()
        if name.startswith("test_") and callable(value)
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
