"""Standalone tests for wave 4b, lane "cli": the five CONSIDER points of the read-only re-read
of the ownership fixes (5 Dec 2026) that sit in ``bswap roi``, ``bswap handoff``,
``bswap fix-thinking`` and ``bswap claude``.

Why these matter:
  - ``bswap roi`` prints how often sessions crossed accounts. When no transcript could be
    read (the projects folder is missing or cannot be listed, or holds none in the window)
    the scanner returns zeros without raising; a green "0" there would tell the person all
    is well when nothing was counted. It must say unknown, in plain words.
  - ``/handoff`` outside a git repository writes its note under ``~/.claude/handoffs/``. The
    ``bswap handoff <id>`` it prints must find that note (and only this session's: the folder
    is shared by every session), or the handoff stalls until the person finds the file.
  - ``bswap handoff --install-skill`` refuses any SKILL.md it did not write. Its own earlier
    text told the model to write notes where ``git add -A`` commits them, so that text, and
    only that text byte for byte, is replaced; a person's own skill is never touched.
  - ``bswap fix-thinking`` pins folders to an organization with fleet.set_mapping, and every
    later ``bswap claude`` there locks to it. A newest-transcript guess may name another
    session's organization, so a guessed owner labels the row and writes nothing.
  - ``bswap claude`` with no qualifying seat and no default login used to run ``cswap run 1``,
    whether slot 1 exists, is disabled or is spent. It now refuses, as ``bswap handoff`` does.

Every fixture is synthetic: temporary folders, @example.com addresses, made-up names.
No process is started, signalled or ended; ``subprocess.run`` is a recording stand-in.

Run::

    CC_USAGE_WIDGET_NO_REVEAL=1 ~/.local/share/uv/tools/claude-swap/bin/python tests/test_ownership_cli_4b.py
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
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
         seven_day_pct: float = 20.0, disabled: bool = False) -> AccountRow:
    return AccountRow(
        slot=slot,
        alias=alias,
        email=f"{alias}@example.com",
        is_active=is_active,
        five_hour_pct=five_hour_pct,
        seven_day_pct=seven_day_pct,
        plan_type="claude_max_20x",
        vendor=VENDOR_CLAUDE,
        disabled=disabled,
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
def _sessions_env(sessions: Path):
    old_env = os.environ.get("CC_USAGE_WIDGET_SESSIONS_DIR")
    os.environ["CC_USAGE_WIDGET_SESSIONS_DIR"] = str(sessions)
    try:
        yield
    finally:
        if old_env is None:
            os.environ.pop("CC_USAGE_WIDGET_SESSIONS_DIR", None)
        else:
            os.environ["CC_USAGE_WIDGET_SESSIONS_DIR"] = old_env


@contextlib.contextmanager
def _launch_world(rows: list[AccountRow], *, git_dir: bool = True):
    """A temporary folder holding one live session, a recording `cswap`, an empty session
    registry and an empty handoffs folder (so nothing reads this Mac's real ones)."""
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        repo = root / "orbit"
        repo.mkdir()
        if git_dir:
            (repo / ".git").mkdir()
        sessions = root / "sessions"
        sessions.mkdir()
        handoffs = root / "handoffs"
        handoffs.mkdir()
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

        with _sessions_env(sessions), _patch_attrs([
            (bswap_cli, "_find_cswap", lambda: Path("/usr/local/bin/cswap")),
            (bswap_cli, "_backup_dir", lambda: root),
            (bswap_cli, "_widget_settings_store", lambda: store),
            (bswap_cli, "_notify_panel_wake", lambda scopes: None),
            (bswap_cli, "_handoff_notes_dir", lambda: handoffs),
            (accounts_mod, "create_account_source", lambda *a, **kw: src),
            (accounts_mod, "record_cli_switch_marker", lambda *a, **kw: None),
            (fleet_mod, "account_identities", lambda bdir: {r.slot: (r.email, "org-a") for r in rows}),
            (fleet_mod, "collect", lambda **kw: fleet_mod.FleetSnapshot(sessions=(sess,))),
            (fleet_mod, "detect_workspace_owner_slot", lambda *a, **kw: (None, False)),
            (subprocess, "run", _fake_run),
        ]):
            yield SimpleNamespace(root=root, repo=repo, handoffs=handoffs, launched=launched, src=src)


def _run(fn: Any, *args: Any, **kw: Any) -> tuple[int, str]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        rc = fn(*args, **kw)
    return rc, _plain(buf.getvalue())


# The default login (#1) is over pinned admission (85%), so the admitted successor is #2.
_HEALTHY = [_row(1, "pat", is_active=True, five_hour_pct=88.0), _row(2, "kim", five_hour_pct=15.0)]


# ---------------------------------------------------------------------------
# 1. bswap roi: crossings that could not be counted are unknown
# ---------------------------------------------------------------------------


def _roi_output(base: Path) -> str:
    """`bswap roi` with its sessions registry at <base>/sessions, so the transcripts it reads
    are <base>/projects (fleet's own rule) and never this Mac's."""
    (base / "sessions").mkdir(exist_ok=True)
    data_home = base / "data"
    data_home.mkdir(exist_ok=True)
    companion = SimpleNamespace(claude_total=0, codex_total=0, usd_30d=0.0, tokens_30d=0)
    with _sessions_env(base / "sessions"), _patch_attrs([
        (bswap_cli, "_data_home", lambda: data_home),
        (bswap_cli, "_load_companion_state", lambda: companion),
        (bswap_cli, "_print_banner", lambda: None),
    ]):
        rc, out = _run(bswap_cli._cmd_roi, [])
    assert rc == 0, out
    line = next((ln for ln in out.splitlines() if "Ownership Crossings" in ln), "")
    assert line, out
    return line


def _write_transcript(projects: Path, lines: list[dict[str, Any]]) -> None:
    folder = projects / "orbit"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "sess-1.jsonl").write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")


