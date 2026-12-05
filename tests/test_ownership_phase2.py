"""Standalone unit tests for Phase 2 session ownership (F4, F5, F6) + F7 + F8.

Covers:
  - contracts: ``ALERT_ACCOUNT_CHOICE`` in ``ALERT_KINDS``; ``account_dialog_off``,
    ``compaction_early_window_pct`` (clamped 0..25) and the ``belkins_slim_hero``
    default flip.
  - F4: account-level ownership (``accountUuid`` + ``organizationUuid`` from
    ``session-owner`` matched against ``sequence.json`` ``uuid``) beside org-level
    ownership, on followers AND pinned rows; ``detect_workspace_owner_slot`` picks
    the exact account slot first; once-per-file head read for long transcripts.
  - F5: ``awaiting_account_choice`` from the structured ``stored_login_refused``
    record only (never a user prompt quoting "nothing was sent"), cleared by a good
    reply; ``thinking_dropped`` from the informational system notice, cleared by a
    reply that carries thinking; incremental latch path; ``count_session_crossings``
    returns counts only.
  - F6: follower counting helpers and ONE deduped ``ALERT_ACCOUNT_CHOICE`` after a
    real engine switch, suppressed only by ``account_dialog_off`` + a supporting
    Claude Code version; routed through ``notify.detect``.
  - F7: one deduped fleet notification naming live pinned sessions on a hot slot.
  - F8: ``.compact_armed.json`` published atomically at 0600 only on change;
    ``.compact_marks.jsonl`` consumed incrementally; cross-org switch at a
    follower's compaction boundary, never same-org, never inside cooldown/grace,
    never for a pinned profile's mark.

Must run standalone without ``app.py`` or ``rumps``::

    CC_USAGE_WIDGET_NO_REVEAL=1 python3 tests/test_ownership_phase2.py
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import os
import stat
import sys
import tempfile
import time
import traceback
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")

from cc_usage_widget import accounts as accounts_mod  # noqa: E402
from cc_usage_widget import contracts as contracts_mod  # noqa: E402
from cc_usage_widget import fleet as fleet_mod  # noqa: E402
from cc_usage_widget import notify as notify_mod  # noqa: E402
from cc_usage_widget.contracts import VENDOR_CLAUDE, AccountRow  # noqa: E402

ORG_A = "00000000-0000-4000-8000-00000000000a"
ORG_B = "00000000-0000-4000-8000-00000000000b"
ACCT_1 = "11111111-0000-4000-8000-000000000001"
ACCT_2 = "11111111-0000-4000-8000-000000000002"
ACCT_X = "11111111-0000-4000-8000-0000000000ff"
SID = "5e551011-0000-4000-8000-000000000001"
CWD = "/Users/dev/work/ownership-sandbox"
REFUSAL_TEXT = (
    "This session belongs to another account, so nothing was sent. "
    "Send a message to choose which account to use."
)
THINKING_TEXT = "Claude can\u2019t use thinking from another organization"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _row(
    slot: int,
    alias: str,
    *,
    is_active: bool = False,
    five_hour_pct: float | None = 10.0,
    seven_day_pct: float | None = 25.0,
    scoped_windows: tuple[tuple[str, float], ...] = (),
    disabled: bool = False,
) -> AccountRow:
    return AccountRow(
        slot=slot,
        alias=alias,
        email=f"{alias}@example.com",
        is_active=is_active,
        five_hour_pct=five_hour_pct,
        seven_day_pct=seven_day_pct,
        scoped_windows=scoped_windows,
        disabled=disabled,
        switchable=True,
        plan_type="claude_max_20x",
        vendor=VENDOR_CLAUDE,
    )


def _owner_record(acct: str, org: str) -> dict[str, Any]:
    return {"type": "session-owner", "accountUuid": acct, "organizationUuid": org, "sessionId": SID}


def _refusal_record() -> dict[str, Any]:
    return {
        "type": "assistant",
        "isApiErrorMessage": True,
        "isSidechain": False,
        "error": "invalid_request",
        "apiError": "stored_login_refused",
        "message": {
            "type": "message",
            "role": "assistant",
            "model": "<synthetic>",
            "content": [{"type": "text", "text": REFUSAL_TEXT}],
        },
        "timestamp": "2026-12-05T01:00:00Z",
    }


def _reply(*, thinking: bool = False) -> dict[str, Any]:
    content: list[dict[str, Any]] = [{"type": "text", "text": "done"}]
    if thinking:
        content.insert(0, {"type": "thinking", "thinking": "..."})
    return {
        "type": "assistant",
        "message": {
            "role": "assistant",
            "model": "claude-fable-5-2",
            "content": content,
            "usage": {"input_tokens": 10, "output_tokens": 5},
        },
    }


def _thinking_notice() -> dict[str, Any]:
    return {
        "type": "system",
        "subtype": "informational",
        "level": "warning",
        "isMeta": False,
        "isSidechain": False,
        "content": THINKING_TEXT,
    }


def _user_prompt(text: str) -> dict[str, Any]:
    return {"type": "user", "message": {"role": "user", "content": text}}


def _jsonl(*records: dict[str, Any]) -> str:
    return "".join(json.dumps(r) + "\n" for r in records)


def _write_sequence(backup: Path, accounts: dict[int, tuple[str, str, str]]) -> None:
    backup.mkdir(parents=True, exist_ok=True)
    payload = {
        "activeAccountNumber": 1,
        "accounts": {
            str(slot): {"email": email, "organizationUuid": org, "uuid": acct}
            for slot, (email, org, acct) in accounts.items()
        },
    }
    (backup / "sequence.json").write_text(json.dumps(payload), encoding="utf-8")


@contextlib.contextmanager
def _env(**values: str | None) -> Iterator[None]:
    saved = {k: os.environ.get(k) for k in values}
    try:
        for k, v in values.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        yield
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


@contextlib.contextmanager
def _sandbox() -> Iterator[Path]:
    """``<tmp>/sessions`` (registry, env-pointed) + ``<tmp>/projects/<slug>``."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "sessions").mkdir()
        (root / "projects" / fleet_mod._candidate_project_slugs(CWD)[0]).mkdir(parents=True)
        with _env(CC_USAGE_WIDGET_SESSIONS_DIR=str(root / "sessions")):
            fleet_mod._HEAD_OWNER_CACHE.clear()
            yield root


def _transcript(root: Path) -> Path:
    return root / "projects" / fleet_mod._candidate_project_slugs(CWD)[0] / f"{SID}.jsonl"


def _registry(root: Path, name: str, **fields: Any) -> None:
    record = {"pid": os.getpid(), "kind": "interactive", "cwd": CWD, "sessionId": SID, "status": "idle"}
    record.update(fields)
    (root / "sessions" / f"{name}.json").write_text(json.dumps(record), encoding="utf-8")


IDENT_SAME_ORG = {
    1: ("one@example.com", ORG_A, ACCT_1),
    2: ("two@example.com", ORG_A, ACCT_2),
    3: ("three@example.com", ORG_B, ACCT_X),
}


# ---------------------------------------------------------------------------
# contracts
# ---------------------------------------------------------------------------


def test_contracts_alert_kind_and_ownership_settings() -> None:
    assert contracts_mod.ALERT_ACCOUNT_CHOICE == "account_choice"
    assert contracts_mod.ALERT_ACCOUNT_CHOICE in contracts_mod.ALERT_KINDS
    d = contracts_mod.SETTINGS_DEFAULTS
    assert d["account_dialog_off"] is False
    assert d["compaction_early_window_pct"] == 10.0
    assert d["belkins_slim_hero"] is True
    norm = contracts_mod.normalize_settings
    assert norm({"compaction_early_window_pct": 40})["compaction_early_window_pct"] == 25.0
    assert norm({"compaction_early_window_pct": -3})["compaction_early_window_pct"] == 0.0
    assert norm({"compaction_early_window_pct": "x"})["compaction_early_window_pct"] == 10.0
    assert norm({"compaction_early_window_pct": float("nan")})["compaction_early_window_pct"] == 10.0
    assert norm({"compaction_early_window_pct": 7})["compaction_early_window_pct"] == 7.0
    assert norm({"account_dialog_off": 1})["account_dialog_off"] is True
    assert norm({"account_dialog_off": "yes"})["account_dialog_off"] is False
    assert norm({})["belkins_slim_hero"] is True


