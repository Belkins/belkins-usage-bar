"""The gates that move the default login: whose follower is whose, and who may say so.

Restore ``#N`` (the panel) and ``bswap fix-thinking`` switch the default login, which
every unpinned follower reads. The governing rule (review round of 5 Dec 2026): nothing
may move it while a live follower could lose its thinking or be asked to choose an
account, and a reading that could not be made counts as a live follower, never as none.

===  ===============================================================  ==========================================================================
 1   a follower's owner is read from its own transcript, never guessed  :func:`test_a_followers_owner_is_never_taken_from_a_neighbours_transcript`
 2   one rule decides "every follower has one owner"                    :func:`test_the_panel_restore_gate_is_the_fleet_rule`
 3   an unreadable registry record is a follower of unknown owner       :func:`test_an_unreadable_registry_record_blocks_a_restore`
 4   a pinned row's account lookup stops once the account is known      :func:`test_a_pinned_rows_account_lookup_skips_the_org_reread`
===  ===============================================================  ==========================================================================

Fixtures are synthetic: ``/work/orbit``, ``@example.com`` addresses, made-up uuids, and
registry records that name this test process's own pid (no other process is read).

Run directly::

    CC_USAGE_WIDGET_NO_REVEAL=1 ~/.local/share/uv/tools/claude-swap/bin/python tests/test_ownership_gates.py
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
import tempfile
import traceback
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")

from cc_usage_widget import fleet as fleet_mod  # noqa: E402
from cc_usage_widget.themes import belkins as belkins_theme  # noqa: E402

ORG_A = "00000000-0000-4000-8000-00000000000a"
ORG_B = "00000000-0000-4000-8000-00000000000b"
ACCT_1 = "11111111-0000-4000-8000-000000000001"
ACCT_2 = "11111111-0000-4000-8000-000000000002"
ACCT_3 = "11111111-0000-4000-8000-000000000003"
SID = "5e551011-0000-4000-8000-0000000000a1"
NEIGHBOUR_SID = "5e551011-0000-4000-8000-0000000000b2"
CWD = "/work/orbit"
IDENTS = {
    1: ("pat@example.com", ORG_A, ACCT_1),
    2: ("sam@example.com", ORG_B, ACCT_2),
    3: ("lee@example.com", ORG_B, ACCT_3),
}


def _owner_record(acct: str, org: str) -> dict[str, Any]:
    return {"type": "session-owner", "accountUuid": acct, "organizationUuid": org, "sessionId": SID}


def _jsonl(*records: dict[str, Any]) -> str:
    return "".join(json.dumps(r) + "\n" for r in records)


def _write_sequence(backup: Path) -> None:
    backup.mkdir(parents=True, exist_ok=True)
    payload = {
        "activeAccountNumber": 2,
        "accounts": {
            str(slot): {"email": email, "organizationUuid": org, "uuid": acct}
            for slot, (email, org, acct) in IDENTS.items()
        },
    }
    (backup / "sequence.json").write_text(json.dumps(payload), encoding="utf-8")


@contextlib.contextmanager
def _sandbox() -> Iterator[Path]:
    """``<tmp>/sessions`` (the default registry, env-pointed) + ``<tmp>/projects/<slug>``."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "sessions").mkdir()
        (root / "projects" / fleet_mod._candidate_project_slugs(CWD)[0]).mkdir(parents=True)
        saved = os.environ.get(fleet_mod.SESSIONS_DIR_ENV)
        os.environ[fleet_mod.SESSIONS_DIR_ENV] = str(root / "sessions")
        fleet_mod._HEAD_OWNER_CACHE.clear()
        try:
            yield root
        finally:
            if saved is None:
                os.environ.pop(fleet_mod.SESSIONS_DIR_ENV, None)
            else:
                os.environ[fleet_mod.SESSIONS_DIR_ENV] = saved


def _project(root: Path) -> Path:
    return root / "projects" / fleet_mod._candidate_project_slugs(CWD)[0]


def _registry(root: Path, name: str, **fields: Any) -> None:
    record = {"pid": os.getpid(), "kind": "interactive", "cwd": CWD, "sessionId": SID,
              "status": "idle", "entrypoint": "cli"}
    record.update(fields)
    (root / "sessions" / f"{name}.json").write_text(json.dumps(record), encoding="utf-8")


def _row(**kw: Any) -> Any:
    kw.setdefault("pid", 4100)
    kw.setdefault("cwd", CWD)
    return fleet_mod.SessionRow(**kw)


# ---------------------------------------------------------------------------
# 1. never guessed
# ---------------------------------------------------------------------------