def test_roi_crossings_unknown_when_the_projects_folder_is_missing() -> None:
    """No projects folder: nothing was counted, so the row says unknown and why, never 0."""
    with tempfile.TemporaryDirectory() as td:
        line = _roi_output(Path(td))
        assert "unknown" in line and "no transcript could be read" in line, line
        assert "0 account crossing" not in line, line


def test_roi_crossings_unknown_when_the_projects_folder_cannot_be_listed() -> None:
    """A projects folder that cannot be listed (permissions) holds transcripts nobody read:
    unknown, even though one of them records a crossing."""
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        projects = base / "projects"
        _write_transcript(projects, [{"type": "assistant", "isApiErrorMessage": True, "apiError": "stored_login_refused"}])
        projects.chmod(0)
        try:
            if os.access(projects, os.R_OK):  # pragma: no cover - only as root
                return
            line = _roi_output(base)
        finally:
            projects.chmod(0o755)
        assert "unknown" in line and "no transcript could be read" in line, line
        assert "account crossing" not in line, line


def test_roi_crossings_unknown_when_no_transcript_was_scanned() -> None:
    """A listable folder with no transcript in the window: still nothing counted."""
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        (base / "projects" / "orbit").mkdir(parents=True)
        (base / "projects" / "orbit" / "notes.txt").write_text("not a transcript\n", encoding="utf-8")
        line = _roi_output(base)
        assert "unknown" in line and "holds none from the last 30 days" in line, line
        assert "0 account crossing" not in line, line


def test_roi_crossings_counted_when_transcripts_were_read() -> None:
    """Control: a transcript that was read gives real counts, and a read transcript with no
    crossing still prints 0 (a counted zero is a fact, not unknown)."""
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        projects = base / "projects"
        _write_transcript(projects, [
            {"type": "assistant", "isApiErrorMessage": True, "isSidechain": False, "apiError": "stored_login_refused"},
            {"type": "system", "subtype": "informational", "level": "warning",
             "content": "Claude can't use thinking from another organization"},
        ])
        line = _roi_output(base)
        assert "1 account crossing(s) · 1 thinking drop(s)" in line, line
        assert "unknown" not in line, line

    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        _write_transcript(base / "projects", [{"type": "user", "message": {"role": "user", "content": "hello"}}])
        line = _roi_output(base)
        assert "0 account crossing(s) · 0 thinking drop(s)" in line, line


