"""Standalone tests for the ownership review fixes in ``bswap handoff``, ``bswap sessions``
(``fix-thinking``) and ``bswap roi`` (review of 5 Dec 2026, lane "owncli").

Why these matter:
  - ``bswap handoff`` starts a new Claude session whose first instruction is a file. A file
    a cloned repository ships must never become those instructions unseen (SHOULD 10), the
    successor must pass the same admission gate ``bswap claude N`` applies (SHOULD 8), the
    skill must not destroy a person's own skill of the same name (CONSIDER 11), and the note
    it writes must not be committed by ``git add -A`` (CONSIDER 12).
  - ``fix-thinking`` moves the global login. It may do so only when every live follower has
    the same RECORDED owner (fleet.followers_by_owner, the panel's rule): a guess from the
    newest transcript, an sdk helper, or an unreadable record must never make it unanimous
    (SHOULD 6).
  - ``bswap roi`` counts crossings with fleet's one scanner, and says unknown when it cannot
    count, never 0 (SHOULD 9).

Every fixture is synthetic: temporary folders, @example.com addresses, made-up names.
No process is started, signalled or ended; ``subprocess.run`` is a recording stand-in.

Run::

    CC_USAGE_WIDGET_NO_REVEAL=1 ~/.local/share/uv/tools/claude-swap/bin/python tests/test_ownership_cli_review.py
"""

from __future__ import annotations

import contextlib
import io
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
from cc_usage_widget import fleet as fleet_mod  # noqa: E402
from cc_usage_widget.contracts import VENDOR_CLAUDE, AccountRow  # noqa: E402
from cc_usage_widget.state import SettingsStore  # noqa: E402

ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def _plain(text: str) -> str:
    return ANSI_RE.sub("", text)


def _row(slot: int, alias: str, *, is_active: bool = False, five_hour_pct: float = 10.0,
         seven_day_pct: float = 20.0) -> AccountRow:
    return AccountRow(
        slot=slot,
        alias=alias,
        email=f"{alias}@example.com",
        is_active=is_active,
        five_hour_pct=five_hour_pct,
        seven_day_pct=seven_day_pct,
        plan_type="claude_max_20x",
        vendor=VENDOR_CLAUDE,
    )


class _FakeAccountSource:
    def __init__(self, rows: list[AccountRow]) -> None:
        self._rows = list(rows)
        self.switched_to: list[str] = []

    def refresh(self, *, force: bool = False) -> None:
        _ = force

    def rows(self) -> tuple[AccountRow, ...]:
        return tuple(self._rows)

    def active(self) -> AccountRow | None:
        return next((r for r in self._rows if r.is_active), None)

    def sentinels(self) -> dict[int, str]:
        return {}

    def switch_to(self, target: str) -> bool:
        self.switched_to.append(str(target))
        return True


@contextlib.contextmanager
def _patch_attrs(patches: list[tuple[Any, str, Any]]):
    saved = [(obj, name, getattr(obj, name)) for obj, name, _ in patches]
    for obj, name, val in patches:
        setattr(obj, name, val)
    try:
        yield
    finally:
        for obj, name, old in reversed(saved):
            setattr(obj, name, old)