# ---------------------------------------------------------------------------
# F4 - account-level ownership
# ---------------------------------------------------------------------------


def test_f4_sequence_identities_carry_account_uuid_and_stay_backward_compatible() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        backup = Path(tmp)
        _write_sequence(backup, IDENT_SAME_ORG)
        full = fleet_mod.account_full_identities(backup)
        assert full[2] == ("two@example.com", ORG_A, ACCT_2), full
        legacy = fleet_mod.account_identities(backup)
        assert legacy[2] == ("two@example.com", ORG_A), legacy
        assert all(len(v) == 2 for v in legacy.values())
        assert fleet_mod.account_uuids(backup) == {1: ACCT_1, 2: ACCT_2, 3: ACCT_X}


def test_f4_account_and_org_ownership_are_separate_facts() -> None:
    with _sandbox() as root:
        _transcript(root).write_text(
            _jsonl(_owner_record(ACCT_2, ORG_A), _user_prompt("hi"), _reply()), encoding="utf-8"
        )
        proj = root / "projects"
        # Same org, different account: thinking preserved, but the session asks.
        got = fleet_mod.detect_workspace_owner(
            CWD, IDENT_SAME_ORG, current_slot=1, session_id=SID, projects_root=proj
        )
        assert got == (1, False, 2, True), got
        # On its own account: nothing shifted.
        got = fleet_mod.detect_workspace_owner(
            CWD, IDENT_SAME_ORG, current_slot=2, session_id=SID, projects_root=proj
        )
        assert got == (2, False, 2, False), got
        # Cross-org: account-first picks the EXACT owner slot (2), not the org's first slot (1).
        owner, shifted = fleet_mod.detect_workspace_owner_slot(
            CWD, IDENT_SAME_ORG, current_slot=3, session_id=SID, projects_root=proj
        )
        assert (owner, shifted) == (2, True), (owner, shifted)
        # Same org via the legacy 2-tuple API stays the current slot (shared-org rule).
        owner, shifted = fleet_mod.detect_workspace_owner_slot(
            CWD,
            {s: v[:2] for s, v in IDENT_SAME_ORG.items()},
            current_slot=2,
            session_id=SID,
            projects_root=proj,
            account_uuids={s: v[2] for s, v in IDENT_SAME_ORG.items()},
        )
        assert (owner, shifted) == (2, False), (owner, shifted)


def test_f4_one_account_in_two_orgs_matches_on_the_pair() -> None:
    idents = {
        4: ("p@example.com", ORG_A, ACCT_X),
        5: ("p@example.com", ORG_B, ACCT_X),
    }
    with _sandbox() as root:
        _transcript(root).write_text(_jsonl(_owner_record(ACCT_X, ORG_B), _reply()), encoding="utf-8")
        got = fleet_mod.detect_workspace_owner(
            CWD, idents, current_slot=4, session_id=SID, projects_root=root / "projects"
        )
        assert got[2] == 5 and got[3] is True, got


def test_f4_long_transcript_reads_the_head_once_for_its_owner() -> None:
    with _sandbox() as root:
        path = _transcript(root)
        filler = _user_prompt("z" * 2000)
        with path.open("w", encoding="utf-8") as fh:
            fh.write(json.dumps(_owner_record(ACCT_2, ORG_A)) + "\n")
            for _ in range(200):  # ~400 KiB: the owner record is far outside every tail
                fh.write(json.dumps(filler) + "\n")
            fh.write(json.dumps({"type": "system", "organizationUuid": ORG_A}) + "\n")
        assert path.stat().st_size > 300 * 1024
        got = fleet_mod.detect_workspace_owner(
            CWD, IDENT_SAME_ORG, current_slot=1, session_id=SID, projects_root=root / "projects"
        )
        assert got == (1, False, 2, True), got
        reads: list[int] = []
        orig = fleet_mod._OWNER_HEAD_BYTES
        real_open = Path.open

        def counting_open(self: Path, *a: Any, **kw: Any) -> Any:
            fh = real_open(self, *a, **kw)
            if self == path:
                reads.append(1)
            return fh

        Path.open = counting_open  # type: ignore[method-assign]
        try:
            got2 = fleet_mod.detect_workspace_owner(
                CWD, IDENT_SAME_ORG, current_slot=1, session_id=SID, projects_root=root / "projects"
            )
        finally:
            Path.open = real_open  # type: ignore[method-assign]
        assert got2 == got
        assert len(reads) == 1, ("the head was read again", reads)
        assert orig == 32 * 1024


def test_f4_f5_collect_populates_account_owner_and_awaiting_choice_on_followers() -> None:
    with _sandbox() as root:
        backup = root / "backup"
        _write_sequence(backup, IDENT_SAME_ORG)
        _transcript(root).write_text(
            _jsonl(
                _owner_record(ACCT_2, ORG_A),
                _user_prompt("please continue; nothing was sent earlier"),
                _reply(),
                _user_prompt("go"),
                _refusal_record(),
            ),
            encoding="utf-8",
        )
        _registry(root, "follower", entrypoint="cli")
        snap = fleet_mod.collect(backup_dir=backup, active_slot=1, latch=fleet_mod.LimitLatch())
        follower = next(r for r in snap.sessions if not r.pinned)
        assert follower.owner_slot == 1 and follower.org_shifted is False, follower
        assert follower.owner_account_slot == 2 and follower.account_shifted is True, follower
        assert follower.awaiting_account_choice is True, follower
        assert follower.thinking_dropped is False
        # Unchanged registry stamps survive the ``replace`` (SessionRow invariant).
        assert follower.entrypoint == "cli"


def test_f4_session_row_defaults_keep_old_callers_working() -> None:
    row = fleet_mod.SessionRow(pid=1, cwd="/x")
    assert row.owner_account_slot is None
    assert row.account_shifted is False
    assert row.awaiting_account_choice is False
    assert row.thinking_dropped is False
    assert "bswap run" in fleet_mod.PIN_HINT and "followers" in fleet_mod.PIN_HINT


# ---------------------------------------------------------------------------
# F5 - machine-readable transcript detection
# ---------------------------------------------------------------------------


def _own(*records: dict[str, Any]) -> tuple[bool, bool]:
    raw = _jsonl(*records).encode("utf-8")
    return fleet_mod._analyze_ownership_tail(raw, truncated=False)


def test_f5_refusal_detection_is_structured_and_clears_on_a_good_reply() -> None:
    assert _own(_refusal_record()) == (True, False)
    # A refusal without apiError but flagged as an API error with the exact text.
    rec = _refusal_record()
    rec.pop("apiError")
    assert _own(rec) == (True, False)
    # Bare phrases in user prompts, or in a normal assistant reply, never count.
    assert _own(_user_prompt(REFUSAL_TEXT)) == (False, False)
    assert _own(_user_prompt("nothing was sent")) == (False, False)
    quoting = _reply()
    quoting["message"]["content"] = [{"type": "text", "text": REFUSAL_TEXT}]
    assert _own(quoting) == (False, False)
    # Cleared by a subsequent non-error assistant reply; a user prompt does not clear.
    assert _own(_refusal_record(), _user_prompt("which?"), _reply()) == (False, False)
    assert _own(_refusal_record(), _user_prompt("which?")) == (True, False)


def test_f5_thinking_drop_detection_and_release() -> None:
    assert _own(_thinking_notice()) == (False, True)
    # Wrong shape (user, or a system record of another subtype) never counts.
    assert _own(_user_prompt(THINKING_TEXT)) == (False, False)
    other = _thinking_notice()
    other["subtype"] = "api_error"
    assert _own(other) == (False, False)
    # A plain reply keeps it; a reply carrying thinking (thinking works again) clears it.
    assert _own(_thinking_notice(), _reply()) == (False, True)
    assert _own(_thinking_notice(), _reply(thinking=True)) == (False, False)