# ---------------------------------------------------------------------------
# 2. bswap handoff: a note outside git, under ~/.claude/handoffs/
# ---------------------------------------------------------------------------


def _skill_outside_git_name(session_id: str) -> str:
    """The file name the skill tells the model to write outside git, for *session_id*, as
    Claude Code fills ${CLAUDE_SESSION_ID} in (string substitution in skill text)."""
    m = re.search(r"~/\.claude/handoffs/(belkins-handoff-\S+?\.md)`", bswap_cli._HANDOFF_SKILL_MD)
    assert m, "The skill no longer names a note path under ~/.claude/handoffs/"
    return m.group(1).replace("${CLAUDE_SESSION_ID}", session_id).replace("<YYYYMMDD-HHMM>", "20261205-0900")


def test_handoff_finds_a_note_outside_git_by_session_id_without_note_flag() -> None:
    """Outside a git repository the note lives in the shared handoffs folder: `bswap handoff
    <id>` takes this session's note, never another session's newer one or one whose id
    merely starts with this id."""
    with _launch_world(_HEALTHY, git_dir=False) as w:
        own = w.handoffs / _skill_outside_git_name("sid-orbit-7c")
        assert own.name == "belkins-handoff-sid-orbit-7c-20261205-0900.md", own.name
        own.write_text("## Next Step\nShip the orbit fix.\n", encoding="utf-8")
        other = w.handoffs / "belkins-handoff-sid-vega-2-20261205-1000.md"
        other.write_text("## Next Step\nSomeone else's work.\n", encoding="utf-8")
        longer = w.handoffs / "belkins-handoff-sid-orbit-7c-extra-20261205-1100.md"
        longer.write_text("## Next Step\nA session whose id starts with ours.\n", encoding="utf-8")
        os.utime(own, (1_000, 1_000))  # ours is the oldest of the three

        rc, out = _run(bswap_cli._cmd_handoff, ["sid-orbit-7c"], confirm=lambda _q: True)
        assert rc == 0, out
        assert "Ship the orbit fix." in out, out
        assert w.launched and w.launched[-1][-1] == f"Read {own}. Continue from Next step.", w.launched


def test_handoff_prefers_a_note_named_for_the_session_over_one_named_by_time() -> None:
    """A git-folder note named by time alone could be any session's in that checkout; a note
    carrying this session's id in the handoffs folder is certainly its own, so it wins, even
    when older (SPEC 18.4 as fixed, review C1). The session's id-named note in the git folder
    wins over both."""
    with _launch_world(_HEALTHY) as w:
        in_git = w.repo / ".git" / "belkins-handoff-20261205-0900.md"
        in_git.write_text("## Next Step\nFrom git.\n", encoding="utf-8")
        outside = w.handoffs / "belkins-handoff-sid-orbit-7c-20261205-0800.md"
        outside.write_text("## Next Step\nOutside.\n", encoding="utf-8")
        os.utime(outside, (1_000, 1_000))
        assert bswap_cli._discover_handoff_note(w.repo, "sid-orbit-7c", notes_dir=w.handoffs) == outside
        rc, out = _run(bswap_cli._cmd_handoff, ["sid-orbit-7c"], confirm=lambda _q: True)
        assert rc == 0, out
        assert w.launched[-1][-1] == f"Read {outside}. Continue from Next step.", w.launched
        own_in_git = w.repo / ".git" / "belkins-handoff-sid-orbit-7c-20261205-0700.md"
        own_in_git.write_text("## Next Step\nOurs, in git.\n", encoding="utf-8")
        os.utime(own_in_git, (500, 500))
        assert bswap_cli._discover_handoff_note(w.repo, "sid-orbit-7c", notes_dir=w.handoffs) == own_in_git


def test_handoff_outside_git_with_no_note_for_this_id_launches_nothing() -> None:
    """Another session's note in the shared folder is not this session's instructions."""
    with _launch_world(_HEALTHY, git_dir=False) as w:
        (w.handoffs / "belkins-handoff-sid-vega-2-20261205-1000.md").write_text("## Next Step\nNot ours.\n",
                                                                                 encoding="utf-8")
        rc, out = _run(bswap_cli._cmd_handoff, ["sid-orbit-7c"], confirm=lambda _q: True)
        assert rc == 0, out
        assert w.launched == [], w.launched
        assert "No handoff note found" in out and "~/.claude/handoffs/" in out, out