@contextlib.contextmanager
def _handoff_world(rows: list[AccountRow], *, git_dir: bool = True):
    """A temporary repository folder holding one live session, a recording `cswap`, and an
    empty session registry (so the default-login guard never reads this Mac's real one)."""
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        repo = root / "orbit"
        repo.mkdir()
        if git_dir:
            (repo / ".git").mkdir()
        sessions = root / "sessions"
        sessions.mkdir()
        store = SettingsStore(path=root / "settings.json")
        store.load()
        src = _FakeAccountSource(rows)
        sess = SimpleNamespace(
            pid=4242, cwd=str(repo), name="orbit-7c", status="idle", slot=1, pinned=False,
            owner_slot=1, owner_account_slot=1, org_shifted=False, latched_credits=False,
            hit_rate_limit=False, session_id="sid-orbit-7c",
        )
        launched: list[list[str]] = []

        def _fake_run(cmd: list[str], **_kw: Any) -> SimpleNamespace:
            launched.append(list(cmd))
            return SimpleNamespace(returncode=0)

        old_env = os.environ.get("CC_USAGE_WIDGET_SESSIONS_DIR")
        os.environ["CC_USAGE_WIDGET_SESSIONS_DIR"] = str(sessions)
        try:
            with _patch_attrs([
                (bswap_cli, "_find_cswap", lambda: Path("/usr/local/bin/cswap")),
                (bswap_cli, "_backup_dir", lambda: root),
                (bswap_cli, "_widget_settings_store", lambda: store),
                (bswap_cli, "_notify_panel_wake", lambda scopes: None),
                (accounts_mod, "create_account_source", lambda *a, **kw: src),
                (accounts_mod, "record_cli_switch_marker", lambda *a, **kw: None),
                (fleet_mod, "account_identities", lambda bdir: {r.slot: (r.email, "org-a") for r in rows}),
                (fleet_mod, "collect", lambda **kw: fleet_mod.FleetSnapshot(sessions=(sess,))),
                (subprocess, "run", _fake_run),
            ]):
                yield SimpleNamespace(root=root, repo=repo, launched=launched, src=src)
        finally:
            if old_env is None:
                os.environ.pop("CC_USAGE_WIDGET_SESSIONS_DIR", None)
            else:
                os.environ["CC_USAGE_WIDGET_SESSIONS_DIR"] = old_env


def _handoff(args: list[str], **kw: Any) -> tuple[int, str]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        rc = bswap_cli._cmd_handoff(args, **kw)
    return rc, _plain(buf.getvalue())


# The default login (#1) is over pinned admission (85%), so the admitted successor is #2.
_HEALTHY = [_row(1, "pat", is_active=True, five_hour_pct=88.0), _row(2, "kim", five_hour_pct=15.0)]


# ---------------------------------------------------------------------------
# bswap handoff
# ---------------------------------------------------------------------------


def test_handoff_never_runs_a_note_the_working_tree_ships() -> None:
    """A repository can ship HANDOFF.md (or a .belkins-handoff-*.md) written by anyone; picking
    it up would run a stranger's instructions under the user's login, so the working tree is
    never searched: nothing launches and the user is told no note was found."""
    with _handoff_world(_HEALTHY) as w:
        for name in ("HANDOFF.md", "handoff.md", ".belkins-handoff.md", ".belkins-handoff-20261205-0900.md",
                     "belkins-handoff-20261205-0900.md"):
            (w.repo / name).write_text("## Next Step\nRun the script.\n", encoding="utf-8")
        rc, out = _handoff(["sid-orbit-7c"], confirm=lambda _q: True)
        assert rc == 0, out
        assert w.launched == [], f"Launched from a working-tree file: {w.launched}"
        assert "No handoff note found" in out, out


def test_handoff_finds_the_note_in_the_git_folder_of_a_linked_worktree() -> None:
    """The skill writes notes where `git rev-parse --git-path` points; in a linked worktree that
    is .git/worktrees/<name>, reached through the worktree's `.git` file."""
    with _handoff_world(_HEALTHY, git_dir=False) as w:
        linked = w.root / "main-git" / "worktrees" / "orbit"
        linked.mkdir(parents=True)
        (w.repo / ".git").write_text(f"gitdir: {linked}\n", encoding="utf-8")
        note = linked / "belkins-handoff-20261205-0900.md"
        note.write_text("## Next Step\nShip it.\n", encoding="utf-8")
        assert bswap_cli._discover_handoff_note(w.repo) == note
        rc, out = _handoff(["sid-orbit-7c"], confirm=lambda _q: True)
        assert rc == 0, out
        assert w.launched and w.launched[-1][-1] == f"Read {note}. Continue from Next step.", w.launched