def test_a_followers_owner_is_never_taken_from_a_neighbours_transcript() -> None:
    """A fresh follower has no transcript yet. The newest OTHER transcript in its folder
    belongs to account #2 (whose org the default login is on), so a guess would call the
    follower #2's and let Restore #2 / fix-thinking move the login away from its real owner.
    Unknown must stay unknown; the follower's own transcript, once written, still counts."""
    with _sandbox() as root:
        backup = root / "backup"
        _write_sequence(backup)
        (_project(root) / f"{NEIGHBOUR_SID}.jsonl").write_text(
            _jsonl(_owner_record(ACCT_2, ORG_B), {"type": "user", "message": {"content": "hi"}}),
            encoding="utf-8",
        )
        _registry(root, "fresh")
        snap = fleet_mod.collect(backup_dir=backup, active_slot=2, latch=fleet_mod.LimitLatch())
        follower = next(r for r in snap.sessions if not r.pinned)
        assert follower.owner_slot is None and follower.owner_account_slot is None, follower
        assert fleet_mod.followers_by_owner(snap.sessions) == {None: 1}
        assert not belkins_theme._restore_allowed(2, snap.sessions, snap.notes)

        # Control: the follower's OWN transcript names #3 - that is read, and it is not #2.
        fleet_mod._HEAD_OWNER_CACHE.clear()
        (_project(root) / f"{SID}.jsonl").write_text(_jsonl(_owner_record(ACCT_3, ORG_B)), encoding="utf-8")
        snap2 = fleet_mod.collect(backup_dir=backup, active_slot=2, latch=fleet_mod.LimitLatch())
        follower2 = next(r for r in snap2.sessions if not r.pinned)
        assert follower2.owner_account_slot == 3, follower2
        assert fleet_mod.followers_by_owner(snap2.sessions) == {3: 1}
        assert not belkins_theme._restore_allowed(2, snap2.sessions, snap2.notes)
        assert belkins_theme._restore_allowed(3, snap2.sessions, snap2.notes)


def test_the_cli_owner_helper_can_refuse_the_guess_too() -> None:
    """``detect_workspace_owner_slot`` (the bswap helper) keeps its guess for picking a slot
    to START a session on, but takes ``allow_recent_fallback=False`` for any gate."""
    with _sandbox() as root:
        (_project(root) / f"{NEIGHBOUR_SID}.jsonl").write_text(_jsonl(_owner_record(ACCT_2, ORG_B)), encoding="utf-8")
        proj = root / "projects"
        guessed = fleet_mod.detect_workspace_owner_slot(CWD, IDENTS, current_slot=1, session_id=SID, projects_root=proj)
        assert guessed[0] == 2, guessed
        strict = fleet_mod.detect_workspace_owner_slot(
            CWD, IDENTS, current_slot=1, session_id=SID, projects_root=proj, allow_recent_fallback=False
        )
        assert strict == (None, False), strict


# ---------------------------------------------------------------------------
# 2. one rule
# ---------------------------------------------------------------------------


def test_the_panel_restore_gate_is_the_fleet_rule() -> None:
    """The panel and the CLI must agree on when the login may move. ``sdk-*`` helpers run in
    subprocess mode, where Claude Code shows no account dialog (E8), so they are not followers
    and do not block; a person's follower of unknown owner does; pinned rows never do."""
    two = _row(pid=1, owner_account_slot=2, entrypoint="cli")
    helper_unknown = _row(pid=2, entrypoint="sdk-cli")
    helper_other = _row(pid=3, owner_slot=5, entrypoint="sdk-ts")
    pinned_other = _row(pid=4, owner_slot=9, slot=9, pinned=True)
    person_unknown = _row(pid=5, entrypoint="cli")
    by_org_only = _row(pid=6, owner_slot=2, entrypoint="cli")

    with_helpers = (two, helper_unknown, helper_other, pinned_other, by_org_only)
    assert fleet_mod.followers_by_owner(with_helpers) == {2: 2}
    assert belkins_theme._restore_allowed(2, with_helpers)
    assert not belkins_theme._restore_allowed(5, with_helpers)

    with_person = (two, person_unknown)
    assert fleet_mod.followers_by_owner(with_person) == {2: 1, None: 1}
    assert not belkins_theme._restore_allowed(2, with_person)
    # Nobody to follow: no restore either (nothing the switch would be for).
    assert not belkins_theme._restore_allowed(2, (pinned_other,))
    assert not belkins_theme._restore_allowed(None, (two,))


# ---------------------------------------------------------------------------
# 3. unreadable counts
# ---------------------------------------------------------------------------


def test_an_unreadable_registry_record_blocks_a_restore() -> None:
    """A registry file that cannot be read may be a live follower on another owner. The pass
    says so in a note; the gate must read that note as one more follower of unknown owner."""
    with _sandbox() as root:
        backup = root / "backup"
        _write_sequence(backup)
        (_project(root) / f"{SID}.jsonl").write_text(_jsonl(_owner_record(ACCT_2, ORG_B)), encoding="utf-8")
        _registry(root, "known")
        snap = fleet_mod.collect(backup_dir=backup, active_slot=2, latch=fleet_mod.LimitLatch())
        assert fleet_mod.unreadable_records(snap.notes) == 0, snap.notes
        assert belkins_theme._restore_allowed(2, snap.sessions, snap.notes)

        (root / "sessions" / "torn.json").write_text("{\"pid\": ", encoding="utf-8")
        (root / "sessions" / "torn2.json").write_text("not json", encoding="utf-8")
        snap2 = fleet_mod.collect(backup_dir=backup, active_slot=2, latch=fleet_mod.LimitLatch())
        assert fleet_mod.unreadable_records(snap2.notes) == 2, snap2.notes
        assert fleet_mod.followers_by_owner(snap2.sessions, unreadable=2) == {2: 1, None: 2}
        assert not belkins_theme._restore_allowed(2, snap2.sessions, snap2.notes)
        # Notes that are not about unreadable records leave the count at zero.
        assert fleet_mod.unreadable_records(["claude-swap backup directory unknown — pinned sessions not scanned"]) == 0


