"""Belkins panel redesign + ownership UI: ``app.py`` / ``dashboard.py`` wiring and the
``themes/belkins.py`` overhaul (5-tab bar, 34 pt header, honest 5h/7d fallback, F5 Restore rule).

Covers: the new ``UiSnapshot`` ownership fields and their worker-only probe,
``ALERT_ACCOUNT_CHOICE`` handling (title glyph, warn severity, PII-free text),
``_claude_room`` counting by max(5h, 7d) during a fleet-wide Fable fallback,
and the dashboard's Session Ownership section.

Nothing here touches ``~/.claude`` or spawns a process: every probe gets a
``TemporaryDirectory`` home or an injected version reader.

Run directly (pytest is absent from the claude-swap venv)::

    ~/.local/share/uv/tools/claude-swap/bin/python tests/test_ui_redesign_ownership.py
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import traceback
import types
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")

import cc_usage_widget as pkg  # noqa: E402
from cc_usage_widget import app as app_mod  # noqa: E402
from cc_usage_widget import dashboard as dash  # noqa: E402
from cc_usage_widget import fleet  # noqa: E402
from cc_usage_widget.contracts import SETTINGS_DEFAULTS, VENDOR_CLAUDE, AccountRow  # noqa: E402

PII_EMAIL = "secret.person@example.com"
PII_PATH = "/Users/secretperson/clients/acme"


def _arow(
    slot: int,
    alias: str,
    *,
    is_active: bool = False,
    five_hour_pct: float | None = 10.0,
    seven_day_pct: float | None = 25.0,
    scoped_windows: tuple[tuple[str, float], ...] = (),
) -> AccountRow:
    return AccountRow(
        slot=slot,
        alias=alias,
        email=f"{alias}@example.com",
        is_active=is_active,
        five_hour_pct=five_hour_pct,
        seven_day_pct=seven_day_pct,
        scoped_windows=scoped_windows,
        plan_type="claude_max_20x",
        vendor=VENDOR_CLAUDE,
    )


def _fable_fleet(roomy: int = 5, full: int = 5) -> tuple[AccountRow, ...]:
    """*roomy* seats at 7d 81% + *full* at 7d 99%, every one Fable 100%."""
    rows: list[AccountRow] = []
    for i in range(roomy + full):
        seven = 81.0 if i < roomy else 99.0
        rows.append(
            _arow(
                i + 1,
                f"a{i + 1}",
                is_active=(i == 0),
                five_hour_pct=20.0,
                seven_day_pct=seven,
                scoped_windows=(("Fable", 100.0),),
            )
        )
    return tuple(rows)


def _snap(**kw: Any) -> app_mod.UiSnapshot:
    rows = kw.pop("accounts", _fable_fleet())
    base: dict[str, Any] = dict(
        accounts=rows,
        active=next((r for r in rows if r.is_active), None),
        settings=dict(SETTINGS_DEFAULTS),
        autoswitch_threshold=95.0,
        autoswitch_models=("Fable",),
    )
    base.update(kw)
    return app_mod.UiSnapshot(**base)


# ---------------------------------------------------------------------------
# 1. UiSnapshot fields
# ---------------------------------------------------------------------------


def test_snapshot_ownership_fields_default_off() -> None:
    snap = app_mod.UiSnapshot()
    assert snap.scoped_fallback_models == ()
    assert snap.shim_active is False
    assert snap.hooks_installed is False
    assert snap.account_dialog_off_supported is False
    assert snap.claude_code_version == ""


# ---------------------------------------------------------------------------
# 2. ALERT_ACCOUNT_CHOICE
# ---------------------------------------------------------------------------


def test_account_choice_title_glyph_and_warn_severity() -> None:
    kind = app_mod.ALERT_ACCOUNT_CHOICE
    assert kind == getattr(app_mod._contracts_mod, "ALERT_ACCOUNT_CHOICE", "account_choice")
    assert app_mod._title_alert(kind) == "⚠ asking"
    assert app_mod._title_alert(kind).split(" ", 1)[0] == "⚠"  # compact-title glyph
    fake_self = SimpleNamespace(_title_threshold=lambda _s: 95.0)
    snap = _snap(alert=(kind, "x"))
    got = app_mod.CCUsageWidgetApp._title_alert_kind(fake_self, snap)  # type: ignore[arg-type]
    assert got == kind, got
    # Severity rule used by both titles: only ALERT_ALL_EXHAUSTED is crit.
    assert kind != app_mod.ALERT_ALL_EXHAUSTED


def test_account_choice_alert_line_is_rewritten_without_pii() -> None:
    upstream = f"2 sessions in {PII_PATH} owned by {PII_EMAIL} are asking"
    source = SimpleNamespace(current_alert=lambda: (app_mod.ALERT_ACCOUNT_CHOICE, upstream))
    kind, line = app_mod._alert_of(source)
    assert kind == app_mod.ALERT_ACCOUNT_CHOICE
    assert PII_EMAIL not in line and PII_PATH not in line and "@" not in line and "/" not in line
    assert line.startswith("2 sessions are asking"), line
    menu = app_mod._account_choice_menu_line(line)
    assert menu.startswith("⚠ 2 sessions"), menu
    assert app_mod._account_choice_text(line) == line  # idempotent
    single = app_mod._account_choice_menu_line(f"session by {PII_EMAIL}")
    assert single == "⚠ " + app_mod.ACCOUNT_CHOICE_LINE
    # Other kinds pass through untouched.
    other = SimpleNamespace(current_alert=lambda: (app_mod.ALERT_NO_TARGET, "no target"))
    assert app_mod._alert_of(other) == (app_mod.ALERT_NO_TARGET, "no target")


def test_consecutive_account_choice_switches_produce_distinct_pii_free_digests() -> None:
    from cc_usage_widget import accounts as accounts_mod
    from cc_usage_widget import notify as notify_mod

    # Two consecutive switches within 30 min with the SAME follower count (2) must not
    # collide on the same notify digest, while repeat ticks of one switch stay deduped.
    raw_a = accounts_mod.account_choice_alert_line("vlad", 2)
    raw_b = accounts_mod.account_choice_alert_line("podol", 2)
    src_2 = SimpleNamespace(
        current_alert=lambda: (app_mod.ALERT_ACCOUNT_CHOICE, raw_a),
        account_choice_slot=lambda: 2,
    )
    src_3 = SimpleNamespace(
        current_alert=lambda: (app_mod.ALERT_ACCOUNT_CHOICE, raw_b),
        account_choice_slot=lambda: 3,
    )
    alert_2 = app_mod._alert_of(src_2)
    alert_3 = app_mod._alert_of(src_3)
    assert alert_2 is not None and alert_3 is not None
    assert alert_2 != alert_3, (alert_2, alert_3)
    for _kind, txt in (alert_2, alert_3):
        assert "@" not in txt and "/" not in txt and "\\" not in txt, txt
        assert "vlad" not in txt and "podol" not in txt, "slot #N hides personal alias on screen-share"
        assert app_mod._account_choice_text(txt) == txt  # idempotent
    snap_2 = SimpleNamespace(alert=alert_2, accounts=(), sessions=())
    snap_3 = SimpleNamespace(alert=alert_3, accounts=(), sessions=())
    ev_first = [e for e in notify_mod.detect(None, snap_2, threshold=90.0) if e.key.startswith("alert:account_choice:")]
    assert len(ev_first) == 1
    # Same switch episode on next tick -> deduped.
    assert [e for e in notify_mod.detect(snap_2, snap_2, threshold=90.0) if e.key.startswith("alert:account_choice:")] == []
    # Consecutive switch to #3 within 30 min with same follower count -> fires distinct event!
    ev_second = [e for e in notify_mod.detect(snap_2, snap_3, threshold=90.0) if e.key.startswith("alert:account_choice:")]
    assert len(ev_second) == 1 and ev_second[0].key != ev_first[0].key, (ev_first, ev_second)
    # Email/path in a "Switched to ..." line is still stripped completely.
    poisoned = f"Switched to {PII_EMAIL}. 2 sessions in {PII_PATH} will ask"
    clean = app_mod._account_choice_text(poisoned)
    assert PII_EMAIL not in clean and PII_PATH not in clean and "@" not in clean and "/" not in clean


# ---------------------------------------------------------------------------
# 3. _claude_room during the 5h/7d fallback
# ---------------------------------------------------------------------------


def test_claude_room_counts_fable_without_fallback() -> None:
    assert app_mod._claude_room(_snap()) == (0, 10)


def test_claude_room_counts_5h_7d_room_during_fable_fallback() -> None:
    snap = _snap(scoped_fallback_models=("Fable",))
    assert app_mod._claude_room(snap) == (5, 10)
    lower = _snap(scoped_fallback_models=("fable",))  # case-insensitive
    assert app_mod._claude_room(lower) == (5, 10)


def test_claude_room_zero_in_fallback_only_when_5h_or_7d_walled() -> None:
    walled = tuple(replace(r, seven_day_pct=100.0) for r in _fable_fleet())
    snap = _snap(accounts=walled, scoped_fallback_models=("Fable",))
    assert app_mod._claude_room(snap) == (0, 10)


def test_effective_models_drop_bypassed_windows() -> None:
    snap = _snap(scoped_fallback_models=("Fable",), autoswitch_models=("Fable", "Opus"))
    assert app_mod._effective_autoswitch_models(snap) == ("Opus",)
    rows = tuple(
        replace(r, scoped_windows=(("Fable", 100.0), ("Opus", 40.0))) for r in _fable_fleet()
    )
    allsnap = _snap(accounts=rows, scoped_fallback_models=("Fable",), autoswitch_models=("all",))
    assert app_mod._effective_autoswitch_models(allsnap) == ("Opus",)
    # No fallback -> unchanged (nothing renders differently outside a fallback).
    plain = _snap(autoswitch_models=("all",))
    assert app_mod._effective_autoswitch_models(plain) == ("all",)


def test_title_fleet_shows_room_count_during_fallback() -> None:
    fake_self = SimpleNamespace(_title_threshold=lambda _s: 95.0)
    snap = _snap(scoped_fallback_models=("Fable",))
    text = app_mod.CCUsageWidgetApp._title_fleet(  # type: ignore[arg-type]
        fake_self, snap, base="a1 20%", now_minutes=600
    )
    assert "5/10" in text, text
    assert "Fable" not in text and "F100" not in text, text


# ---------------------------------------------------------------------------
# 4. Worker-side population (zero main-thread I/O)
# ---------------------------------------------------------------------------


class _Accounts:
    def __init__(self, rows: tuple[AccountRow, ...], fallback: tuple[str, ...] = ()) -> None:
        self._rows = rows
        self.fallback = fallback

    def refresh(self, *, force: bool = False) -> None:
        del force

    def rows(self) -> tuple[AccountRow, ...]:
        return self._rows

    def active(self) -> AccountRow | None:
        return next((r for r in self._rows if r.is_active), None)

    def autoswitch_enabled(self) -> bool:
        return False

    def scoped_fallback_models(self) -> tuple[str, ...]:
        return self.fallback


def _worker(accounts: Any, published: list[Any]) -> app_mod.BackgroundWorker:
    worker = app_mod.BackgroundWorker(
        publish=published.append,
        snapshot=app_mod.UiSnapshot(settings=dict(SETTINGS_DEFAULTS)),
        accounts=accounts,
        sources=(),
    )
    worker._collect_fleet = lambda _rows, _active: fleet.FleetSnapshot()  # type: ignore[method-assign]
    return worker


def test_worker_without_probe_publishes_fallback_only() -> None:
    accounts = _Accounts(_fable_fleet(), fallback=("Fable",))
    worker = _worker(accounts, [])
    fields = worker._ownership_env_fields()
    assert fields == {"scoped_fallback_models": ("Fable",)}, fields


def test_worker_probe_is_cached_and_fail_soft() -> None:
    accounts = _Accounts(_fable_fleet())
    worker = _worker(accounts, [])
    calls: list[int] = []

    def probe() -> dict[str, Any]:
        calls.append(1)
        return {
            "shim_active": 1,
            "hooks_installed": True,
            "account_dialog_off_supported": True,
            "claude_code_version": "2.1.337",
            "email": PII_EMAIL,  # unknown keys are never forwarded
        }

    worker.attach_ownership_env_probe(probe)
    first = worker._ownership_env_fields()
    second = worker._ownership_env_fields()
    assert len(calls) == 1, calls  # cached between refreshes
    assert first == second
    assert first["shim_active"] is True and first["hooks_installed"] is True
    assert first["claude_code_version"] == "2.1.337"
    assert "email" not in first

    def boom() -> dict[str, Any]:
        raise RuntimeError("probe exploded")

    worker._ownership_env_probe = boom
    worker._ownership_env_at = None  # force a refresh
    kept = worker._ownership_env_fields()
    assert kept["hooks_installed"] is True, "a failed probe keeps the last good fields"


def test_accounts_job_publishes_ownership_fields() -> None:
    accounts = _Accounts(_fable_fleet(), fallback=("Fable",))
    published: list[Any] = []
    worker = _worker(accounts, published)
    worker.attach_ownership_env_probe(
        lambda: {
            "shim_active": True,
            "hooks_installed": False,
            "account_dialog_off_supported": True,
            "claude_code_version": "2.1.340",
        }
    )
    worker._run_accounts_job(force=False)
    snap = published[-1]
    assert snap.scoped_fallback_models == ("Fable",)
    assert snap.shim_active is True and snap.hooks_installed is False
    assert snap.account_dialog_off_supported is True
    assert snap.claude_code_version == "2.1.340"
    assert app_mod._claude_room(replace(snap, autoswitch_models=("Fable",))) == (5, 10)


def test_accounts_job_wires_note_fleet_sessions_and_compact_armed_fast_poll() -> None:
    from cc_usage_widget import accounts as accounts_mod

    noted: list[tuple[Any, ...]] = []
    accounts = _Accounts(_fable_fleet())
    accounts.note_fleet_sessions = lambda s: noted.append(tuple(s))  # type: ignore[attr-defined]
    published: list[Any] = []
    worker = _worker(accounts, published)
    fake_sessions = (
        fleet.SessionRow(pid=501, cwd="/w/one", slot=1, owner_slot=2, pinned=False),
        fleet.SessionRow(pid=502, cwd="/w/two", slot=4, owner_slot=4, pinned=True),
    )
    worker._collect_fleet = lambda _rows, _active: fleet.FleetSnapshot(sessions=fake_sessions)  # type: ignore[method-assign]
    worker._run_accounts_job(force=False)
    assert noted == [fake_sessions], noted

    # End-to-end with real SwapAccountSource: live_followers_by_owner() reflects collected fleet rows.
    real_src = accounts_mod.SwapAccountSource(settings=dict(SETTINGS_DEFAULTS))
    real_src.refresh = lambda **_k: None  # type: ignore[method-assign]
    real_src.rows = lambda: _fable_fleet()  # type: ignore[method-assign]
    real_src.active = lambda: _fable_fleet()[0]  # type: ignore[method-assign]
    real_src.autoswitch_enabled = lambda: False  # type: ignore[method-assign]
    w2 = _worker(real_src, [])
    w2._collect_fleet = lambda _rows, _active: fleet.FleetSnapshot(sessions=fake_sessions)  # type: ignore[method-assign]
    w2._run_accounts_job(force=False)
    assert real_src.live_follower_count() == 1
    assert real_src.live_followers_by_owner() == {2: 1}

    # Seam A3: _autoswitch_due_at polls at 2s when has_compact_armed() is True (even without handoff).
    armed_flag = [False]
    accounts.has_armed_handoff = lambda: False  # type: ignore[attr-defined]
    accounts.has_compact_armed = lambda: armed_flag[0]  # type: ignore[attr-defined]
    accounts.next_tick_in = lambda: 60.0  # type: ignore[attr-defined]
    assert worker._autoswitch_due_at(100.0) == 160.0
    armed_flag[0] = True
    assert worker._autoswitch_due_at(100.0) == 102.0


# ---------------------------------------------------------------------------
# 5. Probes (temp home only)
# ---------------------------------------------------------------------------


def test_shim_probe_needs_file_and_path() -> None:
    with tempfile.TemporaryDirectory() as name:
        home = Path(name)
        shims = home / "shims"
        assert app_mod._probe_shim_active(environ={"PATH": ""}, home=home, shims_dir=shims) is False
        shims.mkdir()
        (shims / "claude").write_text("#!/bin/sh\n")
        os.chmod(shims / "claude", 0o755)
        assert app_mod._probe_shim_active(environ={"PATH": "/usr/bin"}, home=home, shims_dir=shims) is False
        assert app_mod._probe_shim_active(
            environ={"PATH": f"{shims}:/usr/bin"}, home=home, shims_dir=shims
        ) is True
        (home / ".zshrc").write_text(f'# export PATH="{shims}:$PATH"\n')
        assert app_mod._probe_shim_active(environ={"PATH": ""}, home=home, shims_dir=shims) is False
        (home / ".zshrc").write_text(f'export PATH="{shims}:$PATH"\n')
        assert app_mod._probe_shim_active(environ={"PATH": ""}, home=home, shims_dir=shims) is True


def test_hooks_probe_reads_settings_fallback() -> None:
    stub = types.ModuleType("cc_usage_widget.hooks")  # no hooks_status -> fallback path
    saved_mod = sys.modules.get("cc_usage_widget.hooks")
    saved_attr = getattr(pkg, "hooks", None)
    sys.modules["cc_usage_widget.hooks"] = stub
    pkg.hooks = stub  # type: ignore[attr-defined]
    try:
        with tempfile.TemporaryDirectory() as name:
            home = Path(name)
            wh = home / "wh"
            wh.mkdir()
            assert app_mod._probe_hooks_installed(home=home, widget_home=wh) is False
            (home / ".claude").mkdir()
            (home / ".claude" / "settings.json").write_text(
                json.dumps({"hooks": {"PreCompact": [{"hooks": [{"command": "other-tool"}]}]}})
            )
            assert app_mod._probe_hooks_installed(home=home, widget_home=wh) is False
            (home / ".claude" / "settings.json").write_text(
                json.dumps(
                    {"hooks": {"SessionStart": [{"hooks": [{"command": "python -m cc_usage_widget.hooks x"}]}]}}
                )
            )
            assert app_mod._probe_hooks_installed(home=home, widget_home=wh) is True
            (home / ".claude" / "settings.json").write_text("{not json")
            assert app_mod._probe_hooks_installed(home=home, widget_home=wh) is False
            (wh / ".compact_marks.jsonl").write_text("{}\n")
            assert app_mod._probe_hooks_installed(home=home, widget_home=wh) is True
        stub.hooks_status = lambda: {"installed": True}  # type: ignore[attr-defined]
        assert app_mod._probe_hooks_installed(home=Path("/nonexistent-home")) is True

        def _raise() -> Any:
            raise RuntimeError("x")

        stub.hooks_status = _raise  # type: ignore[attr-defined]
        assert (
            app_mod._probe_hooks_installed(
                home=Path("/nonexistent-home"), widget_home=Path("/nonexistent")
            )
            is False
        )
    finally:
        if saved_mod is None:
            sys.modules.pop("cc_usage_widget.hooks", None)
        else:
            sys.modules["cc_usage_widget.hooks"] = saved_mod
        if saved_attr is None:
            if hasattr(pkg, "hooks"):
                delattr(pkg, "hooks")
        else:
            pkg.hooks = saved_attr  # type: ignore[attr-defined]


def test_version_gate_and_registry_reader() -> None:
    assert app_mod._account_dialog_off_supported("2.1.337") is True
    assert app_mod._account_dialog_off_supported("2.1.400 (Claude Code)") is True
    assert app_mod._account_dialog_off_supported("2.1.336") is False
    assert app_mod._account_dialog_off_supported("") is False
    assert app_mod._account_dialog_off_supported("garbage") is False
    with tempfile.TemporaryDirectory() as name:
        home = Path(name)
        assert app_mod._registry_claude_version(home) == ""
        reg = home / ".claude" / "sessions"
        reg.mkdir(parents=True)
        (reg / "1.json").write_text(json.dumps({"version": "2.1.300", "cwd": PII_PATH}))
        (reg / "2.json").write_text(json.dumps({"version": "2.1.337"}))
        (reg / "3.json").write_text("{broken")
        assert app_mod._registry_claude_version(home) == "2.1.337"


def test_env_probe_caches_version_and_never_spawns_when_told() -> None:
    clock = [1000.0]
    calls: list[int] = []

    def version() -> str:
        calls.append(1)
        return "2.1.337 (Claude Code)"

    with tempfile.TemporaryDirectory() as name:
        probe = app_mod.OwnershipEnvProbe(
            home=Path(name), clock=lambda: clock[0], version_probe=version
        )
        out = probe()
        assert out["claude_code_version"] == "2.1.337"
        assert out["account_dialog_off_supported"] is True
        assert isinstance(out["shim_active"], bool) and isinstance(out["hooks_installed"], bool)
        probe()
        assert len(calls) == 1, "version is cached inside the TTL"
        clock[0] += app_mod.CLAUDE_VERSION_PROBE_TTL_SECONDS + 1
        probe()
        assert len(calls) == 2
        silent = app_mod.OwnershipEnvProbe(home=Path(name), allow_subprocess=False)
        assert silent()["claude_code_version"] == ""
        assert silent()["account_dialog_off_supported"] is False


def test_sandboxed_hooks_probe_never_leaks_host_settings_and_syncs_min_version() -> None:
    from cc_usage_widget import hooks as hooks_mod

    assert app_mod.ACCOUNT_DIALOG_OFF_MIN_VERSION == hooks_mod.parse_semver(
        hooks_mod.MIN_CLAUDE_CODE_VERSION_ACCOUNT_DIALOG_OFF
    )
    with tempfile.TemporaryDirectory() as name:
        home = Path(name)
        wh = home / "widget-home"
        wh.mkdir()
        settings_path = home / ".claude" / "settings.json"
        # Empty sandbox must report False regardless of what ~/.claude/settings.json has on host.
        assert app_mod._probe_hooks_installed(home=home, widget_home=wh) is False
        probe = app_mod.OwnershipEnvProbe(home=home, widget_home=wh, allow_subprocess=False)
        assert probe()["hooks_installed"] is False
        hooks_mod.install_hooks(settings_path=settings_path, widget_home=wh)
        assert app_mod._probe_hooks_installed(home=home, widget_home=wh) is True
        assert probe()["hooks_installed"] is True
        hooks_mod.uninstall_hooks(settings_path=settings_path, widget_home=wh)
        assert app_mod._probe_hooks_installed(home=home, widget_home=wh) is False
        assert probe()["hooks_installed"] is False


# ---------------------------------------------------------------------------
# 6. Dashboard ownership forensics
# ---------------------------------------------------------------------------


def _sess(pid: int, **kw: Any) -> Any:
    base = dict(
        pid=pid, cwd=PII_PATH, name=PII_EMAIL, session_id=f"uuid-{pid}", pinned=False, owner_slot=None
    )
    base.update(kw)
    return SimpleNamespace(**base)


def _sessions() -> tuple[Any, ...]:
    return (
        _sess(1, pinned=True, owner_slot=3),
        _sess(2, owner_slot=7, awaiting_account_choice=True),
        _sess(3, owner_account_slot=7, owner_slot=2, thinking_dropped=True),
        _sess(4, owner_slot=2, org_shifted=True),
        _sess(5, account_shifted=True, ownership_rereads=3),
        _sess(6, waiting_account_choice=True, ownership_rereads=2),
    )


def test_ownership_summary_counts() -> None:
    summary = dash.ownership_summary(_sessions())
    assert summary["total"] == 6
    assert summary["pinned"] == 1
    assert summary["followers"] == 5
    assert summary["followers_by_owner"] == {7: 2, 2: 1, None: 2}, summary
    assert summary["asking"] == 2
    assert summary["thinking_dropped"] == 1
    assert summary["shifted"] == 2
    assert summary["rereads"] == 5
    assert dash.ownership_summary(_sessions(), rereads=11)["rereads"] == 11
    plain = dash.ownership_summary((SimpleNamespace(pid=1),))  # bare row, all getattr defaults
    assert plain["followers"] == 1 and plain["rereads"] is None


def test_ownership_section_renders_counts_without_pii() -> None:
    html = dash._ownership_section(_sessions(), rereads=4)
    for text in (
        "Pinned",
        "Followers",
        "Asking for account",
        "Thinking dropped",
        "Account/org shifted",
        "Ownership re-reads",
        "#7",
        "#2",
        "unattributed",
    ):
        assert text in html, text
    assert "more than one owner" in html
    for secret in (PII_EMAIL, PII_PATH, "secretperson", "uuid-1", "@"):
        assert secret not in html, secret
    assert dash._ownership_section(()) == ""
    assert "Ownership re-reads" in dash._ownership_section((), rereads=0)


def test_render_dashboard_includes_ownership_section() -> None:
    from cc_usage_widget import accounts as accounts_mod

    doc = dash.render_dashboard(None, None, (), (), now=1_800_000_000.0, sessions=_sessions())
    assert 'id="ownership"' in doc and dash.OWNERSHIP_HEADING.replace("&", "&amp;") in doc
    assert PII_EMAIL not in doc and PII_PATH not in doc
    empty = dash.render_dashboard(None, None, (), (), now=1_800_000_000.0)
    assert 'id="ownership"' not in empty
    with tempfile.TemporaryDirectory() as td:
        proj = Path(td) / "projects" / "slug"
        proj.mkdir(parents=True)
        (proj / "s1.jsonl").write_text(
            json.dumps({"type": "assistant", "isApiErrorMessage": True, "apiError": "stored_login_refused"}) + "\n",
            encoding="utf-8",
        )
        src = accounts_mod.SwapAccountSource(settings={})
        src._projects_dir = Path(td) / "projects"  # type: ignore[attr-defined]
        assert app_mod._ownership_reread_count_of(src) == 1
        wired = dash.render_dashboard(
            None, None, (), (), now=1_800_000_000.0, ownership_rereads=app_mod._ownership_reread_count_of(src)
        )
        assert "Ownership re-reads" in wired


# ===========================================================================
# Belkins panel redesign (ui_overhaul): 5-tab bar, 34 pt command header, honest
# 5h/7d fallback, FREE% stamina polarity, de-duplicated Reset Radar, ownership-
# aware sessions (F5 Restore rule), Settings > Engine row, real AppKit renders.
# ===========================================================================

import dataclasses as _dc  # noqa: E402
import datetime as _dt  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))

from cc_usage_widget import antigravity as agy_mod  # noqa: E402
from cc_usage_widget import belkins_game  # noqa: E402
from cc_usage_widget import card_base  # noqa: E402
from cc_usage_widget import render as render_mod  # noqa: E402
from cc_usage_widget import themes  # noqa: E402
from cc_usage_widget.contracts import VENDOR_CODEX, normalize_settings  # noqa: E402
from cc_usage_widget.themes import belkins as belkins_theme  # noqa: E402

import test_ui_excellence as _uix  # noqa: E402

_RecordingPen = _uix._RecordingPen
UI_NOW = _dt.datetime(2026, 12, 4, 13, 0, tzinfo=_dt.timezone.utc).timestamp()


def _iso(secs_from_now: float) -> str:
    return _dt.datetime.fromtimestamp(UI_NOW + secs_from_now, tz=_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


_SR_FIELDS = {f.name for f in _dc.fields(fleet.SessionRow)}
_SR_FROZEN = bool(getattr(getattr(fleet.SessionRow, "__dataclass_params__", None), "frozen", False))


@_dc.dataclass(frozen=_SR_FROZEN)
class _OwnSess(fleet.SessionRow):
    """``fleet.SessionRow`` plus the Wave-2 ownership attributes (defaults off), so these tests
    run before and after ``phase2_ownership_core`` lands them on the real dataclass."""

    owner_account_slot: Any = None
    account_shifted: bool = False
    awaiting_account_choice: bool = False
    thinking_dropped: bool = False


def _sess_row(pid: int, cwd: str, **kw: Any) -> Any:
    kw.setdefault("status", "busy")
    kw.setdefault("session_id", f"sess-{pid}")
    kw.setdefault("started_at", UI_NOW - 600.0)
    return _OwnSess(pid=pid, cwd=cwd, **kw)


def _claude(slot: int, alias: str, *, active: bool = False, h5: float = 10.0, d7: float = 50.0,
            fable: float | None = 100.0, fable_in: float = 4 * 86400.0) -> AccountRow:
    scoped = (("Fable", fable),) if fable is not None else ()
    return AccountRow(
        slot=slot, alias=alias, email=f"{alias}@example.com", is_active=active, plan_type="max",
        five_hour_pct=h5, seven_day_pct=d7, five_hour_resets_at=_iso(3 * 3600), seven_day_resets_at=_iso(2 * 86400),
        scoped_windows=scoped, scoped_resets_at=((("Fable", _iso(fable_in)),) if fable is not None else ()),
        usage_age_seconds=40.0,
    )


def _hot_mac_capacity() -> Any:
    """The screenshot's Mac: Dia holding 27 GB, a container VM 5 GB, no room for another session,
    thermal pressure heavy (``running hot``)."""
    import test_capacity_ui as _capui
    from cc_usage_widget import capacity as _cap_mod
    from cc_usage_widget.capacity import ToolGroup

    gib = 1024 ** 3
    return replace(
        _capui._cap(runaways=()),
        sampled_at=UI_NOW,
        headroom=0,
        state=_cap_mod.STATE_HEAT,
        reason="The Mac is running hot: thermal pressure is heavy.",
        machine=_capui._machine(thermal="serious"),
        other_apps=(
            ToolGroup(key="app:Dia", label="Dia", kind=_cap_mod.KIND_APP, procs=42, footprint=27 * gib),
            ToolGroup(key="app:Container VM", label="Container VM", kind=_cap_mod.KIND_APP, procs=3, footprint=5 * gib),
        ),
    )


def vlad_fleet_snapshot(*, fallback_field: bool = True, slim: bool | None = True, sessions: Any = None,
                        active_d7: float = 81.0, extra: dict[str, Any] | None = None,
                        with_capacity: bool = True) -> app_mod.UiSnapshot:
    """Vlad's 2026-12-05 screenshot: Fable 100% on every live seat, vlad active at 7d 81%
    (19% free on 5h/7d), 4 Claude + 2 Codex seats locked, 6 live sessions."""
    claude_rows = (
        _claude(1, "vlad", active=True, h5=12.0, d7=active_d7, fable_in=3 * 86400.0),
        _claude(2, "podol", h5=4.0, d7=38.0, fable_in=11 * 3600 + 58 * 60),
        _claude(3, "alexandra.morales", h5=8.0, d7=52.0, fable_in=86400 + 23 * 3600),
        _claude(4, "dev.christina.k", h5=6.0, d7=61.0, fable_in=2 * 86400 + 18 * 3600),
        _claude(5, "maria", h5=3.0, d7=70.0, fable_in=3 * 86400 + 5 * 3600),
        _claude(6, "alex", h5=20.0, d7=88.0, fable_in=3 * 86400 + 9 * 3600),
        _claude(7, "dead-a", h5=0.0, d7=0.0, fable=None),
        _claude(8, "dead-b", h5=0.0, d7=0.0, fable=None),
        _claude(9, "dead-c", h5=0.0, d7=0.0, fable=None),
        _claude(10, "dead-d", h5=0.0, d7=0.0, fable=None),
    )
    notes = {s: "re-login needed \u2014 refresh token dead; log in with Claude Code, then run: cswap add" for s in (7, 8, 9, 10)}
    codex_rows = (
        AccountRow(slot=-1, alias="belkins personal", email="bp@example.com", is_active=True, vendor=VENDOR_CODEX,
                   plan_type="pro", seven_day_pct=9.0, seven_day_resets_at=_iso(3 * 86400), usage_age_seconds=60.0,
                   stale_after_seconds=21600.0, reset_credits_available=2, reset_credits_usable=0),
        AccountRow(slot=-2, alias="vlad", email="vc@example.com", is_active=False, vendor=VENDOR_CODEX, plan_type="pro",
                   seven_day_pct=25.0, seven_day_resets_at=_iso(3 * 86400), usage_age_seconds=60.0,
                   stale_after_seconds=21600.0, reset_credits_available=2, reset_credits_usable=0),
        AccountRow(slot=-3, alias="cdx-old-1", email="c1@example.com", is_active=False, vendor=VENDOR_CODEX, plan_type="pro",
                   attention_note="re-login needed", attention_kind="warn", usage_age_seconds=7200.0),
        AccountRow(slot=-4, alias="cdx-old-2", email="c2@example.com", is_active=False, vendor=VENDOR_CODEX, plan_type="pro",
                   attention_note="re-login needed", attention_kind="warn", usage_age_seconds=7200.0),
    )
    if sessions is None:
        sessions = (
            _sess_row(101, "/Users/dev/usagebar", owner_slot=2, owner_account_slot=2, account_shifted=True,
                      awaiting_account_choice=True, slot=1),
            _sess_row(102, "/Users/dev/belkins-ai", owner_slot=2, owner_account_slot=2, account_shifted=True,
                      thinking_dropped=True, slot=1),
            _sess_row(103, "/Users/dev/docs-site", pinned=True, slot=4, owner_slot=4),
            _sess_row(104, "/Users/dev/api-gateway", pinned=True, slot=3, owner_slot=3),
            _sess_row(105, "/Users/dev/web", pinned=True, slot=2, owner_slot=2),
            _sess_row(106, "/Users/dev/infra", pinned=True, slot=5, owner_slot=5),
        )
    settings: dict[str, Any] = {
        **SETTINGS_DEFAULTS, "menu_theme": "belkins", "belkins_hub_view": "luxury", "antigravity_enabled": True,
        "reset_radar_enabled": True, "dashboard_enabled": True, **(extra or {}),
    }
    if slim is not None:
        settings["belkins_slim_hero"] = slim
    agy = agy_mod.collect_antigravity_snapshot(now=UI_NOW, configured_plan="auto", discover_cli=False, probe_gcp=False)
    cost = SimpleNamespace(
        is_partial=False,
        today=SimpleNamespace(usd=727.0, total_tokens=812_000_000),
        last_7d=SimpleNamespace(usd=9_840.0, total_tokens=0),
        last_30d=SimpleNamespace(usd=41_300.0, total_tokens=0),
    )
    kw: dict[str, Any] = dict(
        capacity=_hot_mac_capacity() if with_capacity else None,
        settings=normalize_settings(settings),
        accounts=claude_rows,
        active=claude_rows[0],
        quota_rows=codex_rows,
        account_notes=notes,
        account_note_kinds={s: "re-login needed" for s in notes},
        autoswitch_enabled=True,
        autoswitch_threshold=85.0,
        autoswitch_models=("Fable",),
        accounts_at=UI_NOW,
        antigravity=agy,
        sessions=tuple(sessions),
        cost=cost,
    )
    snap = app_mod.UiSnapshot(**kw)
    own_fields = {
        "scoped_fallback_models": ("Fable",) if fallback_field else (),
        "shim_active": True,
        "hooks_installed": False,
        "account_dialog_off_supported": True,
        "claude_code_version": "2.1.337",
    }
    have = {f.name for f in _dc.fields(app_mod.UiSnapshot)}
    return replace(snap, **{k: v for k, v in own_fields.items() if k in have})


def _acts(**kw: Any) -> Any:
    """``ThemeActions`` with optional extras (``copy_text``) the theme reads via ``getattr``."""
    fields = {f.name for f in _dc.fields(themes.ThemeActions)}
    acts = themes.ThemeActions(**{k: v for k, v in kw.items() if k in fields})
    for k, v in kw.items():
        if k not in fields:
            object.__setattr__(acts, k, v)
    return acts


class _UiSandbox:
    def __enter__(self) -> "_UiSandbox":
        self._td = tempfile.TemporaryDirectory()
        self._orig_path = belkins_game._shop_save_path
        self._orig_tab = belkins_theme.get_active_tab()
        self._orig_cfg = belkins_theme.get_cfg_subtab()
        self._orig_dex = belkins_theme._DEX_SUBTAB
        belkins_game._shop_save_path = lambda: Path(self._td.name) / "belkins_shop.json"
        belkins_theme._LIVE_SETTINGS.clear()
        belkins_theme._LAST_CFG_NOTE = ""
        belkins_theme.set_active_tab("party")
        return self

    def __exit__(self, *exc: Any) -> None:
        belkins_theme.set_active_tab(self._orig_tab)
        belkins_theme.set_cfg_subtab(self._orig_cfg)
        belkins_theme._DEX_SUBTAB = self._orig_dex
        belkins_theme._LIVE_SETTINGS.clear()
        belkins_theme._LAST_CFG_NOTE = ""
        belkins_game._shop_save_path = self._orig_path
        self._td.cleanup()


def _visible(blocks: list[Any], tab: str) -> list[Any]:
    belkins_theme.set_active_tab(tab)
    return [b for b in blocks if b.is_visible is None or b.is_visible()]


def _by_key(blocks: list[Any], key: str) -> Any:
    return next(b for b in blocks if b.key == key)


def _paint(block: Any) -> Any:
    rp = _RecordingPen()
    block.paint(rp, belkins_theme.W, block.height)
    return rp


class _SymPen(_RecordingPen):
    def __init__(self) -> None:
        super().__init__()
        self.symbols: list[str] = []

    def symbol(self, name: str, *a: Any, **k: Any) -> float:
        self.symbols.append(name)
        return super().symbol(name, *a, **k)


# ---------------------------------------------------------------- fallback ---


def test_fable_fallback_hero_is_calm_amber_19_free_not_red_zero() -> None:
    with _UiSandbox():
        for fallback_field in (True,):  # engine-flagged (the only source: see the test below)
            snap = vlad_fleet_snapshot(fallback_field=fallback_field)
            blocks = belkins_theme.build(snap, UI_NOW, _acts())
            hub = _visible(blocks, "party")
            hero = _paint(_by_key(hub, "belkins-hub-claude-active"))
            drawn = {t["drawn"]: t for t in hero.texts}
            assert "19% free (7d)" in drawn, list(drawn)
            assert drawn["19% free (7d)"]["role"] == "warn_text", drawn["19% free (7d)"]
            assert not any("0% free" == t["drawn"] for t in hero.texts), list(drawn)
            act = next(p for p in hero.pills if p["text"] == "ACTIVE")
            assert act["role"] == "warn_text" and act["bg"] == "belkins_warn_pill", act
            meta = next(t["drawn"] for t in hero.texts if t["drawn"].startswith("7d 81%"))
            assert "Fable 100%" in meta and "next \U0001f513 podol" in meta, meta
            head = _paint(_by_key(hub, "belkins-hub-claude-head"))
            mode = [p for p in head.pills if p["text"] == "5h/7d fallback"]
            assert mode and mode[0]["role"] == "warn_text" and mode[0]["bg"] == "belkins_warn_pill", head.pills
            head_txt = [t["drawn"] for t in head.texts]
            assert "\u00b7  5/10" in head_txt and not any("0/10" in t for t in head_txt), head_txt
            foot = _paint(_by_key(hub, "belkins-hub-claude-attn-grouped"))
            assert any("4 locked \u00b7 re-login recovers Fable" in t["drawn"] for t in foot.texts), foot.texts


def test_the_panel_shows_a_fallback_only_when_the_engine_is_in_one() -> None:
    """Review CONSIDER 5: the same numbers (every Fable seat at 100%, the active seat with 7d
    room) with the engine NOT in fallback (autoswitch off, ``autoswitch.model`` not naming
    Fable, no eligible seat) must not draw the fallback pill or its room: the title reads the
    engine's field, and a panel guess would contradict it."""
    with _UiSandbox():
        snap = vlad_fleet_snapshot(fallback_field=False)
        spec = belkins_theme._claude_spec(app_mod, render_mod, snap, UI_NOW, _acts())
        assert spec is not None and not spec["fallback"] and spec["mode_pill"] is None, spec["mode_pill"]
        hub = _visible(belkins_theme.build(snap, UI_NOW, _acts()), "party")
        head = _paint(_by_key(hub, "belkins-hub-claude-head"))
        assert not [p for p in head.pills if p["text"] == "5h/7d fallback"], head.pills
        hero = _paint(_by_key(hub, "belkins-hub-claude-active"))
        assert not any(t["drawn"] == "19% free (7d)" for t in hero.texts), [t["drawn"] for t in hero.texts]
        # The room the panel draws is the title's room, fallback or not.
        on = vlad_fleet_snapshot(fallback_field=True)
        for one in (snap, on):
            got = belkins_theme._claude_spec(app_mod, render_mod, one, UI_NOW, _acts())
            assert got is not None
            room = app_mod._claude_room(one)
            assert room is not None and f"{room[0]}/{room[1]} room" in str(got["right"]), (room, got["right"])