# ---------------------------------------------------------------------------
# 3. bswap handoff --install-skill: this tool's own earlier text is upgraded
# ---------------------------------------------------------------------------

# This tool's SKILL.md as 4265569 (Phase 3) wrote it: notes in the repository root.
_EARLIER_SKILL_4265569 = """---
name: handoff
description: Save a concise handoff note before moving a Claude Code session to a fresh pinned slot via `bswap handoff`.
---

# Belkins Session Handoff (`/handoff`)

Prepare this workspace so a fresh pinned Claude Code session can continue seamlessly with zero rework:

1. **Commit or stash work in progress** (or note any intentional uncommitted changes clearly).
2. **Write a concise handoff note** to `.belkins-handoff-<YYYYMMDD-HHMM>.md` in the repository root with these sections:
   - **Goal**: What we are building or fixing in 1-2 sentences.
   - **Done**: Concrete completed changes, files touched, and verified tests.
   - **Decisions & Why**: Key architectural or trade-off decisions so the next session does not revisit them.
   - **State of Tree**: Current branch, git status, and any stashes or failing tests.
   - **Next Step**: Exact first action the successor session should take.
   - **Do Not Redo**: Dead ends, already-tested hypotheses, or constraints not to repeat.
   - **Open Questions**: Any unresolved questions for the user.
3. **Print the launch command** for the user:
   `bswap handoff <session-id> --note .belkins-handoff-<YYYYMMDD-HHMM>.md`
"""

# This tool's SKILL.md as 18a9c6e (ownership review) wrote it: outside git, a name with no id.
_EARLIER_SKILL_18A9C6E = """---
name: handoff
description: Save a concise handoff note before moving a Claude Code session to a fresh pinned slot via `bswap handoff`.
---

# Belkins Session Handoff (`/handoff`)

Prepare this workspace so a fresh pinned Claude Code session can continue seamlessly with zero rework:

1. **Commit or stash work in progress** (or note any intentional uncommitted changes clearly).
2. **Write a concise handoff note inside the repository's git folder**, where git never commits it:
   run `git rev-parse --git-path belkins-handoff-<YYYYMMDD-HHMM>.md` and write the note to the path it
   prints. Never write it into the working tree, where `git add -A` would commit it. Outside a git
   repository, write it under `~/.claude/handoffs/` instead. Use these sections:
   - **Goal**: What we are building or fixing in 1-2 sentences.
   - **Done**: Concrete completed changes, files touched, and verified tests.
   - **Decisions & Why**: Key architectural or trade-off decisions so the next session does not revisit them.
   - **State of Tree**: Current branch, git status, and any stashes or failing tests.
   - **Next Step**: Exact first action the successor session should take.
   - **Do Not Redo**: Dead ends, already-tested hypotheses, or constraints not to repeat.
   - **Open Questions**: Any unresolved questions for the user.
3. **Print the launch command** for the user: `bswap handoff <session-id>` (it finds the newest note in
   the git folder, shows it and asks before launching), or `bswap handoff <session-id> --note <path>`.
"""