def test_f5_latch_path_tracks_ownership_incrementally() -> None:
    with _sandbox() as root:
        path = _transcript(root)
        path.write_text(_jsonl(_owner_record(ACCT_2, ORG_A), _refusal_record()), encoding="utf-8")
        latch = fleet_mod.LimitLatch()
        record = {"pid": os.getpid(), "sessionId": SID, "cwd": CWD, "kind": "interactive"}
        notices: dict[int, dict[str, Any]] = {}
        fleet_mod.detect_session_interruptions(
            root / "sessions", [root / "projects"], records=[record], latch=latch, notices=notices
        )
        assert notices.get(os.getpid(), {}).get("awaiting_account_choice") is True, notices
        # Unchanged transcript: answered from the latch with no read.
        notices.clear()
        fleet_mod.detect_session_interruptions(
            root / "sessions", [root / "projects"], records=[record], latch=latch, notices=notices
        )
        assert notices.get(os.getpid(), {}).get("awaiting_account_choice") is True, notices
        with path.open("a", encoding="utf-8") as fh:
            fh.write(_jsonl(_user_prompt("copy"), _reply(), _thinking_notice()))
        notices.clear()
        fleet_mod.detect_session_interruptions(
            root / "sessions", [root / "projects"], records=[record], latch=latch, notices=notices
        )
        got = notices.get(os.getpid(), {})
        assert got.get("awaiting_account_choice") is False and got.get("thinking_dropped") is True, notices
        # The latch kept the account mark, so the owner hint names it without a read.
        tail_cache: dict[Path, tuple[bytes, int]] = {}
        fleet_mod.detect_session_interruptions(
            root / "sessions", [root / "projects"], records=[record], latch=latch, tail_cache=tail_cache
        )
        hint = tail_cache[path]
        assert fleet_mod._extract_owner_account_from_tail(hint[0], start=hint[1]) == (ACCT_2, ORG_A)
        # ...and the hint never disturbs the org lookup (no org in it here).
        assert fleet_mod._extract_owner_org_from_tail(hint[0], start=hint[1]) in (None, ORG_A)


def test_f5_count_session_crossings_returns_counts_only() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        proj = Path(tmp) / "projects"
        (proj / "a").mkdir(parents=True)
        (proj / "b").mkdir()
        (proj / "a" / "s1.jsonl").write_text(
            _jsonl(_refusal_record(), _reply(), _refusal_record()), encoding="utf-8"
        )
        (proj / "a" / "s2.jsonl").write_text(_jsonl(_thinking_notice(), _reply()), encoding="utf-8")
        (proj / "b" / "s3.jsonl").write_text(
            _jsonl(_user_prompt(REFUSAL_TEXT), _user_prompt(THINKING_TEXT)), encoding="utf-8"
        )
        old = proj / "b" / "old.jsonl"
        old.write_text(_jsonl(_refusal_record()), encoding="utf-8")
        stale = time.time() - 30 * 86400
        os.utime(old, (stale, stale))
        got = fleet_mod.count_session_crossings(proj)
        assert got == {
            "files_scanned": 3,
            "account_choice_events": 2,
            "account_choice_sessions": 1,
            "thinking_dropped_events": 1,
            "thinking_dropped_sessions": 1,
        }, got
        assert all(isinstance(v, int) for v in got.values())
        assert fleet_mod.count_session_crossings(proj, max_files=1)["files_scanned"] == 1
        assert fleet_mod.count_session_crossings(Path(tmp) / "missing")["files_scanned"] == 0


# ---------------------------------------------------------------------------
# F6 - followers + the account-choice alert
# ---------------------------------------------------------------------------


def test_f6_follower_helpers_and_dialog_off_version_gate() -> None:
    assert accounts_mod.account_dialog_off_supported("2.1.337 (Claude Code)")
    assert accounts_mod.account_dialog_off_supported("2.2.0")
    assert not accounts_mod.account_dialog_off_supported("2.1.336")
    assert not accounts_mod.account_dialog_off_supported("")
    assert not accounts_mod.account_dialog_off_supported(None)
    records = [
        {"kind": "interactive", "entrypoint": "cli", "version": "2.1.337", "pid": 101},
        {"kind": "interactive", "entrypoint": "cli", "version": "2.1.300", "pid": 102},
        {"kind": "interactive", "entrypoint": "cli", "pid": 103},
        {"kind": "interactive", "entrypoint": "sdk-cli", "version": "2.1.337", "pid": 104},
    ]
    assert accounts_mod.count_live_followers(records) == 3
    assert accounts_mod.count_asking_followers(records) == 3
    # E8: the variable acts only inside a process started with it. The version alone
    # proves nothing, so without the process's own environment every follower asks.
    assert accounts_mod.count_asking_followers(records, account_dialog_off=True) == 3
    started_off = {101: "1", 102: "1", 103: "1"}
    env = lambda pid, key: started_off.get(pid) if key == accounts_mod.DIALOG_OFF_ENV else None  # noqa: E731
    assert accounts_mod.count_asking_followers(records, account_dialog_off=True, env_value=env) == 2
    # Started without it (or with a value that is not a plain yes): it asks.
    for value in (None, "", "0", "maybe"):
        started_off[101] = value
        assert accounts_mod.count_asking_followers(records, account_dialog_off=True, env_value=env) == 3, value
    sessions = [
        fleet_mod.SessionRow(pid=1, cwd="/a", owner_account_slot=7, owner_slot=7),
        fleet_mod.SessionRow(pid=2, cwd="/b", owner_slot=7),
        fleet_mod.SessionRow(pid=3, cwd="/c", owner_account_slot=9, owner_slot=7),
        fleet_mod.SessionRow(pid=4, cwd="/d"),
        fleet_mod.SessionRow(pid=5, cwd="/e", pinned=True, owner_account_slot=9),
        fleet_mod.SessionRow(pid=6, cwd="/f", entrypoint="sdk-cli", owner_slot=7),
    ]
    assert fleet_mod.followers_by_owner(sessions) == {7: 2, 9: 1, None: 1}
    src = accounts_mod.SwapAccountSource(settings={})
    assert src.live_follower_count() == 0
    src.note_fleet_sessions(sessions)
    assert src.live_follower_count() == 4
    assert src.live_followers_by_owner() == {7: 2, 9: 1, None: 1}
    assert src.live_followers_by_owner(sessions[:1]) == {7: 1}


class _FakeSwitcher:
    def __init__(self) -> None:
        self.switched_to: list[str] = []

    def switch_to(self, identifier: str, json_output: bool = True) -> dict[str, Any]:
        self.switched_to.append(str(identifier))
        return {"switched": True}


def _engine_source(
    rows: tuple[AccountRow, ...], *, settings: dict[str, Any], backup: Path | None = None
) -> tuple[accounts_mod.SwapAccountSource, Any, _FakeSwitcher]:
    switcher = _FakeSwitcher()
    backend = SimpleNamespace(switcher=switcher, backup_dir=backup)
    src = accounts_mod.SwapAccountSource(settings=settings)
    src._rows_cache = rows
    src._alias_by_slot = {r.slot: r.alias for r in rows}
    src._backend = backend  # type: ignore[assignment]
    src.autoswitch_enabled = lambda: True  # type: ignore[method-assign]
    src._backend_or_none = lambda: backend  # type: ignore[method-assign]
    src._refresh_after_switch = lambda: None  # type: ignore[method-assign]

    class _Engine:
        settings = SimpleNamespace(threshold=90.0, weekly_threshold=88.0, interval_seconds=30)
        emit: dict[str, Any] | None = None

        def tick(self) -> str:
            if self.emit is not None:
                ref = dict(self.emit)
                src._on_engine_event(
                    SimpleNamespace(kind="switch", dry_run=False, to_ref=ref, human=lambda: "switched")
                )
            return "ok"

    engine = _Engine()
    src._ensure_engine = lambda: engine  # type: ignore[method-assign]
    return src, engine, switcher