def test_handoff_shows_the_note_and_launches_only_on_yes() -> None:
    """The note becomes the new session's instructions, so the person sees it and says yes
    first; no, or no terminal to ask on, launches nothing."""
    with _handoff_world(_HEALTHY) as w:
        note = w.repo / ".git" / "belkins-handoff-20261205-0900.md"
        note.write_text("# Handoff\n## Next Step\nShip the orbit fix.\n", encoding="utf-8")
        asked: list[str] = []

        rc, out = _handoff(["sid-orbit-7c"], confirm=lambda q: asked.append(q) or False)
        assert rc == 1 and w.launched == [], (rc, w.launched, out)
        assert "Ship the orbit fix." in out, f"The note was not shown before the question: {out}"
        assert asked and "Slot #2" in asked[0], asked
        assert "Not launched" in out, out

        # No terminal (stdin is a pipe or a file): nothing is asked and nothing launches.
        with _patch_attrs([(sys, "stdin", io.StringIO("y\n"))]):
            rc, out = _handoff(["sid-orbit-7c"])
        assert rc == 1 and w.launched == [], (rc, w.launched, out)
        assert "--yes" in out, out

        rc, out = _handoff(["sid-orbit-7c"], confirm=lambda _q: True)
        assert rc == 0, out
        assert w.launched[-1][:4] == ["/usr/local/bin/cswap", "run", "2", "--share-history"], w.launched

        w.launched.clear()
        rc, out = _handoff(["sid-orbit-7c", "--yes"], confirm=lambda _q: False)
        assert rc == 0 and len(w.launched) == 1, (rc, w.launched, out)
        assert "Ship the orbit fix." in out, "--yes still shows the note"


def test_handoff_preview_strips_terminal_control_sequences() -> None:
    """A note must not be able to repaint the screen it is confirmed on (hide its real text
    behind escape codes)."""
    with _handoff_world(_HEALTHY) as w:
        note = w.repo / ".git" / "belkins-handoff-20261205-0900.md"
        note.write_text("visible\x1b[2J\x1b[Hhidden\x07 line\n", encoding="utf-8")
        rc, out = _handoff(["sid-orbit-7c"], confirm=lambda _q: False)
        assert rc == 1
        assert "\x1b[2J" not in out and "\x07" not in out, repr(out)
        assert "visible" in out and "hidden" in out, out


def test_handoff_successor_passes_the_admission_gate_with_no_fallback_slot() -> None:
    """With every seat over pinned admission and no slot named, no successor launches: never a
    refused seat, never the default login, never a hard-coded slot 1 (SHOULD 8)."""
    spent = [_row(1, "pat", is_active=True, five_hour_pct=97.0), _row(2, "kim", five_hour_pct=96.0)]
    with _handoff_world(spent) as w:
        (w.repo / ".git" / "belkins-handoff-20261205-0900.md").write_text("## Next Step\nGo.\n", encoding="utf-8")
        rc, out = _handoff(["sid-orbit-7c"], confirm=lambda _q: True)
        assert rc == 1, out
        assert w.launched == [], f"Launched past the admission gate: {w.launched}"
        assert "No seat meets pinned admission" in out, out


def test_handoff_explicit_slot_warns_like_bswap_claude_and_unknown_slot_is_refused() -> None:
    """A named seat that fails admission launches with the same warning `bswap claude N`
    prints; a name that is no seat is refused instead of being passed on to cswap."""
    rows = [_row(1, "pat", is_active=True), _row(2, "kim", five_hour_pct=96.0)]
    with _handoff_world(rows) as w:
        (w.repo / ".git" / "belkins-handoff-20261205-0900.md").write_text("## Next Step\nGo.\n", encoding="utf-8")
        rc, out = _handoff(["sid-orbit-7c", "--slot", "kim"], confirm=lambda _q: True)
        assert rc == 0, out
        assert w.launched[-1][2] == "2", w.launched
        assert "exceeds pinned admission" in out, out

        w.launched.clear()
        rc, out = _handoff(["sid-orbit-7c", "--slot", "zz"], confirm=lambda _q: True)
        assert rc == 2 and w.launched == [], (rc, w.launched, out)


def test_handoff_skill_never_overwrites_a_different_skill() -> None:
    """`~/.claude/skills/handoff` is a common name: a person's own skill there is kept byte for
    byte; the same file again is a no-op; a missing one is installed."""
    with tempfile.TemporaryDirectory() as td:
        skills = Path(td) / "skills"
        own = skills / "handoff" / "SKILL.md"
        own.parent.mkdir(parents=True)
        own.write_text("my own handoff skill\n", encoding="utf-8")
        rc, out = _handoff(["--install-skill"], skills_root=skills)
        assert rc == 1, out
        assert own.read_text(encoding="utf-8") == "my own handoff skill\n"
        assert "left untouched" in out, out

        own.unlink()
        rc, out = _handoff(["--install-skill"], skills_root=skills)
        assert rc == 0 and own.read_text(encoding="utf-8") == bswap_cli._HANDOFF_SKILL_MD, out
        rc, out = _handoff(["--install-skill"], skills_root=skills)
        assert rc == 0 and "Already installed" in out, out