def test_red_zero_free_only_when_5h_or_7d_itself_is_walled() -> None:
    with _UiSandbox():
        snap = vlad_fleet_snapshot(active_d7=100.0)
        hub = _visible(belkins_theme.build(snap, UI_NOW, _acts()), "party")
        hero = _paint(_by_key(hub, "belkins-hub-claude-active"))
        zero = [t for t in hero.texts if t["drawn"].startswith("0% free")]
        assert zero and zero[0]["role"] == "crit_text", [t["drawn"] for t in hero.texts]


def test_no_fallback_keeps_fable_binding_when_any_fable_seat_has_room() -> None:
    with _UiSandbox():
        snap = vlad_fleet_snapshot(fallback_field=False)
        rows = list(snap.accounts)
        rows[1] = replace(rows[1], scoped_windows=(("Fable", 40.0),))
        snap = replace(snap, accounts=tuple(rows))
        spec = belkins_theme._claude_spec(app_mod, render_mod, snap, UI_NOW,
                                          _acts())
        assert spec is not None and not spec["fallback"] and spec["mode_pill"] is None
        assert spec["hero"]["big"][1] == "Fable", spec["hero"]["big"]


# ---------------------------------------------------------------- polarity ---


def test_stamina_bars_fill_by_free_pct_and_window_bars_by_used_pct() -> None:
    with _UiSandbox():
        snap = vlad_fleet_snapshot()
        blocks = belkins_theme.build(snap, UI_NOW, _acts())
        hub = _visible(blocks, "party")

        def fills(rp: Any, role: str) -> list[float]:
            return [r["w"] for r in rp.rrects if r["role"] == role]

        track_w = (belkins_theme.X1 - 6.0) - (belkins_theme.X0 + 6.0)
        c_hero = _paint(_by_key(hub, "belkins-hub-claude-active"))
        amber = fills(c_hero, "belkins_warn_fill")
        assert amber and abs(amber[0] - 0.19 * track_w) < 1.0, (amber, 0.19 * track_w)
        x_hero = _paint(_by_key(hub, "belkins-hub-codex-active"))
        green = fills(x_hero, "belkins_good_fill")
        assert green and abs(max(green) - 0.91 * track_w) < 1.0, (green, 0.91 * track_w)
        # The expanded Claude-tab hero lists each window by USED% (7d 81% -> 81% filled).
        cl = _visible(blocks, "claude")
        c_full = _paint(_by_key(cl, "belkins-claude-active"))
        used_labels = [t["drawn"] for t in c_full.texts]
        assert "81%" in used_labels and "100%" in used_labels, used_labels