def test_f6_one_deduped_account_choice_alert_after_a_real_switch() -> None:
    rows = (_row(1, "vlad", is_active=True, seven_day_pct=95.0), _row(2, "ana"))
    with _sandbox() as root:
        _registry(root, "a", entrypoint="cli", version="2.1.337")
        _registry(root, "b", entrypoint="cli", version="2.1.300")
        _registry(root, "c", entrypoint="sdk-cli", version="2.1.337")
        src, engine, _sw = _engine_source(rows, settings={"belkins_thinking_guard": False})
        # No switch -> no alert.
        assert src.evaluate_autoswitch() is None
        assert src.current_alert() is None
        engine.emit = {"number": 2, "email": "ana@example.com"}
        src._next_tick_at = 0.0
        assert src.evaluate_autoswitch() == "ana"
        # Formatted once from the structured verdict: a slot number and a count,
        # never the alias (a person's name on a shared screen).
        want = (
            contracts_mod.ALERT_ACCOUNT_CHOICE,
            "2 sessions are asking which account to use (switched to #2) — send each a message to choose",
        )
        assert src.current_alert() == want, src.current_alert()
        assert src.account_choice_alert() == want
        choice = src.account_choice_state()
        assert choice is not None and (choice.slot, choice.count) == (2, 2), choice
        assert src.live_follower_count() == 2
        events = [line for line in src.recent_events() if "will ask which account" in line]
        assert len(events) == 1, events
        # Routed through notify: one event keyed on the episode, and the same
        # episode keeps one key.
        snap = SimpleNamespace(alert=want, account_choice=choice, accounts=(), sessions=())
        evs = [e for e in notify_mod.detect(None, snap, threshold=90.0) if e.key.startswith("alert:account_choice:")]
        assert len(evs) == 1, evs
        assert evs[0].key == f"alert:account_choice:e{choice.episode}", evs[0].key
        again = [e.key for e in notify_mod.detect(snap, snap, threshold=90.0) if e.key.startswith("alert:account_choice:")]
        assert again == [], again
        assert evs[0].key in notify_mod.retained_keys(snap, threshold=90.0)
        assert "@" not in evs[0].text and "/" not in evs[0].text
        # It ages out.
        src._wall = lambda: time.time() + accounts_mod.ACCOUNT_CHOICE_ALERT_TTL_S + 5
        assert src.account_choice_alert() is None


def test_f6_dialog_off_suppresses_only_with_a_supporting_version() -> None:
    rows = (_row(1, "vlad", is_active=True), _row(2, "ana"))
    with _sandbox() as root:
        _registry(root, "a", entrypoint="cli", version="2.1.337")
        src, engine, _sw = _engine_source(
            rows, settings={"belkins_thinking_guard": False, "account_dialog_off": True}
        )
        # E8: the variable acts only inside a process started with it, so the engine reads
        # the follower's own start-up environment (here a recorder keyed by pid).
        started_off = {os.getpid(): "1"}
        src._env_value_reader = lambda pid, key: (  # type: ignore[attr-defined]
            started_off.get(pid) if key == accounts_mod.DIALOG_OFF_ENV else None
        )
        engine.emit = {"number": 2}
        assert src.evaluate_autoswitch() == "ana"
        assert src.current_alert() is None
        # The same follower started WITHOUT the variable is asked, whatever its version
        # (the re-read of 5 Dec 2026: the engine had withheld the alert on the version alone).
        started_off.clear()
        src._registry_stash = None
        src._next_tick_at = 0.0
        assert src.evaluate_autoswitch() == "ana"
        alert = src.current_alert()
        assert alert is not None and alert[1].startswith("A session is asking"), alert
        started_off[os.getpid()] = "1"
        _registry(root, "b", entrypoint="cli", version="2.1.200", pid=os.getppid())
        src._registry_stash = None
        src._next_tick_at = 0.0
        assert src.evaluate_autoswitch() == "ana"
        alert = src.current_alert()
        assert alert is not None and alert[0] == contracts_mod.ALERT_ACCOUNT_CHOICE, alert
        assert alert[1].startswith("A session is asking"), alert
        # Without the opt-in every follower asks.
        src._settings_obj = {"belkins_thinking_guard": False, "account_dialog_off": False}
        src._registry_stash = None
        src._next_tick_at = 0.0
        assert src.evaluate_autoswitch() == "ana"
        assert src.current_alert()[1].startswith("2 sessions are asking"), src.current_alert()


# ---------------------------------------------------------------------------
# F7 - pinned sessions on a hot slot
# ---------------------------------------------------------------------------


def test_f7_pinned_threshold_notification_names_live_pinned_sessions() -> None:
    hot = _row(3, "team", five_hour_pct=20.0, seven_day_pct=90.0)
    cool = _row(4, "spare", five_hour_pct=20.0, seven_day_pct=40.0)
    sessions = (
        fleet_mod.SessionRow(pid=11, cwd="/w/one", name="s1", slot=3, pinned=True),
        fleet_mod.SessionRow(pid=12, cwd="/w/two", slot=3, pinned=True),
        fleet_mod.SessionRow(pid=13, cwd="/w/three", name="fol", slot=3, pinned=False),
        fleet_mod.SessionRow(pid=14, cwd="/w/four", name="s4", slot=4, pinned=True),
    )
    snap = SimpleNamespace(accounts=(hot, cool), sessions=sessions)
    events = [e for e in notify_mod.detect(None, snap, threshold=95.0) if e.kind == "pinned-threshold"]
    assert [e.key for e in events] == ["pinned-threshold:3"], events
    assert events[0].message == "#3 at 90%: finish or hand off s1, two", events[0].message
    assert events[0].scope == notify_mod.SCOPE_FLEET
    # Deduped: a second identical snapshot raises nothing new, and the key is retained.
    assert not [e for e in notify_mod.detect(snap, snap, threshold=95.0) if e.kind == "pinned-threshold"]
    assert "pinned-threshold:3" in notify_mod.retained_keys(snap, threshold=95.0)
    # No pinned session on the slot -> nothing.
    quiet = SimpleNamespace(accounts=(hot,), sessions=sessions[2:3])
    assert not [e for e in notify_mod.detect(None, quiet, threshold=95.0) if e.kind == "pinned-threshold"]


# ---------------------------------------------------------------------------
# F8 - compaction boundary
# ---------------------------------------------------------------------------


def _mark(*, config_dir: str = "", ts: float | None = None) -> dict[str, Any]:
    if sys.platform == "darwin":
        event, source = "PreCompact", "auto"
    else:
        event, source = "SessionStart", "compact"
    return {
        "ts": time.time() if ts is None else ts,
        "event": event,
        "source": source,
        "session_id": SID,
        "config_dir": config_dir,
    }


def _compaction_source(
    tmp: Path, *, target_org: str = ORG_B, active_weekly: float = 81.0
) -> tuple[accounts_mod.SwapAccountSource, _FakeSwitcher]:
    backup = tmp / "backup"
    _write_sequence(
        backup,
        {
            1: ("vlad@example.com", ORG_A, ACCT_1),
            2: ("ana@example.com", target_org, ACCT_2),
        },
    )
    rows = (
        _row(1, "vlad", is_active=True, seven_day_pct=active_weekly),
        _row(2, "ana", seven_day_pct=10.0),
        _row(5, "hot", seven_day_pct=91.0),
    )
    src, _engine, switcher = _engine_source(
        rows, settings={"belkins_thinking_guard": False, "belkins_fable_guard": True}, backup=backup
    )
    src._compact_home = tmp
    return src, switcher


