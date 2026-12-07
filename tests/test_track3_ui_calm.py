"""Track 3 verification: Live v1.6.2 UI Calm-Down, Codex Auto-Switch Parity,
Setup Readiness surface, worker-only probes, HTML Command Center parity, and
real AppKit Dark & Light zero-clip rendering.

Run directly::

    PY=~/.local/share/uv/tools/claude-swap/bin/python
    CC_USAGE_WIDGET_NO_REVEAL=1 $PY tests/test_track3_ui_calm.py
"""

from __future__ import annotations

import dataclasses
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
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")

import cc_usage_widget as pkg  # noqa: E402
from cc_usage_widget import app as app_mod  # noqa: E402
from cc_usage_widget import card_base  # noqa: E402
from cc_usage_widget import dashboard as dash  # noqa: E402
from cc_usage_widget import fleet  # noqa: E402
from cc_usage_widget import themes  # noqa: E402
from cc_usage_widget.contracts import SETTINGS_DEFAULTS, VENDOR_CODEX, AccountRow  # noqa: E402
from cc_usage_widget.themes import belkins as belkins_theme  # noqa: E402

import test_ui_redesign_ownership as own_t  # noqa: E402

UI_NOW = own_t.UI_NOW
_UiSandbox = own_t._UiSandbox
_acts = own_t._acts
_by_key = own_t._by_key
_paint = own_t._paint
_sess_row = own_t._sess_row
_visible = own_t._visible


# ---------------------------------------------------------------------------
# 1. UiSnapshot contract & ordering
# ---------------------------------------------------------------------------


def test_snapshot_track3_defaults_and_control_tail_order() -> None:
    snap = app_mod.UiSnapshot()
    assert snap.active_stale_held_followers == 0
    assert snap.memory_gate_installed is False
    assert snap.codex_autoswitch_enabled is False
    tail = [f.name for f in dataclasses.fields(app_mod.UiSnapshot)][-9:]
    assert tail == [
        "control", "worktrees", "queue", "apps", "needs", "vendors", "mcp", "tuning", "containers"
    ], tail


# ---------------------------------------------------------------------------
# 2. Worker probes & defensive Track 1/2 wiring (zero main-thread I/O)
# ---------------------------------------------------------------------------


def test_stale_held_followers_defensive_reader_and_worker_publish() -> None:
    assert app_mod._active_stale_held_followers_of(None) == 0
    assert app_mod._active_stale_held_followers_of(SimpleNamespace()) == 0
    assert app_mod._active_stale_held_followers_of(SimpleNamespace(active_stale_held_followers=lambda: 4)) == 4
    assert app_mod._active_stale_held_followers_of(SimpleNamespace(active_stale_held_followers=lambda: -2)) == 0
    assert app_mod._active_stale_held_followers_of(SimpleNamespace(active_stale_held_followers=lambda: True)) == 0

    def _boom() -> int:
        raise RuntimeError("boom")

    assert app_mod._active_stale_held_followers_of(SimpleNamespace(active_stale_held_followers=_boom)) == 0

    accounts = own_t._Accounts(own_t._fable_fleet())
    accounts.active_stale_held_followers = lambda: 5  # type: ignore[attr-defined]
    published: list[Any] = []
    worker = own_t._worker(accounts, published)
    worker._settings = lambda: {**SETTINGS_DEFAULTS, "codex_autoswitch_enabled": True}  # type: ignore[assignment]
    worker._run_accounts_job(force=False)
    snap = published[-1]
    assert snap.active_stale_held_followers == 5, snap.active_stale_held_followers
    assert snap.codex_autoswitch_enabled is True, snap.codex_autoswitch_enabled