# ---------------------------------------------------------------------------
# 4. pinned: account only
# ---------------------------------------------------------------------------


def test_a_pinned_rows_account_lookup_skips_the_org_reread() -> None:
    """A pinned row only needs its account (its org answer is thrown away). When the cached
    16 KiB hint already names the account, a 256 KiB re-read per pinned session per pass buys
    nothing. The answer must be the same, and the org-wanting lookup still reads (control)."""
    with _sandbox() as root:
        path = _project(root) / f"{SID}.jsonl"
        filler = {"type": "user", "message": {"content": "z" * 2000}}
        with path.open("w", encoding="utf-8") as fh:
            fh.write(json.dumps(_owner_record(ACCT_3, ORG_B)) + "\n")
            for _ in range(40):  # ~80 KiB: no org record inside the last 16 KiB
                fh.write(json.dumps(filler) + "\n")
        size = path.stat().st_size
        assert size > 64 * 1024
        entry = SimpleNamespace(account_mark=(ACCT_3, ORG_B), owner_marks=(None, None, None))
        hint = fleet_mod._owner_hint(entry, size)  # type: ignore[arg-type]
        assert hint[1] > 0, hint
        cache = {path: hint}

        reads: list[Path] = []
        real = fleet_mod.detect_jsonl_owner

        def counting(p: Path, **kw: Any) -> Any:
            reads.append(p)
            return real(p, **kw)

        fleet_mod.detect_jsonl_owner = counting  # type: ignore[assignment]
        try:
            got = fleet_mod.detect_workspace_owner(
                CWD, IDENTS, current_slot=3, session_id=SID, projects_root=root / "projects",
                tail_cache=cache, allow_recent_fallback=False, want_org=False,
            )
            assert got[2:] == (3, False), got
            assert reads == [], reads
            full = fleet_mod.detect_workspace_owner(
                CWD, IDENTS, current_slot=3, session_id=SID, projects_root=root / "projects",
                tail_cache=cache, allow_recent_fallback=False,
            )
            assert full[2:] == got[2:], (full, got)
            assert reads == [path], reads
        finally:
            fleet_mod.detect_jsonl_owner = real  # type: ignore[assignment]


def test_collect_asks_for_no_guess_on_followers_and_account_only_on_pinned() -> None:
    """``collect`` is where both flags must actually be passed: followers feed the restore
    gates (no guess), pinned rows only want their account (no org re-read, no guess)."""
    seen: list[dict[str, Any]] = []
    real = fleet_mod.detect_workspace_owner

    def recording(*a: Any, **kw: Any) -> Any:
        seen.append(dict(kw))
        return real(*a, **kw)

    with _sandbox() as root:
        backup = root / "backup"
        _write_sequence(backup)
        _registry(root, "follower")
        # The profile's folder name is claude-swap's (absent in the public CI): name one for
        # every slot here, as test_fleet and test_limit_latch do, so the test needs no
        # claude-swap (collect stops scanning pinned profiles at the first slot it cannot name).
        profile = root / "profile-3" / "sessions"
        real_profile = fleet_mod.profile_sessions_dir
        fleet_mod.profile_sessions_dir = (  # type: ignore[assignment]
            lambda _backup, slot, _email: root / f"profile-{int(slot)}" / "sessions"
        )
        profile.mkdir(parents=True)
        (profile / "pinned.json").write_text(json.dumps(
            {"pid": os.getpid(), "kind": "interactive", "cwd": CWD, "sessionId": SID, "status": "idle"}
        ), encoding="utf-8")
        fleet_mod.detect_workspace_owner = recording  # type: ignore[assignment]
        try:
            snap = fleet_mod.collect(backup_dir=backup, active_slot=2, latch=fleet_mod.LimitLatch())
        finally:
            fleet_mod.detect_workspace_owner = real  # type: ignore[assignment]
            fleet_mod.profile_sessions_dir = real_profile  # type: ignore[assignment]
    assert any(r.pinned for r in snap.sessions) and any(not r.pinned for r in snap.sessions), snap.sessions
    follower_calls = [kw for kw in seen if "want_org" not in kw]
    pinned_calls = [kw for kw in seen if "want_org" in kw]
    assert follower_calls and all(kw.get("allow_recent_fallback") is False for kw in follower_calls), seen
    assert pinned_calls and all(
        kw["want_org"] is False and kw.get("allow_recent_fallback") is False for kw in pinned_calls
    ), seen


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
