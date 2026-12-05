"""Standalone unit tests for Phase 1 ownership-aware CLI launch (F1, F2, F3).

Covers:
  - F1: `bswap claude` never moves the default login under live idle followers,
        diverts unforced launches to another admissible slot, prints a clear
        unisolated notice when forced, and rotates default login only when 0
        live interactive followers exist.
  - F2: Owner-routed `--resume` / `-r` / `--continue` / `-c` / `--fork-session`
        (UUID, name, and transcript path), refusal with reset time +
        `bswap handoff` + `--cross-account` cost when owner is spent/unhealthy,
        `--cross-account` override stripping our flag before forwarding, and
        `_resume_command(..., owner_slot=...)`.
  - F3: Configurable `pinned_admission_max_pct` (85.0) &
        `pinned_admission_min_eta_min` (45.0) in `contracts.py`, pinned
        admission refusal at 95.5% or low EWMA burn ETA, expired-window &
        fleet-wide scoped-fallback handling, and explicit-slot warning.

Must run standalone without `app.py` or `rumps`::

    CC_USAGE_WIDGET_NO_REVEAL=1 python3 tests/test_ownership_phase1.py
"""

from __future__ import annotations

import contextlib
import datetime as dt
import io
import json
import math
import os
import re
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
from cc_usage_widget import bswap_cli  # noqa: E402
from cc_usage_widget import contracts as contracts_mod  # noqa: E402
from cc_usage_widget import fleet as fleet_mod  # noqa: E402
from cc_usage_widget import hooks as hooks_mod  # noqa: E402
from cc_usage_widget.contracts import VENDOR_CLAUDE, AccountRow  # noqa: E402

ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def _plain(text: str) -> str:
    return ANSI_RE.sub("", text)