def test_f8_armed_state_published_atomically_only_on_change() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        src, _sw = _compaction_source(tmp)
        path = tmp / accounts_mod.COMPACT_ARMED_FILENAME
        assert src._publish_compact_armed() is True
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["armed"] is True and data["cross_org"] is True, data
        assert data["from_slot"] == 1 and data["to_slot"] == 2, data
        assert data["pinned_warn_slots"] == [5], data
        assert isinstance(data["ts"], float)
        assert set(data) == {"armed", "ts", "from_slot", "to_slot", "cross_org", "pinned_warn_slots"}
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        writes: list[Path] = []
        real = accounts_mod._write_private_json_atomic
        accounts_mod._write_private_json_atomic = lambda p, d: writes.append(p) or real(p, d)  # type: ignore[assignment]
        try:
            assert src._publish_compact_armed() is False
            assert writes == []
            # Outside the early window -> disarms (one write).
            src._rows_cache = (_row(1, "vlad", is_active=True, seven_day_pct=40.0), _row(2, "ana"))
            assert src._publish_compact_armed() is True
            assert len(writes) == 1
        finally:
            accounts_mod._write_private_json_atomic = real  # type: ignore[assignment]
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["armed"] is False and data["pinned_warn_slots"] == [], data
        assert not list(tmp.glob("*.tmp"))


def test_f8_same_org_target_never_arms() -> None:
    with tempfile.TemporaryDirectory() as t:
        src, _sw = _compaction_source(Path(t), target_org=ORG_A)
        plan = src._compaction_plan()
        assert plan["to_slot"] == 2 and plan["cross_org"] is False and plan["armed"] is False, plan


def test_f8_follower_compaction_triggers_cross_org_switch_with_guards() -> None:
    with _sandbox() as tmp:
        marks = tmp / accounts_mod.COMPACT_MARKS_FILENAME
        marks.write_text(_jsonl(_mark(ts=time.time() - 5)), encoding="utf-8")
        src, switcher = _compaction_source(tmp)
        # First sighting records the end of the file: history is never replayed.
        assert src._maybe_switch_at_compaction() is None
        assert switcher.switched_to == []

        # A pinned profile's mark does not trigger.
        with marks.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(_mark(config_dir="/x/.claude-swap-backup/sessions/2-a")) + "\n")
        assert src.evaluate_autoswitch() in (None, "ana")
        assert switcher.switched_to == []

        # Manual grace blocks.
        src._manual_hold_until = time.monotonic() + 100.0
        with marks.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(_mark()) + "\n")
        assert src._maybe_switch_at_compaction() is None
        assert switcher.switched_to == []
        src._manual_hold_until = 0.0

        # Cooldown blocks.
        src._last_switch_wall = time.time() - 30.0
        with marks.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(_mark()) + "\n")
        assert src._maybe_switch_at_compaction() is None
        assert switcher.switched_to == []
        src._last_switch_wall = 0.0

        # A follower's compaction while within the early window -> cross-org switch.
        with marks.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(_mark()) + "\n")
        assert src._maybe_switch_at_compaction() == "ana"
        assert switcher.switched_to == ["2"], switcher.switched_to
        assert any("compaction boundary" in line for line in src.recent_events())

        # Immediately after: the cooldown holds even with another mark.
        with marks.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(_mark()) + "\n")
        assert src._maybe_switch_at_compaction() is None
        assert switcher.switched_to == ["2"]


def test_f8_compaction_never_switches_to_a_same_org_target_or_when_quiet() -> None:
    with _sandbox() as tmp:
        marks = tmp / accounts_mod.COMPACT_MARKS_FILENAME
        marks.write_text("", encoding="utf-8")
        src, switcher = _compaction_source(tmp, target_org=ORG_A)
        assert src._maybe_switch_at_compaction() is None
        with marks.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(_mark()) + "\n")
        assert src._maybe_switch_at_compaction() is None
        assert switcher.switched_to == []
    with _sandbox() as tmp:
        marks = tmp / accounts_mod.COMPACT_MARKS_FILENAME
        marks.write_text("", encoding="utf-8")
        # Active far below the weekly line (40% < 88 - 10): nothing pending.
        src, switcher = _compaction_source(tmp, active_weekly=40.0)
        assert src._maybe_switch_at_compaction() is None
        with marks.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(_mark()) + "\n")
        assert src._maybe_switch_at_compaction() is None
        assert switcher.switched_to == []
        # ...but a Thinking-Guard-armed handoff counts as pending.
        src._handoff_armed = True
        with marks.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(_mark()) + "\n")
        assert src._maybe_switch_at_compaction() == "ana"


def test_f8_marks_reader_is_incremental_and_survives_rotation() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        marks = tmp / accounts_mod.COMPACT_MARKS_FILENAME
        marks.write_text(_jsonl(_mark(ts=1.0)), encoding="utf-8")
        src = accounts_mod.SwapAccountSource(settings={})
        src._compact_home = tmp
        assert src._read_new_compact_marks() == []
        now = time.time()
        with marks.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(_mark(ts=now + 1)) + "\n" + '{"ts": ')  # half a line still being written
        got = src._read_new_compact_marks()
        assert len(got) == 1 and got[0]["ts"] == now + 1, got
        assert src._read_new_compact_marks() == []
        with marks.open("a", encoding="utf-8") as fh:
            fh.write(f"{now + 2}, \"event\": \"PreCompact\", \"config_dir\": \"\"}}\n")
        got = src._read_new_compact_marks()
        assert len(got) == 1 and got[0]["ts"] == now + 2, got
        # Rotation (rewritten tail-bounded file): old lines are not replayed.
        marks.unlink()
        marks.write_text(_jsonl(_mark(ts=now + 1), _mark(ts=now + 3)), encoding="utf-8")
        got = src._read_new_compact_marks()
        assert [m["ts"] for m in got] == [now + 3], got


def test_f8_first_mark_on_newly_created_file_not_swallowed_and_integer_ts_tolerated() -> None:
    # Fresh install (`bswap hooks on`): `.compact_marks.jsonl` does not exist yet.
    with _sandbox() as tmp:
        marks = tmp / accounts_mod.COMPACT_MARKS_FILENAME
        assert not marks.exists()
        wall_now = 1_700_000_100.85
        src, switcher = _compaction_source(tmp)
        src._wall = lambda: wall_now
        # First poll before any compaction: file absent -> records (None, 0), no error.
        assert src._maybe_switch_at_compaction() is None
        assert switcher.switched_to == []
        # Very first PreCompact hook creates the file in the SAME second with `date +%s`
        # integer timestamp (1_700_000_100 < 1_700_000_100.85). Must NOT be swallowed!
        marks.write_text(_jsonl(_mark(ts=int(wall_now))), encoding="utf-8")
        assert src._maybe_switch_at_compaction() == "ana"
        assert switcher.switched_to == ["2"], switcher.switched_to

    # Pre-existing file at daemon startup still jumps to EOF (history is not replayed),
    # while a subsequent integer-second mark in the same second still qualifies.
    with _sandbox() as tmp:
        marks = tmp / accounts_mod.COMPACT_MARKS_FILENAME
        wall_now = 1_700_000_200.90
        marks.write_text(_jsonl(_mark(ts=int(wall_now) - 20)), encoding="utf-8")
        src, switcher = _compaction_source(tmp)
        src._wall = lambda: wall_now
        assert src._maybe_switch_at_compaction() is None
        assert switcher.switched_to == []
        # Stale mark older than max age is still rejected even when newly written.
        with marks.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(_mark(ts=int(wall_now) - 700)) + "\n")
        assert src._maybe_switch_at_compaction() is None
        assert switcher.switched_to == []
        # Live integer-second mark (`date +%s` == 1_700_000_200) in the same second switches.
        with marks.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(_mark(ts=int(wall_now))) + "\n")
        assert src._maybe_switch_at_compaction() == "ana"
        assert switcher.switched_to == ["2"], switcher.switched_to