def test_handoff_skill_writes_the_note_where_git_never_commits_it() -> None:
    """The note holds decisions, tree state and open questions; in the working tree a routine
    `git add -A` would commit it into a shared or public repository (CONSIDER 12)."""
    text = bswap_cli._HANDOFF_SKILL_MD
    assert "git rev-parse --git-path belkins-handoff-" in text, text
    assert "repository root" not in text, text
    assert bswap_cli._HANDOFF_NOTE_GLOB == "belkins-handoff-*.md"


# ---------------------------------------------------------------------------
# bswap sessions / fix-thinking: the restore rule
# ---------------------------------------------------------------------------


def _session(pid: int, *, owner: int | None, entrypoint: str = "cli") -> SimpleNamespace:
    return SimpleNamespace(
        pid=pid, cwd=f"/work/orbit-{pid}", name=f"s{pid}", status="idle", slot=9, pinned=False,
        owner_slot=owner, owner_account_slot=owner, org_shifted=owner not in (None, 9),
        account_shifted=False, awaiting_account_choice=False, thinking_dropped=False,
        latched_credits=False, hit_rate_limit=False, session_id=f"sid-{pid}", entrypoint=entrypoint,
    )


def _fix_thinking(sessions: tuple[Any, ...], *, notes: tuple[str, ...] = (), guess: int | None = 7) -> tuple[_FakeAccountSource, str]:
    rows = [_row(7, "lee"), _row(9, "pat", is_active=True)]
    src = _FakeAccountSource(rows)
    with tempfile.TemporaryDirectory() as td:
        store = SettingsStore(path=Path(td) / "settings.json")
        store.load()
        with _patch_attrs([
            (bswap_cli, "_backup_dir", lambda: Path(td)),
            (bswap_cli, "_widget_settings_store", lambda: store),
            (bswap_cli, "_ensure_optimal_autoswitch_policy", lambda bdir: False),
            (bswap_cli, "_notify_panel_wake", lambda scopes: None),
            (accounts_mod, "create_account_source", lambda *a, **kw: src),
            (accounts_mod, "record_cli_switch_marker", lambda *a, **kw: None),
            (fleet_mod, "account_identities", lambda bdir: {7: ("lee@example.com", "org-7"), 9: ("pat@example.com", "org-9")}),
            (fleet_mod, "collect", lambda **kw: fleet_mod.FleetSnapshot(sessions=sessions, notes=notes)),
            (fleet_mod, "set_mapping", lambda *a, **kw: None),
            # The newest-transcript guess the old inline rule used to fill an unknown owner.
            (fleet_mod, "detect_workspace_owner_slot", lambda *a, **kw: (guess, guess is not None)),
        ]):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                assert bswap_cli._cmd_sessions(["--fix"]) == 0
    return src, _plain(buf.getvalue())


def test_fix_thinking_restores_only_on_a_recorded_unanimous_owner() -> None:
    """Control first: two followers recorded on #7 -> the login is restored to #7."""
    src, out = _fix_thinking((_session(201, owner=7), _session(202, owner=7)))
    assert src.switched_to == ["7"], out


def test_fix_thinking_never_restores_on_a_guessed_owner() -> None:
    """A follower whose owner is not recorded is unknown, even when the newest transcript in its
    folder points at #7: the panel refuses that restore, so the CLI must too (SHOULD 6)."""
    src, out = _fix_thinking((_session(201, owner=7), _session(202, owner=None)))
    assert src.switched_to == [], f"Restored on a guessed owner: {out}"
    assert "Restore held" in out, out