# This tool's SKILL.md as 1c943ee (wave 4b) wrote it: outside git the note carries the session
# id, but in the git folder it is named by time alone, so two sessions in one checkout could
# not be told apart there.
_EARLIER_SKILL_1C943EE = """---
name: handoff
description: Save a concise handoff note before moving a Claude Code session to a fresh pinned slot via `bswap handoff`.
---

# Belkins Session Handoff (`/handoff`)

Prepare this workspace so a fresh pinned Claude Code session can continue seamlessly with zero rework:

1. **Commit or stash work in progress** (or note any intentional uncommitted changes clearly).
2. **Write a concise handoff note inside the repository's git folder**, where git never commits it:
   run `git rev-parse --git-path belkins-handoff-<YYYYMMDD-HHMM>.md` and write the note to the path it
   prints. Never write it into the working tree, where `git add -A` would commit it. Outside a git
   repository, write it to `~/.claude/handoffs/belkins-handoff-${CLAUDE_SESSION_ID}-<YYYYMMDD-HHMM>.md`
   instead (create the folder if it is missing; the session id in the name is how `bswap handoff`
   finds this note among other sessions' notes). Use these sections:
   - **Goal**: What we are building or fixing in 1-2 sentences.
   - **Done**: Concrete completed changes, files touched, and verified tests.
   - **Decisions & Why**: Key architectural or trade-off decisions so the next session does not revisit them.
   - **State of Tree**: Current branch, git status, and any stashes or failing tests.
   - **Next Step**: Exact first action the successor session should take.
   - **Do Not Redo**: Dead ends, already-tested hypotheses, or constraints not to repeat.
   - **Open Questions**: Any unresolved questions for the user.
3. **Print the launch command** for the user: `bswap handoff ${CLAUDE_SESSION_ID}` (it finds the newest
   note in the git folder, or outside git this session's newest note under `~/.claude/handoffs/`, shows
   it and asks before launching), or `bswap handoff ${CLAUDE_SESSION_ID} --note <path>`.
"""


def test_install_skill_replaces_this_tools_earlier_text() -> None:
    """Both earlier texts, byte for byte, are upgraded to the current one; left in place the
    first would keep putting notes where `git add -A` commits them."""
    for earlier in (_EARLIER_SKILL_4265569, _EARLIER_SKILL_18A9C6E, _EARLIER_SKILL_1C943EE):
        assert earlier != bswap_cli._HANDOFF_SKILL_MD
        with tempfile.TemporaryDirectory() as td:
            skills = Path(td) / "skills"
            target = skills / "handoff" / "SKILL.md"
            target.parent.mkdir(parents=True)
            target.write_text(earlier, encoding="utf-8")
            rc, out = _run(bswap_cli._cmd_handoff, ["--install-skill"], skills_root=skills)
            assert rc == 0, out
            assert target.read_text(encoding="utf-8") == bswap_cli._HANDOFF_SKILL_MD, out
            assert "Updated" in out, out
    # The earlier Phase 3 text is the one that wrote into the repository root.
    assert "in the repository root" in _EARLIER_SKILL_4265569
    assert hashlib.sha256(_EARLIER_SKILL_4265569.encode("utf-8")).hexdigest() == (
        "558776385f04522dd9a3137bcee9b7ca958d77b5f24f481131b145fd63d38094"
    )


def test_install_skill_refuses_a_foreign_or_edited_file_and_keeps_it() -> None:
    """A person's own skill, our earlier text with one edit, and a symlink to our earlier text
    are all kept byte for byte: only an exact earlier copy is ours to replace."""
    cases = {
        "foreign": "my own handoff skill\n",
        "edited": _EARLIER_SKILL_4265569.replace("concise handoff note", "short handoff note"),
        "trailing": _EARLIER_SKILL_18A9C6E + "\n",
    }
    for label, text in cases.items():
        with tempfile.TemporaryDirectory() as td:
            skills = Path(td) / "skills"
            target = skills / "handoff" / "SKILL.md"
            target.parent.mkdir(parents=True)
            target.write_text(text, encoding="utf-8")
            rc, out = _run(bswap_cli._cmd_handoff, ["--install-skill"], skills_root=skills)
            assert rc == 1, (label, out)
            assert target.read_text(encoding="utf-8") == text, label
            assert "left untouched" in out, (label, out)

    with tempfile.TemporaryDirectory() as td:
        managed = Path(td) / "dotfiles" / "SKILL.md"
        managed.parent.mkdir(parents=True)
        managed.write_text(_EARLIER_SKILL_4265569, encoding="utf-8")
        skills = Path(td) / "skills"
        target = skills / "handoff" / "SKILL.md"
        target.parent.mkdir(parents=True)
        target.symlink_to(managed)
        rc, out = _run(bswap_cli._cmd_handoff, ["--install-skill"], skills_root=skills)
        assert rc == 1, out
        assert target.is_symlink(), "The person's symlink was replaced"
        assert managed.read_text(encoding="utf-8") == _EARLIER_SKILL_4265569