def test_f8_has_compact_armed_tracks_published_state_zero_io() -> None:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        src, _sw = _compaction_source(tmp)
        assert src.has_compact_armed() is False
        assert src._publish_compact_armed() is True
        assert src.has_compact_armed() is True
        # Disarms when active usage drops below the early window.
        src._rows_cache = (_row(1, "vlad", is_active=True, seven_day_pct=40.0), _row(2, "ana"))
        assert src._publish_compact_armed() is True
        assert src.has_compact_armed() is False
        # Re-arm, then verify _stop_engine() disarms both disk and in-memory flag.
        src._rows_cache = (_row(1, "vlad", is_active=True, seven_day_pct=81.0), _row(2, "ana"))
        assert src._publish_compact_armed() is True
        assert src.has_compact_armed() is True
        src._stop_engine()
        assert src.has_compact_armed() is False


def test_ownership_reread_count_is_cached_300s_and_fail_soft() -> None:
    # Outside sandbox and without a real claude-swap backend: zero host I/O -> None.
    with _env(CC_USAGE_WIDGET_SESSIONS_DIR=None):
        plain = accounts_mod.SwapAccountSource(settings={})
        assert plain.ownership_reread_count() is None

    with _sandbox() as root:
        _transcript(root).write_text(
            _jsonl(_owner_record(ACCT_2, ORG_A), _refusal_record(), _thinking_notice()),
            encoding="utf-8",
        )
        mono = [1000.0]
        src = accounts_mod.SwapAccountSource(settings={})
        src._monotonic = lambda: mono[0]  # type: ignore[attr-defined]
        calls: list[int] = []
        real_count = fleet_mod.count_session_crossings

        def _counted(projects_dir: Any = None, **kw: Any) -> dict[str, int]:
            calls.append(1)
            return real_count(projects_dir, **kw)

        fleet_mod.count_session_crossings = _counted  # type: ignore[assignment]
        try:
            assert src.ownership_reread_count() == 2
            assert len(calls) == 1
            mono[0] += 120.0
            assert src.ownership_reread_count() == 2
            assert len(calls) == 1, "must stay cached inside 300s TTL"
            # New refusal arrives; count updates once TTL expires.
            _transcript(root).write_text(
                _jsonl(
                    _owner_record(ACCT_2, ORG_A),
                    _refusal_record(),
                    _refusal_record(),
                    _thinking_notice(),
                ),
                encoding="utf-8",
            )
            mono[0] += 181.0
            assert src.ownership_reread_count() == 3
            assert len(calls) == 2
            # Fail-soft: an exception on an uncached source returns None, never raises.
            fleet_mod.count_session_crossings = lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("boom"))  # type: ignore[assignment]
            fresh = accounts_mod.SwapAccountSource(settings={})
            assert fresh.ownership_reread_count() is None
            # And on an already-cached source, keeps last good reading on transient error.
            mono[0] += 301.0
            assert src.ownership_reread_count() == 3
        finally:
            fleet_mod.count_session_crossings = real_count  # type: ignore[assignment]


def test_privacy_no_transcript_text_reaches_rows_or_counts() -> None:
    with _sandbox() as root:
        backup = root / "backup"
        _write_sequence(backup, IDENT_SAME_ORG)
        secret = "TOPSECRET-PROMPT-CANARY"
        _transcript(root).write_text(
            _jsonl(_owner_record(ACCT_2, ORG_A), _user_prompt(secret), _refusal_record()), encoding="utf-8"
        )
        _registry(root, "f", entrypoint="cli")
        snap = fleet_mod.collect(backup_dir=backup, active_slot=1, latch=fleet_mod.LimitLatch())
        blob = repr(snap) + repr(fleet_mod.count_session_crossings(root / "projects"))
        assert secret not in blob
        assert ACCT_2 not in blob and "belongs to another account" not in blob


# ---------------------------------------------------------------------------
# Review round (5 Dec 2026): MUST 1 / MUST 3 - the compaction switch holds for
# every other follower; SHOULD 3 - a manual switch raises / replaces the alert;
# SHOULD 7 - the alert is structured; CONSIDER 1 - a restore asks nobody it
# restores; SHOULD 5 - one version gate.
# ---------------------------------------------------------------------------

OTHER_SID = "5e551011-0000-4000-8000-000000000002"


def _now_ms() -> int:
    return int(time.time() * 1000)


@dataclasses.dataclass(frozen=True)
class _Policy:
    """A dataclass policy, so the real Thinking Guard runs (it skips any other)."""

    threshold: float = 90.0
    weekly_threshold: float | None = 88.0
    interval_seconds: int = 30
    model: str | None = None


def _guarded_compaction_source(
    root: Path, *, active_weekly: float = 89.0
) -> tuple[accounts_mod.SwapAccountSource, Any, _FakeSwitcher]:
    """A cross-org pending switch with the Thinking Guard ON and a real policy."""
    src, switcher = _compaction_source(root, active_weekly=active_weekly)
    src._settings_obj = {"belkins_thinking_guard": True, "belkins_fable_guard": True}
    engine = src._ensure_engine()
    engine.settings = _Policy()
    return src, engine, switcher


def _append_mark(root: Path, **kw: Any) -> None:
    with (root / accounts_mod.COMPACT_MARKS_FILENAME).open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(_mark(**kw)) + "\n")


def test_compaction_holds_while_another_follower_is_mid_turn_and_keeps_the_guard_hold() -> None:
    # Why: a cross-org move drops the thinking of EVERY default-profile session
    # mid-turn (E4). One follower compacting must not cost a second follower,
    # still inside its turn, the thinking the Thinking Guard is holding for.
    with _sandbox() as root:
        (root / accounts_mod.COMPACT_MARKS_FILENAME).write_text("", encoding="utf-8")
        _registry(root, "compacting", sessionId=SID, status="busy", statusUpdatedAt=_now_ms())
        _registry(root, "other", sessionId=OTHER_SID, status="busy", statusUpdatedAt=_now_ms())
        src, _engine, switcher = _guarded_compaction_source(root)
        assert src._maybe_switch_at_compaction() is None  # first sighting: end of file
        # The real Thinking Guard runs in the tick and holds for the 2 busy turns.
        src._next_tick_at = 0.0
        assert src.evaluate_autoswitch() is None
        assert src.has_armed_handoff() is True
        held_since = src._guard_hold_started_at
        assert held_since > 0.0
        # The compacting follower marks its boundary; the other is still busy.
        _append_mark(root)
        assert src.poll_armed_handoff() is None
        assert switcher.switched_to == [], switcher.switched_to
        # Not switching also means not discarding the guard's hold.
        assert src.has_armed_handoff() is True
        assert src._guard_hold_started_at == held_since
        # Same through the tick route.
        _append_mark(root)
        src._next_tick_at = 0.0
        assert src.evaluate_autoswitch() is None
        assert switcher.switched_to == []
        # A "waiting" follower (a permission prompt mid-turn) holds too.
        _registry(root, "other", sessionId=OTHER_SID, status="waiting", statusUpdatedAt=_now_ms())
        _append_mark(root)
        assert src.poll_armed_handoff() is None
        assert switcher.switched_to == []
        # Once the other follower is idle, the next boundary switches.
        _registry(root, "other", sessionId=OTHER_SID, status="idle", statusUpdatedAt=_now_ms())
        _append_mark(root)
        assert src.poll_armed_handoff() == "ana"
        assert switcher.switched_to == ["2"], switcher.switched_to


def test_a_follower_at_a_permission_prompt_holds_the_compaction_switch_at_any_age() -> None:
    # Why: a session at a permission prompt is mid-turn until the person answers, so a
    # cross-org move drops its thinking whether it has waited one minute or ten. Only
    # "busy" takes the Thinking Guard's 5-minute freshness rule (re-read of 5 Dec 2026:
    # the hold switched to #2 under a follower that had sat at a prompt for 10 minutes).
    ten_min_ago = _now_ms() - 10 * 60 * 1000
    with _sandbox() as root:
        (root / accounts_mod.COMPACT_MARKS_FILENAME).write_text("", encoding="utf-8")
        _registry(root, "compacting", sessionId=SID, status="busy", statusUpdatedAt=_now_ms())
        _registry(root, "other", sessionId=OTHER_SID, status="waiting", statusUpdatedAt=ten_min_ago)
        src, switcher = _compaction_source(root)
        assert src._maybe_switch_at_compaction() is None
        _append_mark(root)
        assert src._maybe_switch_at_compaction() is None
        assert switcher.switched_to == [], switcher.switched_to
        # A "busy" record ten minutes old is a lingering one: it no longer holds.
        _registry(root, "other", sessionId=OTHER_SID, status="busy", statusUpdatedAt=ten_min_ago)
        _append_mark(root)
        assert src._maybe_switch_at_compaction() == "ana"
        assert switcher.switched_to == ["2"], switcher.switched_to