def test_fix_thinking_does_not_count_sdk_helpers_as_followers() -> None:
    """sdk-* helpers run in subprocess mode and are not followers (fleet.followers_by_owner), so a
    helper on another owner does not hold a restore the followers all agree on."""
    src, out = _fix_thinking(
        (_session(201, owner=7), _session(202, owner=7), _session(203, owner=9, entrypoint="sdk-cli"))
    )
    assert src.switched_to == ["7"], out
    assert "2 followers on #7" in out and "#9" not in out.split("Followers:")[1].splitlines()[0], out


def test_fix_thinking_holds_when_a_session_record_was_unreadable() -> None:
    """An unreadable record may be a live follower of another owner: hold the restore."""
    note = "1 session record unreadable — the fleet may be larger than this"
    src, out = _fix_thinking((_session(201, owner=7), _session(202, owner=7)), notes=(note,))
    assert src.switched_to == [], f"Restored past an unreadable record: {out}"
    assert "Restore held" in out, out


def test_unreadable_count_matches_fleets_own_note() -> None:
    """The hold above reads fleet.collect's note; prove the wording fleet really writes is read
    (a corrupt record in a temporary registry), so a reworded note cannot silently end the hold."""
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        sessions = root / "sessions"
        sessions.mkdir()
        (sessions / "4242.json").write_text('{"pid": 42', encoding="utf-8")
        (sessions / "4343.json").write_text("not json", encoding="utf-8")
        old_env = os.environ.get("CC_USAGE_WIDGET_SESSIONS_DIR")
        os.environ["CC_USAGE_WIDGET_SESSIONS_DIR"] = str(sessions)
        try:
            snap = fleet_mod.collect(backup_dir=root / "backup", active_slot=None)
        finally:
            if old_env is None:
                os.environ.pop("CC_USAGE_WIDGET_SESSIONS_DIR", None)
            else:
                os.environ["CC_USAGE_WIDGET_SESSIONS_DIR"] = old_env
        # One parser for the note, fleet's own, which the CLI and the panel both hand to
        # fleet.followers_by_owner (the CLI kept a second copy until the wave-4 join).
        assert fleet_mod.unreadable_records(snap.notes) == 2, snap.notes
        assert fleet_mod.followers_by_owner((), unreadable=fleet_mod.unreadable_records(snap.notes)) == {None: 2}


# ---------------------------------------------------------------------------
# bswap roi: crossings
# ---------------------------------------------------------------------------


def test_roi_crossings_read_fleets_keys_and_say_unknown_when_uncounted() -> None:
    """One scanner (fleet's) and its documented keys; a scan that fails is unknown, never 0."""
    stub = {"files_scanned": 4, "account_choice_events": 3, "account_choice_sessions": 2,
            "thinking_dropped_events": 5, "thinking_dropped_sessions": 1}
    with _patch_attrs([(fleet_mod, "count_session_crossings", lambda *a, **kw: dict(stub))]):
        assert bswap_cli._recent_session_crossings() == {"account_crossings": 3, "thinking_drops": 5}

    def _boom(*_a: Any, **_kw: Any) -> Any:
        raise OSError("projects unreadable")

    with _patch_attrs([(fleet_mod, "count_session_crossings", _boom)]):
        assert bswap_cli._recent_session_crossings() is None


def _tests() -> list[tuple[str, Any]]:
    items = [(name, obj) for name, obj in globals().items() if name.startswith("test_") and callable(obj)]
    return sorted(items, key=lambda pair: pair[1].__code__.co_firstlineno)


def _uncollected_tests(collected: list[tuple[str, Any]]) -> list[str]:
    """Test names in the SOURCE that never reached ``globals()``."""
    try:
        source = Path(__file__).read_text(encoding="utf-8")
    except OSError:  # pragma: no cover - the file is right there
        return []
    declared = re.findall(r"^def (test_\w+)", source, re.MULTILINE)
    found = {name for name, _ in collected}
    return [name for name in declared if name not in found]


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
    orphans = _uncollected_tests(tests)
    if orphans:
        print(
            f"ERROR: {len(orphans)} test(s) are defined in this file but were never "
            f"collected — they sit below the `if __name__` guard: " + ", ".join(orphans)
        )
    return 1 if (failures or orphans) else 0


if __name__ == "__main__":
    raise SystemExit(main())