# -------------------------------------------------------------- ownership ---


def test_restore_offered_only_when_every_follower_shares_the_owner() -> None:
    mixed = (
        _sess_row(201, "/Users/dev/alpha", owner_slot=2, account_shifted=True, org_shifted=True, slot=1),
        _sess_row(202, "/Users/dev/beta", owner_slot=5, slot=1),
    )
    unanimous = (
        _sess_row(201, "/Users/dev/alpha", owner_slot=2, account_shifted=True, org_shifted=True, slot=1),
        _sess_row(202, "/Users/dev/beta", owner_slot=2, slot=1),
        _sess_row(203, "/Users/dev/pinned", owner_slot=9, pinned=True, slot=9),  # pinned never blocks
    )
    unattributed = (
        _sess_row(201, "/Users/dev/alpha", owner_slot=2, account_shifted=True, org_shifted=True, slot=1),
        _sess_row(204, "/Users/dev/unknown", owner_slot=None, owner_account_slot=None, slot=1),
    )
    assert belkins_theme._restore_allowed(2, unanimous) and not belkins_theme._restore_allowed(2, mixed)
    assert not belkins_theme._restore_allowed(2, unattributed)
    assert not belkins_theme._restore_allowed(None, unanimous)
    copied: list[str] = []
    switched: list[int] = []
    acts = _acts(switch_to=lambda s: switched.append(s),
                               copy_text=lambda t: (copied.append(t), True)[1])
    with _UiSandbox():
        for sessions, want_restore in ((mixed, False), (unattributed, False), (unanimous, True)):
            snap = vlad_fleet_snapshot(sessions=sessions)
            cl = _visible(belkins_theme.build(snap, UI_NOW, acts), "claude")
            row = _by_key(cl, "belkins-claude-session-dir-0")
            pills = [p["text"] for p in _paint(row).pills]
            assert ("Restore #2" in pills) is want_restore, (want_restore, pills)
            if not want_restore:
                assert "Resume #2" in pills, pills
                row.action()
                assert copied[-1] == "bswap claude 2 -- --resume sess-201", copied
                assert switched == [], switched
                assert "Restore is withheld" in (row.tooltip or ""), row.tooltip
            else:
                assert row.keep_open is False  # a global switch closes the menu
                row.action()
                assert switched and switched[-1] == 2, switched