def test_compaction_holds_when_another_record_cannot_be_read() -> None:
    # Why: a record we could not read may be a follower mid-turn; an unknown
    # counts as a live follower, never as none.
    with _sandbox() as root:
        (root / accounts_mod.COMPACT_MARKS_FILENAME).write_text("", encoding="utf-8")
        _registry(root, "compacting", sessionId=SID, status="busy", statusUpdatedAt=_now_ms())
        (root / "sessions" / "broken.json").write_text("{not json", encoding="utf-8")
        src, switcher = _compaction_source(root)
        assert src._maybe_switch_at_compaction() is None
        _append_mark(root)
        assert src._maybe_switch_at_compaction() is None
        assert switcher.switched_to == []
        # A read that fails outright holds too.
        (root / "sessions" / "broken.json").unlink()
        real_read = fleet_mod.read_registry

        def _failing_read(_directory: Path) -> Any:
            raise OSError("registry folder unreadable")

        fleet_mod.read_registry = _failing_read  # type: ignore[assignment]
        try:
            _append_mark(root)
            assert src._maybe_switch_at_compaction() is None
            assert switcher.switched_to == []
        finally:
            fleet_mod.read_registry = real_read  # type: ignore[assignment]
        # Mended -> the next boundary switches.
        _append_mark(root)
        assert src._maybe_switch_at_compaction() == "ana"
    # No registry access at all (no live claude-swap backend, no sandbox): held.
    with tempfile.TemporaryDirectory() as t, _env(CC_USAGE_WIDGET_SESSIONS_DIR=None):
        tmp = Path(t)
        (tmp / accounts_mod.COMPACT_MARKS_FILENAME).write_text("", encoding="utf-8")
        src, switcher = _compaction_source(tmp)
        assert src._maybe_switch_at_compaction() is None
        _append_mark(tmp)
        assert src._maybe_switch_at_compaction() is None
        assert switcher.switched_to == []


def test_compaction_switches_for_one_busy_follower_alone_but_not_for_an_unnamed_mark() -> None:
    # Why: the compacting follower itself is busy while it compacts - that is the
    # boundary the switch exists for, so its own record must not hold it. A mark
    # that names no session cannot tell which busy record is the compacting one.
    with _sandbox() as root:
        (root / accounts_mod.COMPACT_MARKS_FILENAME).write_text("", encoding="utf-8")
        _registry(root, "compacting", sessionId=SID, status="busy", statusUpdatedAt=_now_ms())
        _registry(root, "helper", sessionId=OTHER_SID, status="busy",
                  statusUpdatedAt=_now_ms() - 600_000)  # stale busy (10 min): ignored
        src, switcher = _compaction_source(root)
        assert src._maybe_switch_at_compaction() is None
        unnamed = _mark()
        unnamed.pop("session_id")
        with (root / accounts_mod.COMPACT_MARKS_FILENAME).open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(unnamed) + "\n")
        assert src._maybe_switch_at_compaction() is None
        assert switcher.switched_to == []
        _append_mark(root)
        assert src._maybe_switch_at_compaction() == "ana"
        assert switcher.switched_to == ["2"], switcher.switched_to


def test_an_unreadable_record_holds_the_thinking_guard_and_the_armed_switch() -> None:
    # Why: a record that cannot be read may be a session mid-turn. The Thinking Guard and the
    # armed turn-boundary switch counted only readable busy records, so a corrupt record (or,
    # since wave 4b, an unlistable sessions folder) let the default login move under it.
    with _sandbox() as root:
        (root / accounts_mod.COMPACT_MARKS_FILENAME).write_text("", encoding="utf-8")
        (root / "sessions" / "broken.json").write_text("{not json", encoding="utf-8")
        src, _engine, switcher = _guarded_compaction_source(root)
        src._next_tick_at = 0.0
        assert src.evaluate_autoswitch() is None
        assert src.has_armed_handoff() is True, "the guard must hold for the unreadable record"
        ticks: list[int] = []
        real_tick = src.evaluate_autoswitch
        src.evaluate_autoswitch = lambda: ticks.append(1) or real_tick()  # type: ignore[method-assign]
        assert src.poll_armed_handoff() is None
        src.evaluate_autoswitch = real_tick  # type: ignore[method-assign]
        # Not even a disarm-and-rearm: the armed switch must not run the tick (and log "turn
        # finished") while a record it could not read may still be mid-turn.
        assert ticks == [], "the armed switch ran the tick under an unreadable record"
        assert src.has_armed_handoff() is True, "the armed switch must wait for the unreadable record"
        assert switcher.switched_to == [], switcher.switched_to
        # Once the record is gone, the armed switch runs at the next poll (and disarms).
        (root / "sessions" / "broken.json").unlink()
        src.poll_armed_handoff()
        assert src.has_armed_handoff() is False, "with the record gone, the armed switch runs"


def test_ownership_reread_count_is_unknown_when_no_transcript_was_read() -> None:
    # Why: the scanner returns zeros without raising when it read no transcript; a zero there
    # means "not counted". The panel's count must say unknown (None), as bswap roi does.
    with _sandbox() as root:
        src = accounts_mod.SwapAccountSource(settings={})
        assert src.ownership_reread_count() is None
        _transcript(root).write_text(_jsonl(_owner_record(ACCT_2, ORG_A)), encoding="utf-8")
        fresh = accounts_mod.SwapAccountSource(settings={})
        assert fresh.ownership_reread_count() == 0, "a transcript read with no crossings is a real 0"


def test_compaction_waits_for_the_tick_gate_and_reads_marks_once_per_wake() -> None:
    # Why: the boundary switch must not jump the engine's tick gate, and the 2 s
    # wake must not stat the marks file twice (poll, then a not-due tick).
    with _sandbox() as root:
        (root / accounts_mod.COMPACT_MARKS_FILENAME).write_text("", encoding="utf-8")
        _registry(root, "compacting", sessionId=SID, status="busy", statusUpdatedAt=_now_ms())
        src, switcher = _compaction_source(root)
        assert src._maybe_switch_at_compaction() is None
        reads: list[int] = []
        real_read = src._read_new_compact_marks
        src._read_new_compact_marks = lambda: reads.append(1) or real_read()  # type: ignore[method-assign]
        _append_mark(root)
        src._next_tick_at = time.monotonic() + 60.0  # tick not due
        assert src.evaluate_autoswitch() is None
        assert switcher.switched_to == [] and reads == [], (switcher.switched_to, reads)
        # The worker's wake: poll first (consumes the mark), then the gated tick.
        assert src.poll_armed_handoff() == "ana"
        assert src.evaluate_autoswitch() is None
        assert len(reads) == 1, reads