def _skill_git_folder_name(session_id: str) -> str:
    """The note name the skill gives `git rev-parse --git-path`, for *session_id*, as Claude Code
    fills ${CLAUDE_SESSION_ID} in."""
    m = re.search(r"git rev-parse --git-path (belkins-handoff-\S+?\.md)`", bswap_cli._HANDOFF_SKILL_MD)
    assert m, "The skill no longer names a git-folder note"
    return m.group(1).replace("${CLAUDE_SESSION_ID}", session_id).replace("<YYYYMMDD-HHMM>", "20261205-0900")


def test_the_skill_names_its_git_folder_note_by_session_id_and_bswap_handoff_takes_it() -> None:
    """Two sessions in one checkout share one git folder. A note named by time alone there could
    be either's, so the successor of one could follow the other's plan. The skill now puts the
    session id in the git-folder note's name too; `bswap handoff <id>` takes that note over a
    newer note of another session and a newer time-only note lying beside it. The text before
    this one is in the replaced set, so --install-skill upgrades copies of it."""
    text = bswap_cli._HANDOFF_SKILL_MD
    assert "git rev-parse --git-path belkins-handoff-${CLAUDE_SESSION_ID}-<YYYYMMDD-HHMM>.md" in text, text
    assert "git rev-parse --git-path belkins-handoff-<YYYYMMDD-HHMM>.md" not in text, text
    assert hashlib.sha256(_EARLIER_SKILL_1C943EE.encode("utf-8")).hexdigest() in (
        bswap_cli._HANDOFF_SKILL_MD_EARLIER_SHA256
    )
    assert hashlib.sha256(text.encode("utf-8")).hexdigest() not in bswap_cli._HANDOFF_SKILL_MD_EARLIER_SHA256
    with _launch_world(_HEALTHY) as w:
        git = w.repo / ".git"
        own = git / _skill_git_folder_name("sid-orbit-7c")
        assert own.name == "belkins-handoff-sid-orbit-7c-20261205-0900.md", own.name
        own.write_text("## Next Step\nShip the orbit fix.\n", encoding="utf-8")
        other = git / _skill_git_folder_name("sid-vega-2")
        other.write_text("## Next Step\nSomeone else's work.\n", encoding="utf-8")
        timed = git / "belkins-handoff-20261205-1000.md"
        timed.write_text("## Next Step\nA note nobody can tie to a session.\n", encoding="utf-8")
        os.utime(own, (1_000, 1_000))  # ours is the oldest of the three
        assert bswap_cli._discover_handoff_note(w.repo, "sid-orbit-7c", notes_dir=w.handoffs) == own
        rc, out = _run(bswap_cli._cmd_handoff, ["sid-orbit-7c"], confirm=lambda _q: True)
        assert rc == 0, out
        assert "Ship the orbit fix." in out and "Someone else's work." not in out, out
        assert w.launched and w.launched[-1][-1] == f"Read {own}. Continue from Next step.", w.launched


def test_install_skill_leaves_the_current_text_alone() -> None:
    """The current text again is a no-op: not rewritten, said as already installed."""
    with tempfile.TemporaryDirectory() as td:
        skills = Path(td) / "skills"
        target = skills / "handoff" / "SKILL.md"
        target.parent.mkdir(parents=True)
        target.write_text(bswap_cli._HANDOFF_SKILL_MD, encoding="utf-8")
        os.utime(target, (1_000, 1_000))
        inode = target.stat().st_ino
        rc, out = _run(bswap_cli._cmd_handoff, ["--install-skill"], skills_root=skills)
        assert rc == 0 and "Already installed" in out, out
        assert target.stat().st_ino == inode and target.stat().st_mtime == 1_000, "The current text was rewritten"


# ---------------------------------------------------------------------------
# 4. bswap fix-thinking: a guessed owner writes no mapping
# ---------------------------------------------------------------------------


def _session(pid: int, *, owner: int | None) -> SimpleNamespace:
    return SimpleNamespace(
        pid=pid, cwd=f"/work/orbit-{pid}", name=f"s{pid}", status="idle", slot=9, pinned=False,
        owner_slot=owner, owner_account_slot=owner, org_shifted=owner not in (None, 9),
        account_shifted=False, awaiting_account_choice=False, thinking_dropped=False,
        latched_credits=False, hit_rate_limit=False, session_id=f"sid-{pid}", entrypoint="cli",
    )