def test_restore_is_withheld_while_a_registry_record_is_unreadable() -> None:
    """Every follower on the card started as #2, but the fleet pass could not read one registry
    record: that unread session may be a follower of another owner, so the panel must not offer
    the global switch (the governing rule: a reading not made counts as a live follower)."""
    unanimous = (
        _sess_row(211, "/work/orbit", owner_slot=2, account_shifted=True, org_shifted=True, slot=1),
        _sess_row(212, "/work/comet", owner_slot=2, slot=1),
    )
    with _UiSandbox():
        for notes, want_restore in (
            ((), True),
            (("1 session record unreadable \u2014 the fleet may be larger than this",), False),
        ):
            snap = replace(vlad_fleet_snapshot(sessions=unanimous), fleet_notes=notes)
            cl = _visible(belkins_theme.build(snap, UI_NOW, _acts()), "claude")
            pills = [p["text"] for p in _paint(_by_key(cl, "belkins-claude-session-dir-0")).pills]
            assert ("Restore #2" in pills) is want_restore, (notes, pills)


def test_asking_thinking_pinned_follows_badges_and_guard_strip() -> None:
    sessions = (
        _sess_row(301, "/Users/dev/usagebar", owner_slot=2, awaiting_account_choice=True, slot=1),
        _sess_row(302, "/Users/dev/belkins-ai", owner_slot=2, thinking_dropped=True, slot=1),
        _sess_row(303, "/Users/dev/docs-site", pinned=True, slot=4, owner_slot=4),
        _sess_row(304, "/Users/dev/sandbox", owner_slot=2, slot=1),
    )
    with _UiSandbox():
        snap = vlad_fleet_snapshot(sessions=sessions)
        cl = _visible(belkins_theme.build(snap, UI_NOW, _acts(
            pin_session_dir=lambda *_a: None, unpin_session_dir=lambda *_a: None,
            switch_to=lambda _s: None)), "claude")
        want = {
            0: ("ASKING", "warn_text", "belkins_warn_pill"),
            1: ("THINKING", "crit_text", "belkins_crit_pill"),
            2: ("PINNED #4", "belkins_cmm_aqua", "belkins_plan_pill"),
            3: ("FOLLOWS #2", "belkins_plan_text", "belkins_plan_pill"),
        }
        for idx, (lbl, role, bg) in want.items():
            rp = _paint(_by_key(cl, f"belkins-claude-session-dir-{idx}"))
            badge = [p for p in rp.pills if p["text"] == lbl]
            assert badge and badge[0]["role"] == role and badge[0]["bg"] == bg, (idx, rp.pills)
            assert not any(t["clipped"] for t in rp.texts), (idx, rp.texts)
        owners = _paint(_by_key(cl, "belkins-claude-sessions-owners"))
        assert any("3 followers: 3 started as #2" in t["drawn"] and "1 pinned" in t["drawn"] for t in owners.texts), owners.texts
        guard = _paint(_by_key(cl, "belkins-claude-sessions-guard"))
        labels = [t["drawn"] for t in guard.texts]
        assert labels[:3] == ["Shim: ON", "Hooks: OFF", "Dialog: default"], labels
        g_blk = _by_key(cl, "belkins-claude-sessions-guard")
        assert g_blk.height <= 24.0 and callable(g_blk.action)
        g_blk.action()
        assert belkins_theme.get_active_tab() == "config" and belkins_theme.get_cfg_subtab() == "engine"