def test_manual_switch_raises_and_replaces_the_account_choice_alert() -> None:
    # Why: a click moves the default login like an autoswitch; followers then ask
    # which account to use, and an alert naming the PREVIOUS target would tell
    # them to copy to the wrong account for up to 30 minutes.
    rows = (_row(1, "vlad", is_active=True), _row(2, "ana"), _row(3, "bo"))
    with _sandbox() as root:
        _registry(root, "a", entrypoint="cli", version="2.1.300")
        src, _engine, switcher = _engine_source(rows, settings={"belkins_thinking_guard": False})
        assert src.switch_to("2") is True
        first = src.account_choice_state()
        assert first is not None and (first.slot, first.count) == (2, 1), first
        src._wall = lambda: time.time() + 5.0  # a later click, inside the 30 min window
        assert src.switch_to("3") is True
        second = src.account_choice_state()
        assert second is not None and second.slot == 3 and second.episode != first.episode, second
        assert src.current_alert()[1] == (
            "A session is asking which account to use (switched to #3) — send it a message to choose"
        ), src.current_alert()
        # No follower left: the next click retracts the standing alert.
        (root / "sessions" / "a.json").unlink()
        src._registry_stash = None
        assert src.switch_to("2") is True
        assert src.account_choice_state() is None and src.current_alert() is None
        # "already-active" moved nothing: the standing verdict is not re-raised.
        _registry(root, "a", entrypoint="cli", version="2.1.300")
        src._registry_stash = None
        assert src.switch_to("3") is True
        standing = src.account_choice_state()
        assert standing is not None and standing.slot == 3, standing
        src._wall = lambda: time.time() + 10.0
        switcher.switch_to = lambda ident, json_output=True: {"reason": "already-active"}  # type: ignore[method-assign]
        assert src.switch_to("3") is True
        assert src.account_choice_state() == standing
        # switch_best (non-harvest backend) is a manual move too.
        src._wall = lambda: time.time() + 15.0
        src._backend.switcher.switch = (  # type: ignore[attr-defined]
            lambda strategy, json_output=True, models=(): {"switched": True, "to": {"number": 3}}
        )
        src._policy_models = lambda _b: ()  # type: ignore[method-assign]
        assert src.switch_best() is True
        best = src.account_choice_state()
        assert best is not None and best.slot == 3 and best.episode != standing.episode, best


def test_account_choice_count_skips_followers_owned_by_the_target() -> None:
    # Why: the dialog is an ownership-mismatch prompt (E3); a restore to a
    # follower's own account asks it nothing, and a false "N sessions are asking"
    # notification teaches people to ignore the real one.
    records = [
        {"kind": "interactive", "entrypoint": "cli", "pid": 101},
        {"kind": "interactive", "entrypoint": "cli", "pid": 102},
        {"kind": "interactive", "entrypoint": "cli", "pid": 103},
        {"kind": "interactive", "entrypoint": "cli", "pid": 104},
    ]
    owners = {101: 2, 102: 2, 103: 7, 104: None}
    assert accounts_mod.count_asking_followers(records, owner_by_pid=owners, target_slot=2) == 2
    # Unknown target -> nobody is exempt.
    assert accounts_mod.count_asking_followers(records, owner_by_pid=owners) == 4
    # Integration: a restore to the only follower's owner raises no alert.
    rows = (_row(1, "vlad", is_active=True), _row(2, "ana"))
    with _sandbox() as root:
        _registry(root, "a", entrypoint="cli", pid=os.getpid())
        _registry(root, "b", entrypoint="cli", pid=os.getppid())
        src, _engine, _sw = _engine_source(rows, settings={"belkins_thinking_guard": False})
        src.note_fleet_sessions([
            fleet_mod.SessionRow(pid=os.getpid(), cwd="/work/orbit", owner_account_slot=2, owner_slot=2),
            fleet_mod.SessionRow(pid=os.getppid(), cwd="/work/orbit", owner_account_slot=1, owner_slot=1),
        ])
        assert src.switch_to("2") is True
        choice = src.account_choice_state()
        assert choice is not None and choice.count == 1, choice
        src.note_fleet_sessions([
            fleet_mod.SessionRow(pid=os.getpid(), cwd="/work/orbit", owner_account_slot=2),
            fleet_mod.SessionRow(pid=os.getppid(), cwd="/work/orbit", owner_account_slot=2),
        ])
        src._wall = lambda: time.time() + 5.0
        assert src.switch_to("2") is True
        assert src.account_choice_state() is None


def test_account_choice_alert_is_structured_and_deduped_per_episode() -> None:
    # Why: the alert used to travel as a sentence that app parsed back; a change
    # of wording silently reset the count and the dedup key. The verdict is now
    # data, so a wording change cannot move the count, and two switches with the
    # same slot and count are still two episodes.
    rows = (_row(1, "vlad", is_active=True), _row(2, "ana"))
    with _sandbox() as root:
        _registry(root, "a", entrypoint="cli")
        _registry(root, "b", entrypoint="cli")
        src, _engine, _sw = _engine_source(rows, settings={"belkins_thinking_guard": False})
        real_line = accounts_mod.account_choice_alert_line
        accounts_mod.account_choice_alert_line = lambda alias, count: "reworded entirely"  # type: ignore[assignment]
        try:
            assert src.switch_to("2") is True
        finally:
            accounts_mod.account_choice_alert_line = real_line  # type: ignore[assignment]
        one = src.account_choice_state()
        assert one is not None and one.count == 2 and one.slot == 2, one
        assert src.current_alert()[1].startswith("2 sessions are asking"), src.current_alert()
        assert "ana" not in src.current_alert()[1]
        src._wall = lambda: time.time() + 5.0
        assert src.switch_to("2") is True
        two = src.account_choice_state()
        assert two is not None and (two.slot, two.count) == (one.slot, one.count) and two.episode != one.episode
    text = accounts_mod.account_choice_sentence(2, 2)
    snap_1 = SimpleNamespace(alert=("account_choice", text), account_choice=one, accounts=(), sessions=())
    snap_2 = SimpleNamespace(alert=("account_choice", text), account_choice=two, accounts=(), sessions=())
    keys_1 = [e.key for e in notify_mod.detect(None, snap_1, threshold=90.0) if e.key.startswith("alert:account_choice:")]
    assert keys_1 == [f"alert:account_choice:e{one.episode}"], keys_1
    assert [e for e in notify_mod.detect(snap_1, snap_1, threshold=90.0) if e.key.startswith("alert:account_choice:")] == []
    keys_2 = [e.key for e in notify_mod.detect(snap_1, snap_2, threshold=90.0) if e.key.startswith("alert:account_choice:")]
    assert keys_2 == [f"alert:account_choice:e{two.episode}"], keys_2
    # A reworded sentence of the SAME episode is not a new notification.
    snap_1b = SimpleNamespace(alert=("account_choice", text + "!"), account_choice=one, accounts=(), sessions=())
    assert [e for e in notify_mod.detect(snap_1, snap_1b, threshold=90.0) if e.key.startswith("alert:account_choice:")] == []


def test_account_dialog_off_gate_reads_a_version_anywhere_and_refuses_unknown() -> None:
    # Why: the CLI that exports CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG and the engine
    # that holds back the alert must agree; an anchored parser read
    # "Claude Code 2.1.337" as no version while the CLI read it as 2.1.337.
    gate = accounts_mod.account_dialog_off_supported
    assert gate("Claude Code 2.1.337") is True
    assert gate("2.1.337 (Claude Code)") is True
    assert gate("v2.1.338") is True
    assert gate("Claude Code 2.1.336") is False
    assert gate("2.1") is False
    assert gate("Claude Code") is False
    assert gate(None) is False
    assert accounts_mod.claude_code_version_tuple("Claude Code 2.1.337") == (2, 1, 337)
    assert accounts_mod.account_dialog_off_min_version() == (2, 1, 337)
    # A follower whose registry says "Claude Code 2.1.337" and whose process was started
    # with the variable is suppressed with dialog-off on; without that proof it asks.
    recs = [{"kind": "interactive", "entrypoint": "cli", "version": "Claude Code 2.1.337", "pid": 4242}]
    proof = lambda pid, key: "1" if (pid, key) == (4242, accounts_mod.DIALOG_OFF_ENV) else None  # noqa: E731
    assert accounts_mod.count_asking_followers(recs, account_dialog_off=True, env_value=proof) == 0
    assert accounts_mod.count_asking_followers(recs, account_dialog_off=True) == 1


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


def _tests() -> list[tuple[str, Any]]:
    return [(name, obj) for name, obj in globals().items() if name.startswith("test_") and callable(obj)]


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