def _fix_thinking(sessions: tuple[Any, ...], *, guess: int | None = 7) -> tuple[list[tuple[Any, ...]], str]:
    rows = [_row(7, "lee"), _row(9, "pat", is_active=True)]
    src = _FakeAccountSource(rows)
    mapped: list[tuple[Any, ...]] = []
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
            (fleet_mod, "collect", lambda **kw: fleet_mod.FleetSnapshot(sessions=sessions)),
            (fleet_mod, "set_mapping", lambda bdir, cwd, email, org: mapped.append((cwd, email, org))),
            # The newest-transcript guess: it names #7 for a folder whose owner is not recorded.
            (fleet_mod, "detect_workspace_owner_slot", lambda *a, **kw: (guess, guess is not None)),
        ]):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                assert bswap_cli._cmd_sessions(["--fix"]) == 0
    return mapped, _plain(buf.getvalue())


def test_fix_thinking_pins_nothing_from_a_guessed_owner() -> None:
    """A follower with no recorded owner: the guess (#7) labels the row as a guess, and no
    mapping is written, so later `bswap claude` launches there are not locked to org-7."""
    mapped, out = _fix_thinking((_session(202, owner=None),))
    assert mapped == [], f"Pinned a folder to a guessed owner: {mapped}"
    row = next(ln for ln in out.splitlines() if "PID 202" in ln)
    assert "owner=#7 (lee) (guess)" in row, row
    assert "Not pinned: 1 workspace(s)" in out, out


def test_fix_thinking_still_pins_a_recorded_owner() -> None:
    """Control: a recorded owner is pinned as before, and its row carries no guess mark."""
    mapped, out = _fix_thinking((_session(201, owner=7), _session(202, owner=None)))
    assert mapped == [("/work/orbit-201", "lee@example.com", "org-7")], mapped
    row = next(ln for ln in out.splitlines() if "PID 201" in ln)
    assert "owner=#7 (lee)" in row and "(guess)" not in row, row


# ---------------------------------------------------------------------------
# 5. bswap claude: no qualifying seat and no slot asked for -> refuse, never slot 1
# ---------------------------------------------------------------------------


def test_claude_refuses_instead_of_falling_back_to_slot_1() -> None:
    """Every seat disabled and no default login known: nothing launches and the exit is 1,
    with a plain reason, where it used to run `cswap run 1` (a seat that is disabled here)."""
    rows = [_row(1, "pat", disabled=True), _row(2, "kim", disabled=True)]
    with _launch_world(rows) as w:
        rc, out = _run(bswap_cli._cmd_claude_session, [])
        assert rc == 1, out
        assert w.launched == [], f"Launched with no qualifying seat: {w.launched}"
        assert "No seat qualifies" in out and "nothing was launched" in out, out
        assert "bswap claude <N>" in out, out


def test_claude_still_launches_a_slot_that_was_asked_for() -> None:
    """Control: naming a seat still launches on it (with the explicit-slot path), so the
    refusal above is about the automatic choice only."""
    rows = [_row(1, "pat", disabled=True), _row(2, "kim", disabled=True)]
    with _launch_world(rows) as w:
        rc, out = _run(bswap_cli._cmd_claude_session, ["2"])
        assert rc == 0, out
        assert w.launched and w.launched[-1][:3] == ["/usr/local/bin/cswap", "run", "2"], w.launched


def test_claude_still_falls_back_to_the_known_default_login() -> None:
    """Control: when the default login is known, the old fallback to it is kept (only the
    hard-coded slot 1 is gone)."""
    rows = [_row(1, "pat", disabled=True), _row(3, "lee", is_active=True, disabled=True)]
    with _launch_world(rows) as w:
        rc, out = _run(bswap_cli._cmd_claude_session, [])
        assert rc == 0 and "No seat qualifies" not in out, out
        assert [cmd[:3] for cmd in w.launched] == [["/usr/local/bin/cswap", "run", "3"]], w.launched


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