def test_hub_claude_card_ownership_footer() -> None:
    with _UiSandbox():
        snap = vlad_fleet_snapshot()
        hub = _visible(belkins_theme.build(snap, UI_NOW, _acts()), "party")
        own = _by_key(hub, "belkins-hub-claude-ownership")
        rp = _paint(own)
        assert any(t["drawn"] == "2 followers (#2) \u00b7 4 pinned" for t in rp.texts), rp.texts
        asking = [p for p in rp.pills if p["text"] == "1 asking"]
        assert asking and asking[0]["role"] == "warn_text", rp.pills
        own.action()
        assert belkins_theme.get_active_tab() == "claude"


# ------------------------------------------------------------- Reset Radar ---


def _fake_radar(rec_kind: str = "relogin_capacity") -> Any:
    def ev(alias: str, cd: str, clock: str, secs: float) -> Any:
        return SimpleNamespace(vendor="claude", slot=2, alias=alias, window="Fable", kind="unlock",
                               countdown_label=cd, reset_label=clock, seconds_until=secs, disabled=False,
                               no_fable=False, is_active=False, used_pct=100.0, free_pct=0.0)

    events = (
        ev("podol", "11h 58m", "12:59", 43080.0),
        ev("alexandra.morales", "1d 23h", "Mon 00:59", 169_200.0),
        ev("dev.christina.k", "2d 18h", "Mon 20:00", 237_600.0),
    )
    cap = SimpleNamespace(claude_fable_free_seats=0.0, claude_fable_total_seats=6, claude_locked_relogin_seats=4,
                          claude_next_unlock=events[0], codex_free_seats=1.7, codex_total_seats=2,
                          codex_locked_relogin_seats=2, codex_next_unlock=None, perishable_seats_48h=0.0)
    credits = SimpleNamespace(live_available=4, total_available=4, total_usable=0, accounts=())
    rec = SimpleNamespace(kind=rec_kind, headline="Re-login 6 locked seats (4 Claude, 2 Codex)",
                          detail="4 Claude and 2 Codex seats need re-login.", target_vendor="claude", target_slot=None)
    return SimpleNamespace(events=events, credits=credits, capacity=cap, recommendation=rec)