def test_memory_gate_probe_sandboxed_cached_and_hooks_optional() -> None:
    saved_mod = sys.modules.get("cc_usage_widget.hooks")
    saved_attr = getattr(pkg, "hooks", None)
    stub = types.ModuleType("cc_usage_widget.hooks")
    sys.modules["cc_usage_widget.hooks"] = stub
    pkg.hooks = stub  # type: ignore[attr-defined]
    try:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            wh = home / "wh"
            wh.mkdir()
            # Inline fallback when hooks.memory_gate_status is absent
            assert app_mod._probe_memory_gate_installed(home=home, widget_home=wh) is False
            (home / ".claude").mkdir()
            (home / ".claude" / "settings.json").write_text(
                json.dumps({"hooks": {"PreToolUse": [{"hooks": [{"command": "echo hi"}]}]}}),
                encoding="utf-8",
            )
            assert app_mod._probe_memory_gate_installed(home=home, widget_home=wh) is False
            (home / ".claude" / "settings.json").write_text(
                json.dumps(
                    {
                        "hooks": {
                            "PreToolUse": [
                                {
                                    "matcher": "Agent|Task",
                                    "hooks": [
                                        {
                                            "type": "command",
                                            "command": "python3 -I ~/.claude/cc-usage-widget/tools/agent_memory_gate.py",
                                        }
                                    ],
                                }
                            ]
                        }
                    }
                ),
                encoding="utf-8",
            )
            assert app_mod._probe_memory_gate_installed(home=home, widget_home=wh) is True

            # OwnershipEnvProbe exposes memory_gate_installed and caches via worker TTL
            probe = app_mod.OwnershipEnvProbe(home=home, widget_home=wh, allow_subprocess=False)
            out = probe()
            assert out["memory_gate_installed"] is True, out

            # Prefers hooks.memory_gate_status(settings_path=...) when present
            seen_paths: list[Any] = []

            def _status(settings_path: Any = None) -> dict[str, Any]:
                seen_paths.append(settings_path)
                return {"installed": False}

            stub.memory_gate_status = _status  # type: ignore[attr-defined]
            assert app_mod._probe_memory_gate_installed(home=home, widget_home=wh) is False
            assert seen_paths == [home / ".claude" / "settings.json"], seen_paths

            # Worker caches memory_gate_installed under OWNERSHIP_ENV_REFRESH_SECONDS
            accounts = own_t._Accounts(own_t._fable_fleet())
            published: list[Any] = []
            worker = own_t._worker(accounts, published)
            calls: list[int] = []

            def _env_probe() -> dict[str, Any]:
                calls.append(1)
                return {
                    "shim_active": True,
                    "hooks_installed": True,
                    "memory_gate_installed": True,
                    "account_dialog_off_supported": True,
                    "claude_code_version": "2.1.337",
                    "setup_readiness_score": 4,
                    "setup_readiness_total": 6,
                }

            worker.attach_ownership_env_probe(_env_probe)
            worker._run_accounts_job(force=False)
            worker._run_accounts_job(force=False)
            assert len(calls) == 1, calls
            assert published[-1].memory_gate_installed is True
            # The readiness score rides on the snapshot as a number, never as a bool.
            assert (published[-1].setup_readiness_score, published[-1].setup_readiness_total) == (4, 6), (
                published[-1].setup_readiness_score,
                published[-1].setup_readiness_total,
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


def test_codex_autoswitch_calls_evaluate_codex_autoswitch_when_present() -> None:
    active = AccountRow(
        slot=-1, alias="codex-a", email="a@example.com", vendor=VENDOR_CODEX, is_active=True, seven_day_pct=100.0
    )
    spare = AccountRow(
        slot=-2, alias="codex-b", email="b@example.com", vendor=VENDOR_CODEX, is_active=False, seven_day_pct=12.0
    )
    refreshed = (
        replace(active, is_active=False),
        replace(spare, is_active=True),
    )
    published: list[Any] = []
    worker = app_mod.BackgroundWorker(
        publish=published.append,
        snapshot=app_mod.UiSnapshot(settings={**SETTINGS_DEFAULTS, "codex_autoswitch_enabled": True}),
        accounts=None,
        sources=(),
    )
    worker._settings = lambda: {  # type: ignore[assignment]
        **SETTINGS_DEFAULTS,
        "codex_autoswitch_enabled": True,
        "codex_tracking_enabled": True,
    }
    collect_calls = [0]

    def _collect() -> tuple[AccountRow, ...]:
        collect_calls[0] += 1
        return (active, spare) if collect_calls[0] == 1 else refreshed

    worker._collect_quota_rows = _collect  # type: ignore[method-assign]
    forced: list[bool] = []
    worker._force_sources_due = lambda: forced.append(True)  # type: ignore[method-assign]
    worker._codex_aliases = (0.0, {"/work/.codex": "codex-a"}, 100.0)

    eval_calls: list[dict[str, Any]] = []

    def _fake_eval(
        rows: Any = (),
        *,
        settings: Any = None,
        accounts_dir: Any = None,
        registry_path: Any = None,
        live_sessions: Any = None,
    ) -> Any:
        eval_calls.append(
            {
                "rows": rows,
                "settings": settings,
                "accounts_dir": accounts_dir,
                "registry_path": registry_path,
                "live_sessions": live_sessions,
            }
        )
        return SimpleNamespace(switched=True, target_alias="codex-b", reason="weekly cap reached")

    orig_eval = app_mod.evaluate_codex_autoswitch
    app_mod.evaluate_codex_autoswitch = _fake_eval  # type: ignore[assignment]
    try:
        worker._last_codex_autoswitch_at = -1e9
        worker._run_accounts_job(force=False)
        assert len(eval_calls) == 1, eval_calls
        assert forced == [True], forced
        assert worker._codex_aliases is None, "switch must invalidate cached Codex aliases"
        assert published and published[-1].quota_rows == refreshed
        assert published[-1].codex_autoswitch_enabled is True
    finally:
        app_mod.evaluate_codex_autoswitch = orig_eval  # type: ignore[assignment]


def test_set_setting_from_theme_syncs_codex_autoswitch_optimistically() -> None:
    app = app_mod.CCUsageWidgetApp()
    try:
        app._is_menu_tracking = lambda: True  # type: ignore[method-assign]
        submitted: list[tuple[str, Any]] = []
        app._worker.submit = lambda name, payload=None: submitted.append((name, payload))  # type: ignore[method-assign]
        assert app.snapshot().codex_autoswitch_enabled is False
        app._set_setting_from_theme("codex_autoswitch_enabled", True)
        assert app.snapshot().codex_autoswitch_enabled is True
        assert app.snapshot().settings["codex_autoswitch_enabled"] is True
        assert (app_mod._CMD_SET_SETTING, ("codex_autoswitch_enabled", True)) in submitted
    finally:
        app._running = False
        app._worker.stop(timeout=2.0)


# ---------------------------------------------------------------------------
# 3. Codex Auto-Switch Pill Parity (Hub + Codex Tab)
# ---------------------------------------------------------------------------


def test_codex_autoswitch_pill_parity_hub_and_tab_toggle() -> None:
    saved: list[tuple[str, Any]] = []
    acts = _acts(set_setting=lambda k, v: saved.append((k, v)), switch_codex=lambda _t: None)
    with _UiSandbox():
        # OFF state: subtle Auto OFF pill on BOTH Hub Codex card & Codex tab header
        snap_off = own_t.vlad_fleet_snapshot(extra={"codex_autoswitch_enabled": False})
        snap_off = replace(snap_off, codex_autoswitch_enabled=False)
        blocks_off = belkins_theme.build(snap_off, UI_NOW, acts)
        hub_off = _visible(blocks_off, "party")
        cdx_off = _visible(blocks_off, "codex")
        for blk_key, vis in (("belkins-hub-codex-head", hub_off), ("belkins-codex-head", cdx_off)):
            head = _by_key(vis, blk_key)
            rp = _paint(head)
            auto_pills = [p for p in rp.pills if "Auto" in p["text"]]
            assert auto_pills and auto_pills[0]["text"] == "Auto OFF", (blk_key, rp.pills)
            assert auto_pills[0]["role"] == "belkins_cmm_sub"
            assert auto_pills[0]["bg"] == "belkins_plan_pill"

        # Clicking the Hub Codex pill toggles codex_autoswitch_enabled ON live & keeps popover open
        hub_head = _by_key(hub_off, "belkins-hub-codex-head")
        hub_rp = _paint(hub_head)
        pill = next(p for p in hub_rp.pills if p["text"] == "Auto OFF")
        hub_head.on_click_x((pill["x0"] + pill["x1"]) / 2.0)
        assert saved and saved[-1] == ("codex_autoswitch_enabled", True), saved
        assert belkins_theme._LAST_CFG_NOTE == "Codex Auto: ON ✓", belkins_theme._LAST_CFG_NOTE
        assert hub_head.keep_open is True
        rp_after = _paint(hub_head)
        on_pills = [p for p in rp_after.pills if p["text"] == "⚡ Auto"]
        assert on_pills and on_pills[0]["role"] == "good_text" and on_pills[0]["bg"] == "belkins_good_pill", rp_after.pills
        # A second click turns it off again, and the note says so.
        hub_head.on_click_x((on_pills[0]["x0"] + on_pills[0]["x1"]) / 2.0)
        assert saved[-1] == ("codex_autoswitch_enabled", False), saved
        assert belkins_theme._LAST_CFG_NOTE == "Codex Auto: OFF", belkins_theme._LAST_CFG_NOTE

        # ON state from snapshot: emerald ⚡ Auto pill on BOTH Hub & Codex tab
        snap_on = replace(
            own_t.vlad_fleet_snapshot(extra={"codex_autoswitch_enabled": True}),
            codex_autoswitch_enabled=True,
        )
        blocks_on = belkins_theme.build(snap_on, UI_NOW, acts)
        for blk_key, tab in (("belkins-hub-codex-head", "party"), ("belkins-codex-head", "codex")):
            vis = _visible(blocks_on, tab)
            rp = _paint(_by_key(vis, blk_key))
            auto_pills = [p for p in rp.pills if p["text"] == "⚡ Auto"]
            assert auto_pills and auto_pills[0]["role"] == "good_text" and auto_pills[0]["bg"] == "belkins_good_pill", (blk_key, rp.pills)
            assert not any(t["clipped"] for t in rp.texts), (blk_key, rp.texts)


# ---------------------------------------------------------------------------
# 4. Alert Calmness (>= 3 affected sessions) & 429 Stale-Hold Caption
# ---------------------------------------------------------------------------


def _noisy_sessions(*, mixed_owners: bool = False) -> tuple[Any, ...]:
    """6 shifted, 3 asking, 1 thinking-dropped across 6 folders (+ 1 pinned)."""
    o2 = 5 if mixed_owners else 2
    return (
        _sess_row(401, "/Users/dev/usagebar", owner_slot=2, owner_account_slot=2, account_shifted=True, awaiting_account_choice=True, slot=1),
        _sess_row(402, "/Users/dev/belkins-ai", owner_slot=2, owner_account_slot=2, account_shifted=True, awaiting_account_choice=True, slot=1),
        _sess_row(403, "/Users/dev/lead-engine", owner_slot=2, owner_account_slot=2, account_shifted=True, awaiting_account_choice=True, slot=1),
        _sess_row(404, "/Users/dev/folderly-core", owner_slot=o2, owner_account_slot=o2, account_shifted=True, thinking_dropped=True, slot=1),
        _sess_row(405, "/Users/dev/api-gateway", owner_slot=o2, owner_account_slot=o2, account_shifted=True, slot=1),
        _sess_row(406, "/Users/dev/web-app", owner_slot=o2, owner_account_slot=o2, account_shifted=True, slot=1),
        _sess_row(407, "/Users/dev/docs-site", pinned=True, slot=4, owner_slot=4),
    )


def test_alert_calmness_banner_collapses_red_noise_and_routes_actions() -> None:
    switched: list[int] = []
    copied: list[str] = []
    acts = _acts(switch_to=lambda s: switched.append(s), copy_text=lambda t: (copied.append(t), True)[1])
    with _UiSandbox():
        # Unanimous owner (#2) -> banner offers Restore #2 and rows have ZERO red crit pills
        snap = own_t.vlad_fleet_snapshot(sessions=_noisy_sessions(mixed_owners=False))
        cl = _visible(belkins_theme.build(snap, UI_NOW, acts), "claude")
        banner = _by_key(cl, "belkins-claude-sessions-calm-banner")
        rp_b = _paint(banner)
        drawn_b = [t["drawn"] for t in rp_b.texts]
        assert any("6 shifted · 3 asking · 1 thinking" in t for t in drawn_b), drawn_b
        assert any("Restore #2" in t and "bswap setup" in t for t in drawn_b), drawn_b
        assert any(p["text"] == "Restore #2" for p in rp_b.pills), rp_b.pills
        assert not any(t["clipped"] for t in rp_b.texts), rp_b.texts

        # Rows must be calm: zero screaming red belkins_crit_pill badges on affected rows
        row_blocks = [b for b in cl if b.key.startswith("belkins-claude-session-dir-")]
        assert len(row_blocks) == 7
        for rb in row_blocks:
            rp_r = _paint(rb)
            assert not any(p["bg"] == "belkins_crit_pill" for p in rp_r.pills), (rb.key, rp_r.pills)
            assert not any(t["clipped"] for t in rp_r.texts), (rb.key, rp_r.texts)

        # Clicking unanimous banner triggers Restore #2
        assert banner.keep_open is False
        banner.action()
        assert switched == [2], switched

        # Mixed owners -> Restore withheld; banner offers bswap setup & copies it on click
        snap_mix = own_t.vlad_fleet_snapshot(sessions=_noisy_sessions(mixed_owners=True))
        cl_mix = _visible(belkins_theme.build(snap_mix, UI_NOW, acts), "claude")
        banner_mix = _by_key(cl_mix, "belkins-claude-sessions-calm-banner")
        rp_bm = _paint(banner_mix)
        assert any(p["text"] == "bswap setup" for p in rp_bm.pills), rp_bm.pills
        assert banner_mix.keep_open is True
        banner_mix.action()
        assert copied and copied[-1] == "bswap setup", copied


def test_stale_held_followers_caption_shows_in_claude_tab_only() -> None:
    with _UiSandbox():
        snap = replace(own_t.vlad_fleet_snapshot(), active_stale_held_followers=3)
        blocks = belkins_theme.build(snap, UI_NOW, _acts())
        # Hub stays <= 760pt and calm
        hub = _visible(blocks, "party")
        assert sum(b.height for b in hub) <= 760.0
        # The compact hub hero never draws the caption (it would overlap its other lines). A status
        # note on the active seat is what makes the compact hero draw its full body, so set one.
        snap_note = replace(
            snap, account_notes={1: "Usage reading is stale"}, account_note_kinds={1: "warn"}
        )
        hub_note = _visible(belkins_theme.build(snap_note, UI_NOW, _acts()), "party")
        rp_hub = _paint(_by_key(hub_note, "belkins-hub-claude-active"))
        assert any(t["drawn"].startswith("⚠") for t in rp_hub.texts), rp_hub.texts  # the status line
        assert not any("Usage API 429" in t["drawn"] for t in rp_hub.texts), rp_hub.texts
        # Claude tab hero renders the calm 429 hold caption + tooltip
        cl = _visible(blocks, "claude")
        hero_blk = _by_key(cl, "belkins-claude-active")
        rp = _paint(hero_blk)
        assert any("Usage API 429 — holding switch for 3 followers" in t["drawn"] for t in rp.texts), rp.texts
        assert "Usage API 429 — holding switch for 3 followers" in (hero_blk.tooltip or "")
        assert not any(t["clipped"] for t in rp.texts), rp.texts

        # Zero held followers -> caption absent
        snap0 = replace(own_t.vlad_fleet_snapshot(), active_stale_held_followers=0)
        cl0 = _visible(belkins_theme.build(snap0, UI_NOW, _acts()), "claude")
        rp0 = _paint(_by_key(cl0, "belkins-claude-active"))
        assert not any("Usage API 429" in t["drawn"] for t in rp0.texts), rp0.texts


# ---------------------------------------------------------------------------
# 5. Zero-Clutter Setup Readiness Row in Settings > Engine (<= 580pt)
# ---------------------------------------------------------------------------


def test_settings_engine_setup_readiness_incomplete_and_complete_fit_580pt() -> None:
    copied: list[str] = []
    acts = _acts(copy_text=lambda t: (copied.append(t), True)[1])
    with _UiSandbox():
        # Incomplete by the shared score, even with every switch the row used to judge ON
        snap_inc = replace(
            own_t.vlad_fleet_snapshot(extra={"codex_autoswitch_enabled": True}),
            shim_active=True,
            hooks_installed=True,
            memory_gate_installed=True,
            codex_autoswitch_enabled=True,
            setup_readiness_score=4,
            setup_readiness_total=6,
        )
        blocks_inc = belkins_theme.build(snap_inc, UI_NOW, acts)
        belkins_theme.set_cfg_subtab("engine")
        eng_inc = _visible(blocks_inc, "config")
        assert sum(b.height for b in eng_inc) <= 580.0, sum(b.height for b in eng_inc)
        row_inc = _by_key(eng_inc, "belkins-cfg-setup-readiness")
        rp_inc = _paint(row_inc)
        txt_inc = [t["drawn"] for t in rp_inc.texts]
        assert "Setup:" in txt_inc and "4/6 recommended active" in txt_inc, txt_inc
        assert not any("All protections active" in t for t in txt_inc), txt_inc
        assert not any("Codex Auto" in t for t in txt_inc), txt_inc
        assert "Setup readiness: 4/6 recommended protections active" in (row_inc.tooltip or "")
        assert any(p["text"] == "bswap setup" for p in rp_inc.pills), rp_inc.pills
        assert not any(t["clipped"] for t in rp_inc.texts), rp_inc.texts
        row_inc.action()
        assert copied and copied[-1] == "bswap setup", copied

        # Complete by the score; Codex Auto OFF (optional) does not lower it
        snap_ok = replace(
            own_t.vlad_fleet_snapshot(extra={"codex_autoswitch_enabled": False}),
            shim_active=True,
            hooks_installed=True,
            memory_gate_installed=True,
            codex_autoswitch_enabled=False,
            setup_readiness_score=6,
            setup_readiness_total=6,
        )
        blocks_ok = belkins_theme.build(snap_ok, UI_NOW, acts)
        belkins_theme.set_cfg_subtab("engine")
        eng_ok = _visible(blocks_ok, "config")
        assert sum(b.height for b in eng_ok) <= 580.0, sum(b.height for b in eng_ok)
        row_ok = _by_key(eng_ok, "belkins-cfg-setup-readiness")
        rp_ok = _paint(row_ok)
        txt_ok = [t["drawn"] for t in rp_ok.texts]
        assert any("✓ All protections active" in t for t in txt_ok), txt_ok
        assert any(p["text"] == "6/6" for p in rp_ok.pills), rp_ok.pills
        assert not any(p["text"] == "bswap setup" for p in rp_ok.pills), rp_ok.pills
        assert not any(t["clipped"] for t in rp_ok.texts), rp_ok.texts

        # Not probed yet: no verdict either way
        snap_new = replace(own_t.vlad_fleet_snapshot(), setup_readiness_score=0, setup_readiness_total=0)
        blocks_new = belkins_theme.build(snap_new, UI_NOW, acts)
        belkins_theme.set_cfg_subtab("engine")
        rp_new = _paint(_by_key(_visible(blocks_new, "config"), "belkins-cfg-setup-readiness"))
        txt_new = [t["drawn"] for t in rp_new.texts]
        assert "not checked yet" in txt_new and not any("All protections" in t for t in txt_new), txt_new


# ---------------------------------------------------------------------------
# 6. HTML Command Center Setup Readiness Parity (Zero PII)
# ---------------------------------------------------------------------------


def test_dashboard_setup_readiness_badges_zero_pii_and_worker_wiring() -> None:
    readiness_partial = {
        "shim_active": True,
        "hooks_installed": False,
        "memory_gate_installed": True,
        "codex_autoswitch_enabled": True,
        "account_dialog_off": False,
        "score": 4,
        "total": 6,
        "secret_email": own_t.PII_EMAIL,
        "secret_path": own_t.PII_PATH,
    }
    doc = dash.render_dashboard(
        None,
        None,
        (),
        (),
        now=UI_NOW,
        sessions=own_t._sessions(),
        setup_readiness=readiness_partial,
    )
    assert 'id="ownership"' in doc
    for needle in (
        "Setup Readiness",
        "Shim: ON",
        "Hooks: OFF",
        "Memory Gate: ON",
        "Codex Auto (optional): ON",
        "Dialog Off: OFF",
        "4/6 active · Run bswap setup to enable missing protections",
    ):
        assert needle in doc, needle
    assert "All protections active" not in doc
    for secret in (own_t.PII_EMAIL, own_t.PII_PATH, "secretperson", "uuid-1"):
        assert secret not in doc, secret

    # The verdict follows the score, not the badges: every badge ON at 5/6 is not "all active"
    doc_five = dash.render_dashboard(
        None,
        None,
        (),
        (),
        now=UI_NOW,
        setup_readiness={
            "shim_active": True,
            "hooks_installed": True,
            "memory_gate_installed": True,
            "codex_autoswitch_enabled": True,
            "score": 5,
            "total": 6,
        },
    )
    assert "All protections active" not in doc_five
    assert "5/6 active · Run bswap setup to enable missing protections" in doc_five

    # 6/6 with Codex Auto OFF: still all active (Codex auto-switch is optional)
    doc_ok = dash.render_dashboard(
        None,
        None,
        (),
        (),
        now=UI_NOW,
        setup_readiness={
            "shim_active": True,
            "hooks_installed": True,
            "memory_gate_installed": True,
            "codex_autoswitch_enabled": False,
            "account_dialog_off": True,
            "score": 6,
            "total": 6,
        },
    )
    assert 'id="ownership"' in doc_ok
    assert "All protections active · 6/6" in doc_ok
    assert "Run bswap setup" not in doc_ok
    assert "Codex Auto (optional): OFF" in doc_ok
    assert "Dialog Off: ON" in doc_ok

    # Not probed yet (no score): no verdict either way
    doc_new = dash.render_dashboard(
        None, None, (), (), now=UI_NOW,
        setup_readiness={"shim_active": True, "hooks_installed": True, "memory_gate_installed": True},
    )
    assert "All protections active" not in doc_new
    assert "Run bswap doctor to check setup" in doc_new
    assert "own-readiness-status own-readiness-warn" in doc_new  # amber, never the green of "all active"

    # Backward compatibility: without sessions, rereads, or setup_readiness, section stays absent
    empty = dash.render_dashboard(None, None, (), (), now=UI_NOW)
    assert 'id="ownership"' not in empty

    # Worker _open_dashboard passes the snapshot's score and the live settings to build_dashboard
    with tempfile.TemporaryDirectory() as td:
        snap = replace(
            own_t.vlad_fleet_snapshot(extra={"codex_autoswitch_enabled": True, "account_dialog_off": False}),
            shim_active=True,
            hooks_installed=True,
            memory_gate_installed=True,
            codex_autoswitch_enabled=True,
            setup_readiness_score=6,
            setup_readiness_total=6,
        )
        worker = app_mod.BackgroundWorker(
            publish=lambda _s: None,
            snapshot=snap,
            accounts=None,
            rollups=SimpleNamespace(path=Path(td) / "rollups.json"),
            sources=(),
        )
        worker._open_dashboard()
        html = (Path(td) / "dashboard.html").read_text(encoding="utf-8")
        assert "Setup Readiness" in html and "All protections active · 6/6" in html
        assert "Memory Gate: ON" in html and "Codex Auto (optional): ON" in html
        assert "Dialog Off: OFF" in html


# ---------------------------------------------------------------------------
# 7. Real AppKit Dark & Light Zero-Clip Render + Budget Gate
# ---------------------------------------------------------------------------


def test_appkit_dark_light_zero_clip_hub_claude_codex_and_settings() -> None:
    assert card_base.available(), "AppKit required"
    from AppKit import NSAppearance, NSAppearanceNameAqua, NSAppearanceNameDarkAqua, NSImage

    assert belkins_theme.MAC_ALWAYS_PT == 143.0
    assert belkins_theme.MAC_TAB_PT == 617.0

    cut: list[tuple[str, str, str, str]] = []

    class _FitPen(card_base.Pen):
        def text(
            self,
            s: str,
            x: float,
            y: float,
            size: float,
            weight: Any = "regular",
            role: Any = "label",
            *,
            maxw: float | None = None,
            **k: Any,
        ) -> float:
            if maxw is not None:
                f = self.fit(
                    s,
                    size,
                    weight,
                    maxw,
                    mono=k.get("mono", False),
                    code=k.get("code", False),
                    kern=k.get("kern"),
                    rounded=k.get("rounded", False),
                )
                if f != s and "\u2026" in f:
                    cut.append((self._tag, s, f, str(maxw)))
            return super().text(s, x, y, size, weight, role, maxw=maxw, **k)

    with _UiSandbox(), tempfile.TemporaryDirectory() as out:
        snap = replace(
            own_t.vlad_fleet_snapshot(
                sessions=_noisy_sessions(mixed_owners=False),
                extra={"codex_autoswitch_enabled": True},
            ),
            active_stale_held_followers=3,
            memory_gate_installed=True,
            codex_autoswitch_enabled=True,
        )
        blocks = belkins_theme.build(snap, UI_NOW, _acts(switch_to=lambda _s: None, switch_codex=lambda _t: None))
        for dark in (True, False):
            appearance = NSAppearance.appearanceNamed_(
                NSAppearanceNameDarkAqua if dark else NSAppearanceNameAqua
            )
            for tab, sub in (("party", None), ("claude", None), ("codex", None), ("config", "engine")):
                if sub is not None:
                    belkins_theme.set_cfg_subtab(sub)
                vis = _visible(blocks, tab)
                total_h = sum(b.height for b in vis)
                if tab == "party":
                    assert total_h <= 760.0, (dark, total_h)
                if tab == "config" and sub == "engine":
                    assert total_h <= 580.0, (dark, total_h)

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
                w, h = card_base.render_png(vis, Path(out) / f"{tab}-{dark}.png", dark=dark)
                assert w == int(card_base.W * 2) and h > 300, (tab, dark, w, h)
    assert not cut, cut


def test_cross_track_real_seams_hooks_and_codex_autoswitch_state() -> None:
    """Verify real Track 1 + Track 2 + Track 3 integration seams end-to-end."""
    from cc_usage_widget import codex_accounts as cx_mod
    from cc_usage_widget import hooks as hooks_mod

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        # Seam 1: app._probe_memory_gate_installed -> real hooks.memory_gate_status
        home = root / "home"
        wh = root / "wh"
        (home / ".claude").mkdir(parents=True)
        wh.mkdir(parents=True)
        s_path = home / ".claude" / "settings.json"
        s_path.write_text("{}\n", encoding="utf-8")
        assert app_mod._probe_memory_gate_installed(home=home, widget_home=wh) is False
        hooks_mod.install_memory_gate(settings_path=s_path, widget_home=wh)
        assert app_mod._probe_memory_gate_installed(home=home, widget_home=wh) is True
        # Seam 1b: OwnershipEnvProbe -> real hooks.setup_readiness, on claude-swap's backup root
        bdir = root / "cswap-backup"
        bdir.mkdir()
        (bdir / "settings.json").write_text(json.dumps({"autoswitch": {"strategy": "weekly-first"}}), encoding="utf-8")
        shim_here = int((app_mod._shims_dir() / "claude").is_file() and (app_mod._shims_dir() / "codex").is_file())
        probe = app_mod.OwnershipEnvProbe(home=home, widget_home=wh, allow_subprocess=False, backup_dir=lambda: bdir)
        env_out = probe()
        # memory gate + fable guard (default on) + weekly-first read from the backup root given
        assert (env_out["setup_readiness_score"], env_out["setup_readiness_total"]) == (3 + shim_here, 6), env_out
        bare = app_mod.OwnershipEnvProbe(home=home, widget_home=wh, allow_subprocess=False)()
        assert bare["setup_readiness_score"] == 2 + shim_here, bare
        hooks_mod.uninstall_memory_gate(settings_path=s_path, widget_home=wh)
        assert app_mod._probe_memory_gate_installed(home=home, widget_home=wh) is False
        assert probe()["setup_readiness_score"] == 2 + shim_here

        # Seam 2: BackgroundWorker._maybe_autoswitch_codex -> real evaluate_codex_autoswitch
        # with isolated per-worker CodexAutoSwitchState, auth_path, and atomic auth swap.
        acct_dir = root / "codex-accounts"
        reg_path = root / "codex_accounts.json"
        auth_path = root / "auth.json"
        (acct_dir / "acct-a").mkdir(parents=True)
        (acct_dir / "acct-b").mkdir(parents=True)
        auth_a = {"tokens": {"account_id": "acct-a", "access_token": "tok-a"}}
        auth_b = {"tokens": {"account_id": "acct-b", "access_token": "tok-b"}}
        (acct_dir / "acct-a" / "auth.json").write_text(json.dumps(auth_a), encoding="utf-8")
        (acct_dir / "acct-b" / "auth.json").write_text(json.dumps(auth_b), encoding="utf-8")
        auth_path.write_text(json.dumps(auth_a), encoding="utf-8")
        os.chmod(acct_dir / "acct-a" / "auth.json", 0o600)
        os.chmod(acct_dir / "acct-b" / "auth.json", 0o600)
        os.chmod(auth_path, 0o600)
        reg = cx_mod.Registry(reg_path)
        reg.upsert(cx_mod.RegistryEntry(account_id="acct-a", alias="seat-a", enabled=True, order=0))
        reg.upsert(cx_mod.RegistryEntry(account_id="acct-b", alias="seat-b", enabled=True, order=1))

        class _FakeCodexSource:
            vendor = VENDOR_CODEX

            def __init__(self) -> None:
                self._registry = reg
                self._credentials = SimpleNamespace(auth_path=auth_path, accounts_dir=acct_dir)
                self._states: dict[str, Any] = {}

        active = AccountRow(
            slot=-1, alias="seat-a", email="a@example.com", vendor=VENDOR_CODEX, is_active=True, seven_day_pct=96.0
        )
        spare = AccountRow(
            slot=-2, alias="seat-b", email="b@example.com", vendor=VENDOR_CODEX, is_active=False, seven_day_pct=15.0
        )
        refreshed = (replace(active, is_active=False), replace(spare, is_active=True))

        published: list[Any] = []
        worker = app_mod.BackgroundWorker(
            publish=published.append,
            snapshot=app_mod.UiSnapshot(settings={**SETTINGS_DEFAULTS, "codex_autoswitch_enabled": True}),
            accounts=None,
            sources=(_FakeCodexSource(),),
        )
        assert isinstance(worker._codex_autoswitch_state, cx_mod.CodexAutoSwitchState)
        assert worker._codex_autoswitch_state.last_switch_at is None
        worker._settings = lambda: {  # type: ignore[assignment]
            **SETTINGS_DEFAULTS,
            "codex_autoswitch_enabled": True,
            "codex_tracking_enabled": True,
            "codex_autoswitch_threshold_pct": 85,
        }
        worker._collect_quota_rows = lambda: refreshed  # type: ignore[method-assign]
        worker._force_sources_due = lambda: None  # type: ignore[method-assign]
        worker._last_codex_autoswitch_at = -1e9
        out_rows = worker._maybe_autoswitch_codex((active, spare))
        assert out_rows == refreshed, out_rows
        switched_doc = json.loads(auth_path.read_text(encoding="utf-8"))
        assert switched_doc["tokens"]["account_id"] == "acct-b", switched_doc
        assert worker._codex_autoswitch_state.last_switch_at is not None

        # Cooldown persists on worker._codex_autoswitch_state even if monotonic throttle is cleared.
        worker._last_codex_autoswitch_at = -1e9
        hot_b = replace(spare, is_active=True, seven_day_pct=96.0)
        cool_a = replace(active, is_active=False, seven_day_pct=10.0)
        out_rows2 = worker._maybe_autoswitch_codex((cool_a, hot_b))
        assert out_rows2 == (cool_a, hot_b), "cooldown must hold immediate flap"
        assert json.loads(auth_path.read_text(encoding="utf-8"))["tokens"]["account_id"] == "acct-b"

        # Explicitly toggling codex_autoswitch_enabled ON resets per-worker cooldown state.
        worker._set_setting("codex_autoswitch_enabled", True)
        assert worker._codex_autoswitch_state.last_switch_at is None


def test_panel_hands_its_backup_root_reader_to_the_readiness_probe() -> None:
    """The panel's readiness score reads the strategy from the worker's own claude-swap backup root,
    the root `bswap doctor` reads, so the two never show different scores (5/6 against 6/6)."""

    class _StopAfterProbe(Exception):
        pass

    def _stop() -> None:
        raise _StopAfterProbe

    attached: list[Any] = []
    worker = SimpleNamespace(
        attach_notifier=lambda notifier: None,
        attach_ownership_env_probe=attached.append,
        _backup_dir=lambda: Path("/nonexistent-cswap-backup-root"),
    )
    # A stand-in for the app: run() stops at the hook after the probe line, before any
    # worker thread, timer or AppKit loop starts. No menu-bar app or window is built.
    stand_in = SimpleNamespace(_worker=worker, _attach_self_restart=_stop, snapshot=lambda: None)
    saved = (app_mod._apply_activation_policy, app_mod.notify_mod.build_notifier)
    app_mod._apply_activation_policy = lambda: None
    app_mod.notify_mod.build_notifier = lambda **kw: None
    try:
        try:
            app_mod.CCUsageWidgetApp.run(stand_in)  # type: ignore[arg-type]
        except _StopAfterProbe:
            pass
        else:
            raise AssertionError("run() went past the self-restart hook")
    finally:
        app_mod._apply_activation_policy, app_mod.notify_mod.build_notifier = saved
    assert len(attached) == 1, attached
    probe = attached[0]
    assert isinstance(probe, app_mod.OwnershipEnvProbe), probe
    assert probe._backup_dir is worker._backup_dir, "the probe must read the worker's backup root"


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