def _iso(epoch: float) -> str:
    return dt.datetime.fromtimestamp(epoch, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _row(
    slot: int,
    alias: str,
    *,
    is_active: bool = False,
    plan_type: str | None = "claude_max_20x",
    five_hour_pct: float | None = 10.0,
    seven_day_pct: float | None = 25.0,
    scoped_windows: tuple[tuple[str, float], ...] = (),
    scoped_resets_at: tuple[tuple[str, str], ...] = (),
    seven_day_resets_at: str | None = None,
    five_hour_resets_at: str | None = None,
    expired_windows: tuple[str, ...] = (),
    disabled: bool = False,
    switchable: bool = True,
    attention_note: str = "",
) -> AccountRow:
    return AccountRow(
        slot=slot,
        alias=alias,
        email=f"{alias}@example.com",
        is_active=is_active,
        five_hour_pct=five_hour_pct,
        seven_day_pct=seven_day_pct,
        scoped_windows=scoped_windows,
        scoped_resets_at=scoped_resets_at,
        seven_day_resets_at=seven_day_resets_at,
        five_hour_resets_at=five_hour_resets_at,
        expired_windows=expired_windows,
        disabled=disabled,
        switchable=switchable,
        plan_type=plan_type,
        attention_note=attention_note,
        vendor=VENDOR_CLAUDE,
    )


class _FakeAccountSource:
    def __init__(
        self,
        rows: list[AccountRow],
        *,
        sentinels: dict[int, str] | None = None,
        etas: dict[int, float | None] | None = None,
    ) -> None:
        self._rows = list(rows)
        self._sentinels = dict(sentinels or {})
        self._etas = dict(etas or {})
        self.switched_to: list[str] = []

    def refresh(self, *, force: bool = False) -> None:
        _ = force

    def rows(self) -> tuple[AccountRow, ...]:
        return tuple(self._rows)

    def active(self) -> AccountRow | None:
        return next((r for r in self._rows if r.is_active), None)

    def sentinels(self) -> dict[int, str]:
        return dict(self._sentinels)

    def switch_to(self, target: str) -> bool:
        self.switched_to.append(str(target))
        return True

    def fable_burn_eta_minutes(self, slot: int | None = None) -> float | None:
        if slot is None:
            act = self.active()
            slot = act.slot if act is not None else None
        if slot is None:
            return None
        return self._etas.get(int(slot))


@contextlib.contextmanager
def _isolated_cli(
    root: Path,
    *,
    fake_source: _FakeAccountSource,
    identities: dict[int, tuple[str, ...]],
    mappings: tuple[Any, ...] = (),
    settings: dict[str, Any] | None = None,
):
    backup_dir = root / "backup"
    backup_dir.mkdir(parents=True, exist_ok=True)
    widget_dir = root / "widget"
    widget_dir.mkdir(parents=True, exist_ok=True)
    sessions_dir = root / "claude_home" / "sessions"
    projects_dir = root / "claude_home" / "projects"
    sessions_dir.mkdir(parents=True, exist_ok=True)
    projects_dir.mkdir(parents=True, exist_ok=True)

    seq_accounts: dict[str, dict[str, str]] = {}
    for slot, ident in identities.items():
        rec: dict[str, str] = {
            "email": ident[0] if len(ident) > 0 else "",
            "organizationUuid": ident[1] if len(ident) > 1 else "",
        }
        if len(ident) > 2 and ident[2]:
            rec["uuid"] = ident[2]
        seq_accounts[str(slot)] = rec
    seq = {"accounts": seq_accounts}
    (backup_dir / "sequence.json").write_text(json.dumps(seq), encoding="utf-8")
    if settings is not None:
        (widget_dir / "settings.json").write_text(json.dumps(settings), encoding="utf-8")

    orig_widget_dir = bswap_cli.WIDGET_DIR
    orig_backup_dir = bswap_cli._backup_dir
    orig_find_cswap = bswap_cli._find_cswap
    orig_create_src = accounts_mod.create_account_source
    orig_load_mappings = fleet_mod.load_mappings
    orig_detect_owner = fleet_mod.detect_workspace_owner_slot
    orig_run = subprocess.run
    orig_sessions_env = os.environ.get("CC_USAGE_WIDGET_SESSIONS_DIR")

    launched_cmds: list[list[str]] = []

    try:
        bswap_cli.WIDGET_DIR = widget_dir
        bswap_cli._backup_dir = lambda: backup_dir  # type: ignore[assignment]
        bswap_cli._find_cswap = lambda: Path("/fake/cswap")  # type: ignore[assignment]
        accounts_mod.create_account_source = lambda *_a, **_kw: fake_source  # type: ignore[assignment]
        fleet_mod.load_mappings = lambda _b, _id=None: tuple(mappings)  # type: ignore[assignment]
        subprocess.run = lambda cmd, **_kw: (launched_cmds.append(list(cmd)), SimpleNamespace(returncode=0))[1]  # type: ignore[assignment]
        os.environ["CC_USAGE_WIDGET_SESSIONS_DIR"] = str(sessions_dir)

        yield SimpleNamespace(
            root=root,
            backup_dir=backup_dir,
            widget_dir=widget_dir,
            sessions_dir=sessions_dir,
            projects_dir=projects_dir,
            launched_cmds=launched_cmds,
        )
    finally:
        bswap_cli.WIDGET_DIR = orig_widget_dir
        bswap_cli._backup_dir = orig_backup_dir
        bswap_cli._find_cswap = orig_find_cswap
        accounts_mod.create_account_source = orig_create_src
        fleet_mod.load_mappings = orig_load_mappings
        fleet_mod.detect_workspace_owner_slot = orig_detect_owner
        subprocess.run = orig_run
        if orig_sessions_env is None:
            os.environ.pop("CC_USAGE_WIDGET_SESSIONS_DIR", None)
        else:
            os.environ["CC_USAGE_WIDGET_SESSIONS_DIR"] = orig_sessions_env


def _write_session_record(
    sessions_dir: Path,
    *,
    pid: int,
    status: str = "idle",
    kind: str = "interactive",
    cwd: str = "/work/demo",
    name: str = "",
    session_id: str = "",
    version: str = "",
) -> Path:
    rec: dict[str, Any] = {
        "pid": pid,
        "cwd": cwd,
        "status": status,
        "kind": kind,
    }
    if name:
        rec["name"] = name
    if session_id:
        rec["sessionId"] = session_id
    if version:
        rec["version"] = version
    p = sessions_dir / f"{pid}.json"
    p.write_text(json.dumps(rec), encoding="utf-8")
    return p


def _write_transcript(
    projects_dir: Path,
    cwd: Path | str,
    session_id: str,
    org_uuid: str,
) -> Path:
    slug = re.sub(r"[^a-zA-Z0-9-]", "-", str(cwd))
    pdir = projects_dir / slug
    pdir.mkdir(parents=True, exist_ok=True)
    p = pdir / f"{session_id}.jsonl"
    p.write_text(
        json.dumps({"type": "attachment", "attachment": {"type": "credential_org", "organizationUuid": org_uuid}})
        + "\n",
        encoding="utf-8",
    )
    return p


# ---------------------------------------------------------------------------
# F3: Settings defaults & normalization
# ---------------------------------------------------------------------------


def test_f3_settings_defaults_and_normalization() -> None:
    assert "pinned_admission_max_pct" in contracts_mod.SETTINGS_DEFAULTS
    assert "pinned_admission_min_eta_min" in contracts_mod.SETTINGS_DEFAULTS
    assert contracts_mod.SETTINGS_DEFAULTS["pinned_admission_max_pct"] == 85.0
    assert contracts_mod.SETTINGS_DEFAULTS["pinned_admission_min_eta_min"] == 45.0

    defaulted = contracts_mod.normalize_settings({})
    assert defaulted["pinned_admission_max_pct"] == 85.0
    assert defaulted["pinned_admission_min_eta_min"] == 45.0

    # Clamp low/high bounds
    low = contracts_mod.normalize_settings(
        {"pinned_admission_max_pct": 10.0, "pinned_admission_min_eta_min": 1.0}
    )
    assert low["pinned_admission_max_pct"] == 40.0
    assert low["pinned_admission_min_eta_min"] == 5.0

    high = contracts_mod.normalize_settings(
        {"pinned_admission_max_pct": 150.0, "pinned_admission_min_eta_min": 999.0}
    )
    assert high["pinned_admission_max_pct"] == 99.0
    assert high["pinned_admission_min_eta_min"] == 240.0

    # Valid ints/floats accepted as float; bool/string/NaN/inf fall back to defaults
    mid = contracts_mod.normalize_settings(
        {"pinned_admission_max_pct": 78, "pinned_admission_min_eta_min": 60.5}
    )
    assert mid["pinned_admission_max_pct"] == 78.0 and isinstance(mid["pinned_admission_max_pct"], float)
    assert mid["pinned_admission_min_eta_min"] == 60.5

    junk = contracts_mod.normalize_settings(
        {"pinned_admission_max_pct": True, "pinned_admission_min_eta_min": "bad"}
    )
    assert junk["pinned_admission_max_pct"] == 85.0
    assert junk["pinned_admission_min_eta_min"] == 45.0

    nonfinite = contracts_mod.normalize_settings(
        {"pinned_admission_max_pct": math.nan, "pinned_admission_min_eta_min": math.inf}
    )
    assert nonfinite["pinned_admission_max_pct"] == 85.0
    assert nonfinite["pinned_admission_min_eta_min"] == 45.0


# ---------------------------------------------------------------------------
# F1: Never move default login under live idle followers
# ---------------------------------------------------------------------------


def test_f1_idle_follower_never_moves_default_login() -> None:
    # Slot #1 is active and has the best headroom (10% Fable); slot #2 is healthy (35% Fable).
    row1 = _row(1, "pat", is_active=True, five_hour_pct=5.0, seven_day_pct=10.0, scoped_windows=(("Fable", 10.0),))
    row2 = _row(2, "kim", is_active=False, five_hour_pct=15.0, seven_day_pct=30.0, scoped_windows=(("Fable", 35.0),))
    identities = {
        1: ("pat@example.com", "org-1"),
        2: ("kim@example.com", "org-2"),
    }

    with tempfile.TemporaryDirectory() as tmp:
        fake_src = _FakeAccountSource([row1, row2])
        with _isolated_cli(Path(tmp), fake_source=fake_src, identities=identities) as env:
            fleet_mod.detect_workspace_owner_slot = lambda *_a, **_kw: (None, False)  # type: ignore[assignment]
            # Live IDLE follower in default sessions dir (current test PID is guaranteed alive)
            idle_file = _write_session_record(env.sessions_dir, pid=os.getpid(), status="idle")

            # 1. Auto-selected launch: MUST NOT call switch_to(); MUST divert to slot #2!
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = bswap_cli.main(["claude"])
            out = _plain(buf.getvalue())
            assert rc == 0, out
            assert fake_src.switched_to == [], f"Moved default login under idle follower: {fake_src.switched_to}"
            assert env.launched_cmds[-1][2] == "2", f"Expected diversion to slot #2, got {env.launched_cmds[-1]}"

            # 2. Explicit slot `bswap claude 1` with live idle follower: MUST NOT call switch_to();
            # launches unisolated on #1 and prints clear notice that it follows default login!
            fake_src.switched_to.clear()
            env.launched_cmds.clear()
            buf2 = io.StringIO()
            with contextlib.redirect_stdout(buf2):
                rc2 = bswap_cli.main(["claude", "1"])
            out2 = _plain(buf2.getvalue())
            assert rc2 == 0, out2
            assert fake_src.switched_to == [], f"Moved default login on explicit slot: {fake_src.switched_to}"
            assert env.launched_cmds[-1][2] == "1", env.launched_cmds[-1]
            assert "default login" in out2.lower(), f"Missing default-login notice: {out2}"

            # 3. Required org pin forcing slot #1 with live idle follower: MUST NOT move default login!
            fake_src.switched_to.clear()
            env.launched_cmds.clear()
            fleet_mod.detect_workspace_owner_slot = lambda *_a, **_kw: (1, False)  # type: ignore[assignment]
            buf3 = io.StringIO()
            with contextlib.redirect_stdout(buf3):
                rc3 = bswap_cli.main(["claude"])
            out3 = _plain(buf3.getvalue())
            assert rc3 == 0, out3
            assert fake_src.switched_to == [], f"Moved default login under idle follower (org pin): {fake_src.switched_to}"
            assert env.launched_cmds[-1][2] == "1", env.launched_cmds[-1]
            assert "default login" in out3.lower(), f"Missing default-login notice: {out3}"

            # 4. Dead PID / non-interactive bg record -> 0 live interactive followers -> rotates default login!
            idle_file.unlink()
            _write_session_record(env.sessions_dir, pid=99_999_999, status="idle", kind="interactive")
            _write_session_record(env.sessions_dir, pid=os.getpid(), status="busy", kind="bg")
            fake_src.switched_to.clear()
            env.launched_cmds.clear()
            fleet_mod.detect_workspace_owner_slot = lambda *_a, **_kw: (None, False)  # type: ignore[assignment]
            buf4 = io.StringIO()
            with contextlib.redirect_stdout(buf4):
                rc4 = bswap_cli.main(["claude"])
            out4 = _plain(buf4.getvalue())
            assert rc4 == 0, out4
            assert fake_src.switched_to == ["2"], f"Expected standby switch when 0 live followers, got {fake_src.switched_to}"
            assert env.launched_cmds[-1][2] == "1", env.launched_cmds[-1]


# ---------------------------------------------------------------------------
# F2: Owner-routed --resume / -r / --continue / --fork-session & _resume_command
# ---------------------------------------------------------------------------


def test_f2_resume_owner_routed_variants_and_transcript_path() -> None:
    row1 = _row(1, "pat", is_active=True, five_hour_pct=5.0, seven_day_pct=10.0, scoped_windows=(("Fable", 10.0),))
    row7 = _row(7, "kim", is_active=False, five_hour_pct=20.0, seven_day_pct=40.0, scoped_windows=(("Fable", 55.0),))
    identities = {
        1: ("pat@example.com", "org-pat"),
        7: ("kim@example.com", "org-kim"),
    }
    cwd = Path.cwd()
    cwd_norm = os.path.normcase(str(cwd.resolve()))
    pin_slot1 = fleet_mod.MappingRow(path=cwd_norm, email="pat@example.com", org_uuid="org-pat", slot=1)

    with tempfile.TemporaryDirectory() as tmp:
        fake_src = _FakeAccountSource([row1, row7])
        with _isolated_cli(Path(tmp), fake_source=fake_src, identities=identities, mappings=(pin_slot1,)) as env:
            transcript = _write_transcript(env.projects_dir, cwd, "sess-owner-7", "org-kim")
            # Write a NEWER transcript owned by slot #1 so ONLY true session-ID routing resolves #7!
            newer = _write_transcript(env.projects_dir, cwd, "sess-newer-1", "org-pat")
            old_t = newer.stat().st_mtime - 60.0
            os.utime(transcript, (old_t, old_t))

            # Live session name mapping for `--resume named-sess`
            _write_session_record(
                env.sessions_dir,
                pid=os.getpid(),
                status="idle",
                cwd=str(cwd),
                name="named-sess",
                session_id="sess-owner-7",
            )

            # Explicit session-ID / transcript-path / name resume forms MUST route to owner #7
            # despite directory pin to #1 AND newer transcript owned by #1!
            explicit_cases = [
                (["claude", "--", "--resume", "sess-owner-7"], ["--resume", "sess-owner-7"]),
                (["claude", "--resume=sess-owner-7"], ["--resume=sess-owner-7"]),
                (["claude", "-r", "sess-owner-7"], ["-r", "sess-owner-7"]),
                (["claude", "--", "--fork-session", "--resume", "sess-owner-7"], ["--fork-session", "--resume", "sess-owner-7"]),
                (["claude", "--resume", str(transcript)], ["--resume", str(transcript)]),
                (["claude", "--resume", "named-sess"], ["--resume", "named-sess"]),
            ]
            for argv, expected_tail in explicit_cases:
                env.launched_cmds.clear()
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = bswap_cli.main(argv)
                out = _plain(buf.getvalue())
                assert rc == 0, f"{argv}: {out}"
                assert len(env.launched_cmds) == 1, f"{argv}: {env.launched_cmds}"
                assert env.launched_cmds[0] == ["/fake/cswap", "run", "7", "--share-history", "--", *expected_tail], (
                    f"{argv}: got {env.launched_cmds[0]}"
                )
                assert "#7" in out and "kim" in out, f"{argv}: expected owner slot mention in {out!r}"

            # `--continue` / `-c` follows the newest transcript in cwd (make sess-owner-7 newest!)
            new_t = newer.stat().st_mtime + 60.0
            os.utime(transcript, (new_t, new_t))
            for argv, expected_tail in (
                (["claude", "--", "--continue"], ["--continue"]),
                (["claude", "-c"], ["-c"]),
            ):
                env.launched_cmds.clear()
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = bswap_cli.main(argv)
                out = _plain(buf.getvalue())
                assert rc == 0, f"{argv}: {out}"
                assert env.launched_cmds[0] == ["/fake/cswap", "run", "7", "--share-history", "--", *expected_tail], (
                    f"{argv}: got {env.launched_cmds[0]}"
                )
                assert "#7" in out and "kim" in out, f"{argv}: expected owner slot mention in {out!r}"


def test_f2_resume_refuses_spent_owner_and_allows_cross_account_override() -> None:
    now = dt.datetime.now().timestamp()
    reset_iso = _iso(now + 4 * 3600)

    # Owner slot #2 is spent (96% Fable > 85% admission ceiling); slot #9 is healthy (30% Fable).
    spent_owner = _row(
        2,
        "pat-spent",
        is_active=True,
        five_hour_pct=20.0,
        seven_day_pct=50.0,
        scoped_windows=(("Fable", 96.0),),
        scoped_resets_at=(("Fable", reset_iso),),
        seven_day_resets_at=reset_iso,
    )
    healthy_alt = _row(
        9,
        "lee",
        is_active=False,
        five_hour_pct=10.0,
        seven_day_pct=25.0,
        scoped_windows=(("Fable", 30.0),),
    )
    identities = {
        2: ("pat@example.com", "org-pat"),
        9: ("lee@example.com", "org-lee"),
    }

    with tempfile.TemporaryDirectory() as tmp:
        fake_src = _FakeAccountSource([spent_owner, healthy_alt])
        with _isolated_cli(Path(tmp), fake_source=fake_src, identities=identities) as env:
            _write_transcript(env.projects_dir, Path.cwd(), "sess-spent-42", "org-pat")

            # 1. Without --cross-account: MUST refuse (exit non-zero), never launch, print (a), (b), (c)!
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = bswap_cli.main(["claude", "--", "--resume", "sess-spent-42"])
            out = _plain(buf.getvalue())
            assert rc != 0, f"Expected non-zero exit when owner is spent, got rc={rc}, out={out}"
            assert env.launched_cmds == [], f"Must not launch on refusal: {env.launched_cmds}"
            # (a) owner reset time
            assert "reset" in out.lower() and "in " in out.lower(), f"Missing reset time: {out}"
            # (b) handoff option
            assert "bswap handoff sess-spent-42" in out, f"Missing handoff option: {out}"
            # (c) explicit cross-account command + cost
            assert "bswap claude 9 --cross-account -- --resume sess-spent-42" in out, f"Missing cross-account cmd: {out}"
            assert "Copy to" in out and "reread" in out.lower() and "Fable/Mythos" in out, f"Missing cost details: {out}"

            # 2. Disabled / sentinel owner also refuses cleanly
            disabled_owner = _row(2, "pat-spent", is_active=True, disabled=True, scoped_windows=(("Fable", 10.0),))
            fake_src._rows = [disabled_owner, healthy_alt]
            buf_dis = io.StringIO()
            with contextlib.redirect_stdout(buf_dis):
                rc_dis = bswap_cli.main(["claude", "-r", "sess-spent-42"])
            assert rc_dis != 0, _plain(buf_dis.getvalue())
            assert env.launched_cmds == []

            # 3. With explicit `--cross-account` and explicit slot #9: launches on #9 & strips `--cross-account`!
            fake_src._rows = [spent_owner, healthy_alt]
            buf_ok = io.StringIO()
            with contextlib.redirect_stdout(buf_ok):
                rc_ok = bswap_cli.main(["claude", "9", "--cross-account", "--", "--resume", "sess-spent-42"])
            out_ok = _plain(buf_ok.getvalue())
            assert rc_ok == 0, out_ok
            assert env.launched_cmds == [["/fake/cswap", "run", "9", "--share-history", "--", "--resume", "sess-spent-42"]], (
                env.launched_cmds
            )
            assert "--cross-account" not in env.launched_cmds[0]

            # 4. `--cross-account` placed after `--` is ALSO stripped and picks best admissible slot #9!
            env.launched_cmds.clear()
            buf_after = io.StringIO()
            with contextlib.redirect_stdout(buf_after):
                rc_after = bswap_cli.main(["claude", "--", "--cross-account", "--resume", "sess-spent-42"])
            assert rc_after == 0, _plain(buf_after.getvalue())
            assert env.launched_cmds == [["/fake/cswap", "run", "9", "--share-history", "--", "--resume", "sess-spent-42"]], (
                env.launched_cmds
            )


def test_f2_resume_command_owner_slot_and_fallback() -> None:
    assert bswap_cli._resume_command("/work/repo", "sess-123", owner_slot=7) == (
        "cd /work/repo && bswap claude 7 -- --resume sess-123"
    )
    assert bswap_cli._resume_command("/work/my repo", "sess 123", owner_slot=7) == (
        "cd '/work/my repo' && bswap claude 7 -- --resume 'sess 123'"
    )
    assert bswap_cli._resume_command("", "sess-123", owner_slot=7) == (
        "bswap claude 7 -- --resume sess-123"
    )
    assert bswap_cli._resume_command("/work/repo", "", owner_slot=7) == (
        "cd /work/repo && bswap claude 7 -- --resume"
    )
    # Unknown owner preserves existing fallback
    assert bswap_cli._resume_command("/work/repo", "sess-123") == (
        "cd /work/repo && claude --resume sess-123"
    )
    assert bswap_cli._resume_command("", "") == "claude --resume"


# ---------------------------------------------------------------------------
# F3: Pinned admission ceiling (85%) + EWMA ETA guard (45m) + explicit warning
# ---------------------------------------------------------------------------


def test_f3_pinned_admission_refuses_high_pct_and_low_eta_and_warns_explicit() -> None:
    now = dt.datetime.now().timestamp()
    soon_iso = _iso(now + 4 * 3600)
    far_iso = _iso(now + 5 * 86400)

    # Slot #2 is at 95.5% Fable (would previously pass max_7d=96.0 and comfortable wk<99.0!)
    slot2_high = _row(
        2,
        "nearly-full",
        is_active=False,
        five_hour_pct=20.0,
        seven_day_pct=45.0,
        scoped_windows=(("Fable", 95.5),),
        seven_day_resets_at=soon_iso,
    )
    slot9_ok = _row(
        9,
        "fresh-seat",
        is_active=True,
        five_hour_pct=15.0,
        seven_day_pct=35.0,
        scoped_windows=(("Fable", 40.0),),
        seven_day_resets_at=far_iso,
    )
    identities = {
        2: ("full@example.com", "org-2"),
        9: ("fresh@example.com", "org-9"),
    }
    cwd_norm = os.path.normcase(str(Path.cwd().resolve()))
    pin_slot2 = fleet_mod.MappingRow(path=cwd_norm, email="full@example.com", org_uuid="org-2", slot=2)

    with tempfile.TemporaryDirectory() as tmp:
        fake_src = _FakeAccountSource([slot2_high, slot9_ok])
        with _isolated_cli(Path(tmp), fake_source=fake_src, identities=identities, mappings=(pin_slot2,)) as env:
            fleet_mod.detect_workspace_owner_slot = lambda *_a, **_kw: (None, False)  # type: ignore[assignment]

            # 1. Directory pin pointing to 95.5% Fable slot is refused with clear WHY and launches on #9
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = bswap_cli.main(["claude"])
            out = _plain(buf.getvalue())
            assert rc == 0, out
            assert env.launched_cmds[-1][2] == "9", f"Expected refusal of 95.5% pin, got {env.launched_cmds[-1]}"
            assert "95.5%" in out and "85%" in out, f"Expected clear admission refusal reason in: {out}"

            # 2. Directory pin pointing to 60% Fable slot with low EWMA ETA (18m < 45m) is refused with WHY
            env.launched_cmds.clear()
            slot2_fast_burn = _row(
                2,
                "fast-burner",
                is_active=False,
                five_hour_pct=20.0,
                seven_day_pct=30.0,
                scoped_windows=(("Fable", 60.0),),
            )
            fake_src._rows = [slot2_fast_burn, slot9_ok]
            fake_src._etas = {2: 18.0, 9: 120.0}
            buf_eta = io.StringIO()
            with contextlib.redirect_stdout(buf_eta):
                rc_eta = bswap_cli.main(["claude"])
            out_eta = _plain(buf_eta.getvalue())
            assert rc_eta == 0, out_eta
            assert env.launched_cmds[-1][2] == "9", f"Expected refusal of 18m ETA pin, got {env.launched_cmds[-1]}"
            assert "18m" in out_eta and "45m" in out_eta, f"Expected ETA refusal reason in: {out_eta}"

            # 3. Explicit positional slot `bswap claude 2` STILL wins, printing a clear warning!
            env.launched_cmds.clear()
            fake_src._rows = [slot2_high, slot9_ok]
            fake_src._etas = {}
            buf_exp = io.StringIO()
            with contextlib.redirect_stdout(buf_exp):
                rc_exp = bswap_cli.main(["claude", "2"])
            out_exp = _plain(buf_exp.getvalue())
            assert rc_exp == 0, out_exp
            assert env.launched_cmds[-1][2] == "2", env.launched_cmds[-1]
            assert "warning" in out_exp.lower() and "95.5%" in out_exp, f"Expected explicit-slot warning: {out_exp}"

            # 4. Expired Fable window (96% expired, 7d=30%) IS admitted on pin!
            env.launched_cmds.clear()
            slot2_expired = _row(
                2,
                "reset-fable",
                is_active=False,
                five_hour_pct=10.0,
                seven_day_pct=30.0,
                scoped_windows=(("Fable", 96.0),),
                expired_windows=("Fable",),
            )
            fake_src._rows = [slot2_expired, slot9_ok]
            buf_exp_win = io.StringIO()
            with contextlib.redirect_stdout(buf_exp_win):
                rc_ew = bswap_cli.main(["claude"])
            assert rc_ew == 0, _plain(buf_exp_win.getvalue())
            assert env.launched_cmds[-1][2] == "2", f"Expired Fable window should be admitted: {env.launched_cmds[-1]}"

            # 5. Fleet-wide 100% Fable scoped fallback: 7d becomes binding window!
            # Slot #2 has Fable=100%, 7d=90% (>=85% -> refused); Slot #9 has Fable=100%, 7d=40% (<85% -> admitted).
            env.launched_cmds.clear()
            slot2_fb_bad = _row(
                2,
                "fb-high-7d",
                is_active=False,
                five_hour_pct=10.0,
                seven_day_pct=90.0,
                scoped_windows=(("Fable", 100.0),),
            )
            slot9_fb_ok = _row(
                9,
                "fb-ok-7d",
                is_active=True,
                five_hour_pct=10.0,
                seven_day_pct=40.0,
                scoped_windows=(("Fable", 100.0),),
            )
            fake_src._rows = [slot2_fb_bad, slot9_fb_ok]
            fake_src._etas = {2: 0.0, 9: 0.0}
            buf_fb = io.StringIO()
            with contextlib.redirect_stdout(buf_fb):
                rc_fb = bswap_cli.main(["claude"])
            out_fb = _plain(buf_fb.getvalue())
            assert rc_fb == 0, out_fb
            assert env.launched_cmds[-1][2] == "9", f"Expected 7d admission check in scoped fallback: {env.launched_cmds[-1]}"

            # 6. Custom widget settings (`pinned_admission_max_pct: 70.0`) honored!
            env.launched_cmds.clear()
            (env.widget_dir / "settings.json").write_text(
                json.dumps({"pinned_admission_max_pct": 70.0, "pinned_admission_min_eta_min": 60.0}),
                encoding="utf-8",
            )
            slot2_75 = _row(
                2,
                "mid-75",
                is_active=False,
                five_hour_pct=10.0,
                seven_day_pct=20.0,
                scoped_windows=(("Fable", 75.0),),
            )
            fake_src._rows = [slot2_75, slot9_ok]
            fake_src._etas = {}
            buf_cfg = io.StringIO()
            with contextlib.redirect_stdout(buf_cfg):
                rc_cfg = bswap_cli.main(["claude"])
            out_cfg = _plain(buf_cfg.getvalue())
            assert rc_cfg == 0, out_cfg
            assert env.launched_cmds[-1][2] == "9", f"Expected custom 70% ceiling to skip 75% pin: {env.launched_cmds[-1]}"
            assert "75%" in out_cfg and "70%" in out_cfg, out_cfg


def test_f2_f4_same_org_two_accounts_resume_routes_to_exact_owner_account() -> None:
    """Two seats in the SAME org must route `--resume` to `owner_account_slot`, never active `#2`."""
    row2 = _row(2, "pat-active", is_active=True, five_hour_pct=5.0, seven_day_pct=15.0, scoped_windows=(("Fable", 15.0),))
    row7 = _row(7, "kim-owner", is_active=False, five_hour_pct=15.0, seven_day_pct=30.0, scoped_windows=(("Fable", 40.0),))
    identities = {
        2: ("pat@example.com", "org-shared", "acct-uuid-pat-2"),
        7: ("kim@example.com", "org-shared", "acct-uuid-kim-7"),
    }
    cwd = Path.cwd()

    with tempfile.TemporaryDirectory() as tmp:
        fake_src = _FakeAccountSource([row2, row7])
        with _isolated_cli(Path(tmp), fake_source=fake_src, identities=identities) as env:
            slug = re.sub(r"[^a-zA-Z0-9-]", "-", str(cwd))
            pdir = env.projects_dir / slug
            pdir.mkdir(parents=True, exist_ok=True)
            transcript = pdir / "sess-same-org-7.jsonl"
            # Long (>300 KiB) transcript with session-owner at head and org-only metadata at tail
            filler = json.dumps({"type": "user", "message": {"role": "user", "content": "x" * 2048}})
            with transcript.open("w", encoding="utf-8") as fh:
                fh.write(
                    json.dumps(
                        {
                            "type": "session-owner",
                            "accountUuid": "acct-uuid-kim-7",
                            "organizationUuid": "org-shared",
                        }
                    )
                    + "\n"
                )
                for _ in range(160):
                    fh.write(filler + "\n")
                fh.write(
                    json.dumps(
                        {
                            "type": "attachment",
                            "attachment": {"type": "credential_org", "organizationUuid": "org-shared"},
                        }
                    )
                    + "\n"
                )

            # 1. `--resume <sid>`, `--resume <path.jsonl>`, and `--continue` MUST route to #7 (not active #2!)
            for argv, expected_tail in (
                (["claude", "--", "--resume", "sess-same-org-7"], ["--resume", "sess-same-org-7"]),
                (["claude", "--resume", str(transcript)], ["--resume", str(transcript)]),
                (["claude", "--", "--continue"], ["--continue"]),
            ):
                env.launched_cmds.clear()
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = bswap_cli.main(argv)
                out = _plain(buf.getvalue())
                assert rc == 0, f"{argv}: {out}"
                assert env.launched_cmds == [
                    ["/fake/cswap", "run", "7", "--share-history", "--", *expected_tail]
                ], f"{argv}: routed to wrong slot {env.launched_cmds}"
                assert "#7" in out and "kim-owner" in out, out

            # 2. Explicit wrong same-org slot `bswap claude 2 -- --resume sess-same-org-7` is refused without `--cross-account`
            env.launched_cmds.clear()
            buf_ref = io.StringIO()
            with contextlib.redirect_stdout(buf_ref):
                rc_ref = bswap_cli.main(["claude", "2", "--", "--resume", "sess-same-org-7"])
            out_ref = _plain(buf_ref.getvalue())
            assert rc_ref != 0, out_ref
            assert env.launched_cmds == []
            assert "Slot #7" in out_ref and "--cross-account" in out_ref, out_ref


def test_f1_f9_version_gate_blocks_rotation_under_followers_below_2_1_337() -> None:
    """`account_dialog_off=True` MUST NOT allow default-login rotation under followers on Claude Code < 2.1.337."""
    row1 = _row(1, "pat", is_active=True, five_hour_pct=5.0, seven_day_pct=10.0, scoped_windows=(("Fable", 10.0),))
    row2 = _row(2, "kim", is_active=False, five_hour_pct=15.0, seven_day_pct=30.0, scoped_windows=(("Fable", 35.0),))
    identities = {
        1: ("pat@example.com", "org-1"),
        2: ("kim@example.com", "org-2"),
    }

    with tempfile.TemporaryDirectory() as tmp:
        fake_src = _FakeAccountSource([row1, row2])
        with _isolated_cli(
            Path(tmp),
            fake_source=fake_src,
            identities=identities,
            settings={"account_dialog_off": True},
        ) as env:
            fleet_mod.detect_workspace_owner_slot = lambda *_a, **_kw: (1, False)  # type: ignore[assignment]
            orig_ver_fn = hooks_mod.claude_code_version
            try:
                # 1. Installed Claude Code 2.1.336 (< 2.1.337): MUST NOT rotate default login under live follower!
                _write_session_record(env.sessions_dir, pid=os.getpid(), status="idle", version="2.1.336")
                hooks_mod.claude_code_version = lambda *_a, **_kw: "2.1.336"  # type: ignore[assignment]
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = bswap_cli.main(["claude"])
                out = _plain(buf.getvalue())
                assert rc == 0, out
                assert fake_src.switched_to == [], f"Rotated default login on < 2.1.337: {fake_src.switched_to}"
                assert env.launched_cmds[-1][2] == "1", env.launched_cmds[-1]

                # 2. Installed Claude Code None (unknown): MUST NOT rotate default login under live follower!
                fake_src.switched_to.clear()
                env.launched_cmds.clear()
                hooks_mod.claude_code_version = lambda *_a, **_kw: None  # type: ignore[assignment]
                buf_none = io.StringIO()
                with contextlib.redirect_stdout(buf_none):
                    rc_none = bswap_cli.main(["claude"])
                assert rc_none == 0
                assert fake_src.switched_to == [], f"Rotated default login when version unknown: {fake_src.switched_to}"

                # 3. Installed Claude Code 2.1.337, but live follower itself is still running 2.1.335: MUST NOT rotate!
                fake_src.switched_to.clear()
                env.launched_cmds.clear()
                _write_session_record(env.sessions_dir, pid=os.getpid(), status="idle", version="2.1.335")
                hooks_mod.claude_code_version = lambda *_a, **_kw: "2.1.337"  # type: ignore[assignment]
                buf_old_rec = io.StringIO()
                with contextlib.redirect_stdout(buf_old_rec):
                    rc_old_rec = bswap_cli.main(["claude"])
                assert rc_old_rec == 0
                assert fake_src.switched_to == [], f"Rotated under 2.1.335 follower: {fake_src.switched_to}"

                # 4. Installed Claude Code 2.1.337 AND follower >= 2.1.337, but nothing shows this follower
                # was STARTED with CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG (E8: the variable acts only inside a
                # process launched with it) and the only standby is in another organization: MUST NOT rotate.
                fake_src.switched_to.clear()
                env.launched_cmds.clear()
                _write_session_record(env.sessions_dir, pid=os.getpid(), status="idle", version="2.1.337")
                buf_ok = io.StringIO()
                with contextlib.redirect_stdout(buf_ok):
                    rc_ok = bswap_cli.main(["claude"])
                assert rc_ok == 0
                assert fake_src.switched_to == [], f"Rotated on version alone: {fake_src.switched_to}"
                assert env.launched_cmds[-1][2] == "1", env.launched_cmds[-1]
                assert "not known to have been started" in _plain(buf_ok.getvalue()), buf_ok.getvalue()
            finally:
                hooks_mod.claude_code_version = orig_ver_fn


@contextlib.contextmanager
def _patched(obj: Any, name: str, value: Any):
    old = getattr(obj, name)
    setattr(obj, name, value)
    try:
        yield
    finally:
        setattr(obj, name, old)


def _dialog_off_fleet() -> tuple[_FakeAccountSource, dict[int, tuple[str, ...]]]:
    """Active #1 and standby #2 share org-a; #3 is in org-b and is the HEALTHIEST standby, so a
    pick that ignored the organization would choose it and drop every follower's thinking (E4)."""
    rows = [
        _row(1, "pat", is_active=True, five_hour_pct=5.0, seven_day_pct=10.0, scoped_windows=(("Fable", 10.0),)),
        _row(2, "kim", five_hour_pct=40.0, seven_day_pct=60.0, scoped_windows=(("Fable", 60.0),)),
        _row(3, "lee", five_hour_pct=1.0, seven_day_pct=2.0, scoped_windows=(("Fable", 2.0),)),
    ]
    identities = {
        1: ("pat@example.com", "org-a"),
        2: ("kim@example.com", "org-a"),
        3: ("lee@example.com", "org-b"),
    }
    return _FakeAccountSource(rows), identities


def _launch_on_active(env: Any, fake_src: _FakeAccountSource, env_values: dict[int, str | None]) -> str:
    fake_src.switched_to.clear()
    env.launched_cmds.clear()
    buf = io.StringIO()
    with _patched(bswap_cli, "_process_env_value", lambda pid, key: env_values.get(pid)):
        with contextlib.redirect_stdout(buf):
            rc = bswap_cli.main(["claude", "1"])
    out = _plain(buf.getvalue())
    assert rc == 0, out
    return out


def test_f1_dialog_off_moves_default_login_only_under_proven_followers_in_same_org() -> None:
    """With account_dialog_off on, the default login may move under live followers ONLY when every
    follower's own start-up environment carries CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG on a build that
    honours it, and the standby is in the followers' organization. Anything less, and a follower
    is asked which account to use or loses its thinking (review MUST 2, SHOULD 11)."""
    pid = os.getpid()
    with tempfile.TemporaryDirectory() as tmp:
        fake_src, identities = _dialog_off_fleet()
        with _isolated_cli(
            Path(tmp), fake_source=fake_src, identities=identities, settings={"account_dialog_off": True}
        ) as env, _patched(hooks_mod, "claude_code_version", lambda *_a, **_kw: "2.1.337"):
            rec = _write_session_record(env.sessions_dir, pid=pid, status="idle", version="2.1.337")

            # Proven: env carries the variable -> moves, and to the same-org #2, never the healthier #3.
            out = _launch_on_active(env, fake_src, {pid: "1"})
            assert fake_src.switched_to == ["2"], (fake_src.switched_to, out)
            assert env.launched_cmds[-1][2] == "1", env.launched_cmds[-1]

            # A follower started with plain `claude` (no variable in its environment) still asks.
            out = _launch_on_active(env, fake_src, {pid: None})
            assert fake_src.switched_to == [], out
            assert "not known to have been started" in out, out

            # A value that is not a plain yes counts as asking.
            out = _launch_on_active(env, fake_src, {pid: "0"})
            assert fake_src.switched_to == [], out

            # Proven follower, plus a record that could not be read: that one may ask -> held.
            bad = env.sessions_dir / "4242.json"
            bad.write_text('{"pid": 42', encoding="utf-8")
            out = _launch_on_active(env, fake_src, {pid: "1"})
            assert fake_src.switched_to == [], out
            bad.unlink()

            # The registry read fails outright: nobody is proven -> held.
            def _boom(_d: Any) -> Any:
                raise OSError("registry unreadable")

            with _patched(fleet_mod, "read_registry", _boom):
                out = _launch_on_active(env, fake_src, {pid: "1"})
            assert fake_src.switched_to == [], out

            # A record that does not say its version counts as asking, even with the variable set.
            rec.unlink()
            rec = _write_session_record(env.sessions_dir, pid=pid, status="idle")
            out = _launch_on_active(env, fake_src, {pid: "1"})
            assert fake_src.switched_to == [], out

            # Proven follower, but the only healthy standby is in another organization -> held.
            rec.unlink()
            _write_session_record(env.sessions_dir, pid=pid, status="idle", version="2.1.337")
            fake_src._rows[1] = _row(2, "kim", five_hour_pct=99.0, seven_day_pct=99.5, scoped_windows=(("Fable", 99.5),))
            out = _launch_on_active(env, fake_src, {pid: "1"})
            assert fake_src.switched_to == [], out
            assert "organization" in out, out


def test_f1_unreadable_or_unread_registry_counts_as_a_live_follower() -> None:
    """A session record that could not be read, or a registry read that failed, may hide a live
    follower: the default login must not move under it (review SHOULD 1, SHOULD 12)."""
    row1 = _row(1, "pat", is_active=True, five_hour_pct=5.0, seven_day_pct=10.0, scoped_windows=(("Fable", 10.0),))
    row2 = _row(2, "kim", five_hour_pct=15.0, seven_day_pct=30.0, scoped_windows=(("Fable", 35.0),))
    identities = {1: ("pat@example.com", "org-1"), 2: ("kim@example.com", "org-2")}
    with tempfile.TemporaryDirectory() as tmp:
        fake_src = _FakeAccountSource([row1, row2])
        with _isolated_cli(Path(tmp), fake_source=fake_src, identities=identities) as env:
            # Control: an empty registry rotates (so the holds below are the guard, not the setup).
            buf0 = io.StringIO()
            with contextlib.redirect_stdout(buf0):
                assert bswap_cli.main(["claude", "1"]) == 0
            assert fake_src.switched_to == ["2"], buf0.getvalue()

            # A half-written record -> held, and the reason is said.
            fake_src.switched_to.clear()
            (env.sessions_dir / "4242.json").write_text('{"pid": 42', encoding="utf-8")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                assert bswap_cli.main(["claude", "1"]) == 0
            out = _plain(buf.getvalue())
            assert fake_src.switched_to == [], f"Moved default login past an unreadable record: {out}"
            assert "unreadable" in out, out

            # The registry read itself fails -> held.
            (env.sessions_dir / "4242.json").unlink()
            fake_src.switched_to.clear()

            def _boom(_d: Any) -> Any:
                raise OSError("registry unreadable")

            buf2 = io.StringIO()
            with _patched(fleet_mod, "read_registry", _boom), contextlib.redirect_stdout(buf2):
                assert bswap_cli.main(["claude", "1"]) == 0
            out2 = _plain(buf2.getvalue())
            assert fake_src.switched_to == [], f"Moved default login after a failed registry read: {out2}"
            assert "could not be" in out2, out2


def test_f1_installed_version_probed_once_per_launch() -> None:
    """`claude --version` costs a process spawn (up to 2 s): one launch probes it once and the
    rotation check and the child environment share the answer (review CONSIDER 10)."""
    calls: list[int] = []
    with tempfile.TemporaryDirectory() as tmp:
        fake_src, identities = _dialog_off_fleet()
        with _isolated_cli(
            Path(tmp), fake_source=fake_src, identities=identities, settings={"account_dialog_off": True}
        ) as env, _patched(hooks_mod, "claude_code_version", lambda *_a, **_kw: calls.append(1) or "2.1.337"):
            _write_session_record(env.sessions_dir, pid=os.getpid(), status="idle", version="2.1.337")
            _launch_on_active(env, fake_src, {os.getpid(): "1"})
            assert len(calls) == 1, f"claude --version ran {len(calls)} times in one launch"


def test_f2_fable_guard_owner_skip_is_a_cross_account_resume() -> None:
    """When the Fable Guard skips the session's owner, resuming elsewhere still brings on the
    "Copy to ... and continue" prompt (and across orgs a thinking drop), so it is refused without
    --cross-account and warned with it, exactly like every other cross-account resume (SHOULD 4)."""
    rows = [
        _row(1, "pat", is_active=True, five_hour_pct=5.0, seven_day_pct=10.0, scoped_windows=(("Fable", 10.0),)),
        _row(4, "team", plan_type="claude_team", five_hour_pct=10.0, seven_day_pct=20.0),
        _row(2, "kim", five_hour_pct=15.0, seven_day_pct=30.0, scoped_windows=(("Fable", 30.0),)),
    ]
    identities = {
        1: ("pat@example.com", "org-a"),
        4: ("team@example.com", "org-b"),
        2: ("kim@example.com", "org-a"),
    }
    assert accounts_mod.row_lacks_fable_quota(rows[1]) and not accounts_mod.row_lacks_fable_quota(rows[2])
    with tempfile.TemporaryDirectory() as tmp:
        fake_src = _FakeAccountSource(rows)
        with _isolated_cli(Path(tmp), fake_source=fake_src, identities=identities) as env, _patched(
            bswap_cli, "_resolve_resume_owner_slot", lambda *_a, **_kw: 4
        ):
            def _run(*argv: str) -> tuple[int, str]:
                env.launched_cmds.clear()
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = bswap_cli.main(["claude", *argv])
                return rc, _plain(buf.getvalue())

            # No slot named: refused, nothing launched, and the way to resume on the owner is shown.
            rc, out = _run("--", "--resume", "sid-orbit-7c")
            assert rc != 0 and env.launched_cmds == [], out
            assert "Refusing cross-account resume" in out, out
            assert "bswap claude 4 -- --resume sid-orbit-7c" in out, out

            # Another slot named without --cross-account: refused.
            rc, out = _run("2", "--", "--resume", "sid-orbit-7c")
            assert rc != 0 and env.launched_cmds == [], out

            # With --cross-account: launched on the named slot, with the cross-account warning.
            rc, out = _run("2", "--cross-account", "--", "--resume", "sid-orbit-7c")
            assert rc == 0 and env.launched_cmds[-1][2] == "2", (env.launched_cmds, out)
            assert "Cross-account resume" in out, out

            # Naming the owner itself is allowed (with the explicit-slot Fable warning).
            rc, out = _run("4", "--", "--resume", "sid-orbit-7c")
            assert rc == 0 and env.launched_cmds[-1][2] == "4", (env.launched_cmds, out)


def main() -> int:
    tests = [
        test_f3_settings_defaults_and_normalization,
        test_f1_idle_follower_never_moves_default_login,
        test_f2_resume_owner_routed_variants_and_transcript_path,
        test_f2_resume_refuses_spent_owner_and_allows_cross_account_override,
        test_f2_resume_command_owner_slot_and_fallback,
        test_f3_pinned_admission_refuses_high_pct_and_low_eta_and_warns_explicit,
        test_f2_f4_same_org_two_accounts_resume_routes_to_exact_owner_account,
        test_f1_f9_version_gate_blocks_rotation_under_followers_below_2_1_337,
        test_f1_dialog_off_moves_default_login_only_under_proven_followers_in_same_org,
        test_f1_unreadable_or_unread_registry_counts_as_a_live_follower,
        test_f1_installed_version_probed_once_per_launch,
        test_f2_fable_guard_owner_skip_is_a_cross_account_resume,
    ]
    failed = 0
    for fn in tests:
        try:
            fn()
            print(f"pass  {fn.__name__}")
        except Exception:
            failed += 1
            print(f"FAIL  {fn.__name__}")
            traceback.print_exc()
    print(f"\n{len(tests) - failed} passed, {failed} failed, out of {len(tests)}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