def test_reset_radar_says_everything_once_and_never_cuts_an_alias() -> None:
    assert belkins_theme._short_alias("alexandra.morales") == "a.morales"
    assert belkins_theme._short_alias("dev.christina.k") == "dev.christina"
    assert belkins_theme._short_alias("podol") == "podol"
    assert belkins_theme._short_alias("someone@example.com") == "someone"
    with _UiSandbox():
        snap = vlad_fleet_snapshot()
        card = belkins_theme._reset_radar_card(_fake_radar(), snap, _acts(), hide_relogin_advisor=True)
        blocks = card.blocks(4.0, 4.0)
        assert not any(b.key.endswith("-advisor") for b in blocks), [b.key for b in blocks]
        texts: list[str] = []
        pills: list[str] = []
        for b in blocks:
            rp = _paint(b)
            assert not any(t["clipped"] for t in rp.texts), (b.key, [t for t in rp.texts if t["clipped"]])
            texts += [t["drawn"] for t in rp.texts]
            pills += [p["text"] for p in rp.pills]
        assert sum("4\u00d7 banked" in t for t in texts + pills) == 1, (texts, pills)
        assert sum("podol" in t for t in texts) == 1, texts
        assert "a.morales" in texts and "dev.christina" in texts, texts
        assert pills.count("\U0001f513") == 3 and "\U0001f513 UNLOCK" not in pills, pills
        ev_tip = next(b for b in blocks if b.key.endswith("-ev-1")).tooltip
        assert "alexandra.morales" in ev_tip and "Mon 00:59" in ev_tip, ev_tip
        # Without provider cards above it (no attention items) the advisor still speaks.
        card2 = belkins_theme._reset_radar_card(_fake_radar(), snap, _acts())
        assert any(b.key.endswith("-advisor") for b in card2.blocks(4.0, 4.0))


def test_hub_radar_drops_relogin_advisor_when_cards_count_locked_seats() -> None:
    with _UiSandbox():
        snap = vlad_fleet_snapshot()
        orig = belkins_theme._fleet_reset_radar
        belkins_theme._fleet_reset_radar = lambda *_a, **_k: _fake_radar()
        try:
            hub = _visible(belkins_theme.build(snap, UI_NOW, _acts()), "party")
        finally:
            belkins_theme._fleet_reset_radar = orig
        keys = [b.key for b in hub]
        assert any("radar" in k for k in keys) and not any(k.endswith("radar-advisor") for k in keys), keys


# ------------------------------------------------- tabs, header, dock, RPG ---


def test_slim_header_is_default_and_its_pills_route_one_click() -> None:
    saved: list[tuple[str, Any]] = []
    acts = _acts(set_setting=lambda k, v: saved.append((k, v)))
    with _UiSandbox():
        snap = vlad_fleet_snapshot(slim=None)
        snap = replace(snap, settings={k: v for k, v in snap.settings.items() if k != "belkins_slim_hero"})
        blocks = belkins_theme.build(snap, UI_NOW, acts)
        head = _by_key(blocks, "belkins-companion-hero")
        assert head.height == 34.0, head.height
        tab_bar = _by_key(blocks, "belkins-tab-bar")
        assert tab_bar.height == 36.0
        lay = belkins_theme._slim_header_layout(belkins_theme._Measure(),
                                                belkins_game.companion_from_snapshot(snap), len(snap.sessions))
        head.on_click_x(sum(lay["lv"]) / 2.0)
        assert belkins_theme.get_active_tab() == "dex" and belkins_theme.get_rpg_view() == "evo"
        head.on_click_x(sum(lay["coins"]) / 2.0)
        assert belkins_theme.get_active_tab() == "shop" and belkins_theme.get_rpg_view() == "vault"
        head.on_click_x(sum(lay["toggle"]) / 2.0)
        assert saved and saved[-1] == ("belkins_slim_hero", False), saved
        rp = _paint(head)
        assert any(p["text"].startswith("Lv.") for p in rp.pills) and any(p["text"].startswith("\u2726 ") for p in rp.pills)
        assert any(t["drawn"] == "6 live" for t in rp.texts), rp.texts
        assert not any(t["clipped"] for t in rp.texts), rp.texts


def test_footer_dock_has_three_clear_buttons_and_gear_owns_settings() -> None:
    refreshed: list[int] = []
    acts = _acts(refresh=lambda: refreshed.append(1))
    with _UiSandbox():
        blocks = belkins_theme.build(vlad_fleet_snapshot(), UI_NOW, acts)
        dock = _by_key(blocks, "belkins-footer-dock")
        sp = _SymPen()
        dock.paint(sp, belkins_theme.W, dock.height)
        assert "square.grid.2x2.fill" not in sp.symbols, sp.symbols
        assert [s for s in sp.symbols if s in ("arrow.clockwise", "gearshape.fill", "power")] == [
            "arrow.clockwise", "gearshape.fill", "power"]
        btn, gap = 26.0, 5.0
        r0 = belkins_theme.W - belkins_theme.CARD_X - 3 * btn - 2 * gap
        dock.on_click_x(r0 + btn / 2.0)
        assert refreshed == [1]
        dock.on_click_x(r0 + btn + gap + btn / 2.0)
        assert belkins_theme.get_active_tab() == "config"
        lit = _paint(dock)
        assert any(r["role"] == "belkins_tab_active_glass" for r in lit.rrects), "gear must read as the active view"
        dock.on_click_x(r0 + btn + gap + btn / 2.0)
        assert belkins_theme.get_active_tab() == "party"


def test_rpg_switcher_reaches_evo_trophies_and_vault_in_one_click() -> None:
    with _UiSandbox():
        blocks = belkins_theme.build(vlad_fleet_snapshot(), UI_NOW, _acts())
        belkins_theme.set_rpg_view("evo")
        dex = _visible(blocks, "dex")
        assert dex[2].key.startswith("belkins-dex-subtabs-"), [b.key for b in dex[:4]]
        sw = dex[2]
        seg = belkins_theme._rpg_seg_w()
        sw.on_click_x(belkins_theme.X0 + 2 * (seg + 1.0) + seg / 2.0)
        assert belkins_theme.get_active_tab() == "shop"
        shop = _visible(blocks, "shop")
        shop_sw = next(b for b in shop if b.key.startswith("belkins-shop-rpg-switch-"))
        shop_sw.on_click_x(belkins_theme.X0 + seg + 1.0 + seg / 2.0)
        assert belkins_theme.get_active_tab() == "dex" and belkins_theme.get_rpg_view() == "trophies"
        shop_sw.on_click_x(belkins_theme.X0 + seg / 2.0)
        assert belkins_theme.get_rpg_view() == "evo"
        for tab in ("dex", "shop"):
            for b in _visible(blocks, tab):
                if b.paint is not None:
                    assert not any(t["clipped"] for t in _paint(b).texts), (tab, b.key)


def test_settings_engine_ownership_row_fits_580pt() -> None:
    copied: list[str] = []
    saved: list[tuple[str, Any]] = []
    acts = _acts(set_setting=lambda k, v: saved.append((k, v)),
                               copy_text=lambda t: (copied.append(t), True)[1])
    with _UiSandbox():
        blocks = belkins_theme.build(vlad_fleet_snapshot(), UI_NOW, acts)
        belkins_theme.set_cfg_subtab("engine")
        eng = _visible(blocks, "config")
        assert sum(b.height for b in eng) <= 580.0, sum(b.height for b in eng)
        bar = _by_key(eng, "belkins-cfg-ownership-bar")
        rp = _paint(bar)
        drawn = [t["drawn"] for t in rp.texts]
        assert "OWNERSHIP & ISOLATION" in drawn and "Shim: ON" in drawn and "Hooks: OFF" in drawn and "AcctDlg: ON" in drawn, drawn
        assert not any(t["clipped"] for t in rp.texts), rp.texts
        seg = (belkins_theme.W_INNER - 8.0) / 3.0
        bar.on_click_x(belkins_theme.X0 + seg / 2.0)
        assert copied[-1] == "bswap shim off", copied
        bar.on_click_x(belkins_theme.X0 + seg + 4.0 + seg / 2.0)
        assert copied[-1] == "bswap hooks on", copied
        bar.on_click_x(belkins_theme.X0 + 2 * (seg + 4.0) + seg / 2.0)
        assert ("account_dialog_off", True) in saved, saved
        belkins_theme.set_cfg_subtab("display")
        assert sum(b.height for b in _visible(blocks, "config")) <= 580.0


# --------------------------------------------------------- real AppKit pass ---


def test_appkit_render_hub_and_claude_zero_clip_dark_and_light() -> None:
    """Every visible block of the redesigned Hub and Claude tabs, painted by the real AppKit
    Pen into an offscreen image in both appearances: no text is cut, Hub stays <= 760 pt."""
    assert card_base.available(), "AppKit required"
    from AppKit import NSAppearance, NSAppearanceNameAqua, NSAppearanceNameDarkAqua, NSImage

    cut: list[tuple[str, str, str, str]] = []

    class _FitPen(card_base.Pen):
        def text(self, s: str, x: float, y: float, size: float, weight: Any = "regular", role: Any = "label",
                 *, maxw: float | None = None, **k: Any) -> float:
            if maxw is not None:
                f = self.fit(s, size, weight, maxw, mono=k.get("mono", False), code=k.get("code", False),
                             kern=k.get("kern"), rounded=k.get("rounded", False))
                if f != s and "\u2026" in f:
                    cut.append((self._tag, s, f, str(maxw)))
            return super().text(s, x, y, size, weight, role, maxw=maxw, **k)

    with _UiSandbox(), tempfile.TemporaryDirectory() as out:
        snap = vlad_fleet_snapshot()
        blocks = belkins_theme.build(snap, UI_NOW, _acts())
        for dark in (True, False):
            appearance = NSAppearance.appearanceNamed_(NSAppearanceNameDarkAqua if dark else NSAppearanceNameAqua)
            for tab in ("party", "claude"):
                vis = _visible(blocks, tab)
                if tab == "party":
                    assert sum(b.height for b in vis) <= 760.0, sum(b.height for b in vis)

                def work(vis: list[Any] = vis, tab: str = tab) -> None:
                    for b in vis:
                        if b.paint is None:
                            continue
                        img = NSImage.alloc().initWithSize_((card_base.W, b.height))
                        img.lockFocus()
                        try:
                            pen = _FitPen(False)
                            pen._tag = f"{'dark' if dark else 'light'}/{tab}/{b.key}"
                            b.paint(pen, card_base.W, b.height)
                        finally:
                            img.unlockFocus()

                appearance.performAsCurrentDrawingAppearance_(work)
                w, h = card_base.render_png(_visible(blocks, tab), Path(out) / f"{tab}-{dark}.png", dark=dark)
                assert w == int(card_base.W * 2) and h > 400, (w, h)
    assert not cut, cut


def _tests() -> list[tuple[str, Any]]:
    items = [(n, o) for n, o in globals().items() if n.startswith("test_") and callable(o)]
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
