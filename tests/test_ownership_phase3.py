"""Standalone unit tests for Phase 3 ownership CLI, hooks, handoff & visibility (F5, F7, F8, F9, F10).

Covers:
  - F8 (`hooks.py` + `bswap hooks`): byte-identical `~/.claude/settings.json`
    round-trip (`on` -> `off`), idempotency, user-edit preservation, pure-POSIX
    shell hook execution producing valid `0o600` `.compact_marks.jsonl` (bounded
    to 200 lines), `PreCompact` stdout when armed, silence under `claude -p` /
    unarmed, pinned-slot advisory, `SessionStart` compact mark, and version gate.
  - F7 (`bswap handoff`): opt-in `--install-skill` (`SKILL.md`), handoff-note
    discovery & successor launch via `cswap run <best> --share-history`, and
    two-option latched recovery output.
  - F9 (`account_dialog_off` + `bswap doctor`): `bswap account-dialog` toggle &
    caveat, `CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG=1` env export on supported
    versions only, and `bswap doctor` (`--json` & text) ownership diagnostics.
  - F5 (`bswap sessions` & `bswap roi`): follower grouping by owner, `ASKING` &
    `THINKING` badges, unanimous-owner restore rule (never stranding mixed
    followers), latched two-option recovery, and `bswap roi` crossing counts.

Must run standalone without `app.py` or `rumps`::

    CC_USAGE_WIDGET_NO_REVEAL=1 python3 -W error tests/test_ownership_phase3.py
"""

from __future__ import annotations

import contextlib
import datetime as dt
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
from cc_usage_widget import hooks as hooks_mod  # noqa: E402
from cc_usage_widget.contracts import VENDOR_CLAUDE, AccountRow  # noqa: E402
from cc_usage_widget.state import SettingsStore  # noqa: E402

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
    disabled: bool = False,
    switchable: bool = True,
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
        disabled=disabled,
        switchable=switchable,
        plan_type=plan_type,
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

    def switch_to(self, target: str) -> None:
        self.switched_to.append(str(target))


@contextlib.contextmanager
def _patch_attrs(patches: list[tuple[Any, str, Any]]):
    saved: list[tuple[Any, str, Any, bool]] = []
    for obj, name, val in patches:
        had = hasattr(obj, name)
        old = getattr(obj, name, None)
        saved.append((obj, name, old, had))
        setattr(obj, name, val)
    try:
        yield
    finally:
        for obj, name, old, had in reversed(saved):
            if had:
                setattr(obj, name, old)
            else:
                delattr(obj, name)


# ---------------------------------------------------------------------------
# F8: hooks.py + bswap hooks
# ---------------------------------------------------------------------------

# The hook decides "scripted claude -p" partly from its PARENT's argv (``ps -o args= -p
# "$PPID"``). Run straight from this runner, that parent would be the runner itself, and a
# runner started with " -p " (``pytest -p no:cacheprovider``) would silence every case. So
# each case runs under a parent whose argv the test chooses: a small Python process that
# stands in for Claude Code. Its own code holds no " -p ", only the args after it do.
_HOOK_PARENT = (
    "import os, subprocess, sys; "
    "sys.exit(subprocess.run(['/bin/sh', '-c', os.environ['BELKINS_TEST_HOOK_CMD']]).returncode)"
)


def _run_hook_under(cmd: str, stdin: str, env: dict[str, str], parent_args: tuple[str, ...]) -> Any:
    """Run hook *cmd* with a stand-in Claude Code parent whose argv ends with *parent_args*."""
    return subprocess.run(
        [sys.executable, "-c", _HOOK_PARENT, *parent_args],
        input=stdin,
        text=True,
        capture_output=True,
        env={**env, "BELKINS_TEST_HOOK_CMD": cmd},
        timeout=30,
    )


def test_hooks_byte_identical_round_trip_and_idempotency() -> None:
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        settings = td_p / "settings.json"
        # Deliberately non-standard formatting & key order + pre-existing user hook
        original_text = (
            '{\n'
            '    "zKey": 1,\n'
            '    "aKey": "keep-me",\n'
            '    "hooks": {\n'
            '        "PreCompact": [\n'
            '            {"matcher": "custom", "hooks": [{"type": "command", "command": "echo user-hook"}]}\n'
            '        ]\n'
            '    }\n'
            '}\n'
        )
        settings.write_text(original_text, encoding="utf-8")
        before_bytes = settings.read_bytes()

        assert hooks_mod.hooks_status(settings, widget_home=td_p)["installed"] is False

        st1 = hooks_mod.install_hooks(settings, widget_home=td_p)
        assert st1["installed"] is True
        assert st1["changed"] is True
        assert st1["events"] == ["PreCompact", "SessionStart"]

        bak = hooks_mod.backup_settings_path(settings)
        assert bak.is_file()
        assert bak.read_bytes() == before_bytes
        assert (bak.stat().st_mode & 0o777) == 0o600

        # Idempotent second install
        st2 = hooks_mod.install_hooks(settings, widget_home=td_p)
        assert st2["installed"] is True
        assert st2["changed"] is False

        # User hook is still intact
        parsed = json.loads(settings.read_text(encoding="utf-8"))
        assert parsed["zKey"] == 1 and parsed["aKey"] == "keep-me"
        pre_cmds = [
            h["command"]
            for g in parsed["hooks"]["PreCompact"]
            for h in g.get("hooks", [])
        ]
        assert "echo user-hook" in pre_cmds
        assert any(hooks_mod.PRECOMPACT_MARKER in c for c in pre_cmds)
        # Zero Python startup inside hook commands
        for c in pre_cmds:
            if hooks_mod.HOOK_MARKER_PREFIX in c:
                assert "python" not in c.lower(), f"Hook must not invoke Python: {c}"

        # Uninstall restores exact original bytes
        st3 = hooks_mod.uninstall_hooks(settings, widget_home=td_p)
        assert st3["installed"] is False
        assert st3["changed"] is True
        assert st3["restored_exact"] is True
        assert settings.read_bytes() == before_bytes


def test_hooks_uninstall_preserves_concurrent_user_edits() -> None:
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        settings = td_p / "settings.json"
        settings.write_text('{"model": "opus"}\n', encoding="utf-8")

        hooks_mod.install_hooks(settings, widget_home=td_p)
        # User edits settings.json while hooks are installed
        data = json.loads(settings.read_text(encoding="utf-8"))
        data["theme"] = "dark"
        settings.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

        st = hooks_mod.uninstall_hooks(settings, widget_home=td_p)
        assert st["installed"] is False
        assert st["changed"] is True
        assert st["restored_exact"] is False

        after = json.loads(settings.read_text(encoding="utf-8"))
        assert after == {"model": "opus", "theme": "dark"}


def test_hooks_shell_execution_marks_armed_print_mode_and_bounds() -> None:
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        cmd_pre = hooks_mod.build_precompact_command(td_p)
        cmd_ss = hooks_mod.build_sessionstart_command(td_p)
        marks = hooks_mod.marks_file_path(td_p)
        armed = hooks_mod.armed_file_path(td_p)
        base_env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}

        # 1. PreCompact with no armed file -> silent, valid JSONL
        p1 = subprocess.run(
            ["/bin/sh", "-c", cmd_pre],
            input='{"session_id":"sid-1","trigger":"auto"}',
            text=True,
            capture_output=True,
            env=base_env,
        )
        assert p1.returncode == 0
        assert p1.stdout == ""

        # 2. PreCompact with armed=false -> silent
        armed.write_text(
            json.dumps({"armed": False, "ts": 100.0, "from_slot": 1, "to_slot": 2, "cross_org": True, "pinned_warn_slots": []}),
            encoding="utf-8",
        )
        p2 = subprocess.run(
            ["/bin/sh", "-c", cmd_pre],
            input='{"session_id":"sid-2","source":"manual"}',
            text=True,
            capture_output=True,
            env=base_env,
        )
        assert p2.returncode == 0
        assert p2.stdout == ""

        # 3. PreCompact with armed=true (follower, no CLAUDE_CONFIG_DIR) -> prints guidance
        armed.write_text(
            json.dumps({"armed": True, "ts": 101.0, "from_slot": 1, "to_slot": 2, "cross_org": True, "pinned_warn_slots": [7]}),
            encoding="utf-8",
        )
        p3 = _run_hook_under(cmd_pre, '{"session_id":"sid-3","trigger":"auto"}', base_env, ("--verbose",))
        assert p3.returncode == 0
        assert "decisions" in p3.stdout and "state of the tree" in p3.stdout and "next step" in p3.stdout

        # 4. PreCompact armed under claude -p (CLAUDE_CODE_PRINT=1) -> silent
        p4 = subprocess.run(
            ["/bin/sh", "-c", cmd_pre],
            input='{"session_id":"sid-4","trigger":"auto"}',
            text=True,
            capture_output=True,
            env={**base_env, "CLAUDE_CODE_PRINT": "1"},
        )
        assert p4.returncode == 0
        assert p4.stdout == ""

        # 5. PreCompact pinned on warned slot #7 -> prints slot advisory
        p5 = _run_hook_under(
            cmd_pre,
            '{"session_id":"sid-5","trigger":"auto"}',
            {**base_env, "CLAUDE_CONFIG_DIR": "/tmp/.claude-swap-backup/sessions/7-work"},
            ("--verbose",),
        )
        assert p5.returncode == 0
        assert "slot #7 nearing limit" in p5.stdout

        # 6. SessionStart compact -> silent, appends SessionStart mark
        p6 = subprocess.run(
            ["/bin/sh", "-c", cmd_ss],
            input='{"session_id":"sid-6","source":"compact"}',
            text=True,
            capture_output=True,
            env=base_env,
        )
        assert p6.returncode == 0
        assert p6.stdout == ""

        assert marks.is_file()
        assert (marks.stat().st_mode & 0o777) == 0o600
        rows = [json.loads(line) for line in marks.read_text(encoding="utf-8").splitlines() if line.strip()]
        assert len(rows) == 6
        assert rows[0]["event"] == "PreCompact" and rows[0]["session_id"] == "sid-1" and rows[0]["config_dir"] == ""
        # A pinned profile's mark holds its slot number, never its path (SPEC-CAPACITY 17.8).
        assert rows[4]["config_dir"] == "pinned" and rows[4]["slot"] == "7", rows[4]
        assert "claude-swap-backup" not in marks.read_text(encoding="utf-8")
        assert rows[5]["event"] == "SessionStart" and rows[5]["source"] == "compact"

        # 7. Tail bound <= 200 lines
        marks.write_text(
            "\n".join(json.dumps({"ts": i, "event": "PreCompact", "source": "auto", "session_id": f"s-{i}", "config_dir": ""}) for i in range(250)) + "\n",
            encoding="utf-8",
        )
        p7 = subprocess.run(
            ["/bin/sh", "-c", cmd_ss],
            input='{"session_id":"sid-last","source":"compact"}',
            text=True,
            capture_output=True,
            env=base_env,
        )
        assert p7.returncode == 0
        bounded = [json.loads(line) for line in marks.read_text(encoding="utf-8").splitlines() if line.strip()]
        assert len(bounded) == hooks_mod.MAX_MARKS_LINES
        assert bounded[-1]["session_id"] == "sid-last"


def test_version_gate_for_account_dialog_off() -> None:
    assert hooks_mod.MIN_CLAUDE_CODE_VERSION_ACCOUNT_DIALOG_OFF == "2.1.337"
    assert hooks_mod.account_dialog_off_supported("2.1.337") is True
    assert hooks_mod.account_dialog_off_supported("2.1.338 (Claude Code)") is True
    assert hooks_mod.account_dialog_off_supported("2.2.0") is True
    assert hooks_mod.account_dialog_off_supported("2.1.336") is False
    assert hooks_mod.account_dialog_off_supported("2.1.333") is False
    assert hooks_mod.account_dialog_off_supported(None) is False


def test_hooks_stay_silent_on_every_real_scripted_route() -> None:
    """Guidance text in scripted ``claude -p`` output corrupts someone's pipeline (E7: hooks DO
    run under ``-p``). Each real route must silence it on its own: the ``sdk-cli`` entrypoint
    Claude Code sets in subprocess mode, and ``-p`` / ``--print`` in the parent's argv. The same
    armed follower with an interactive parent and ``CLAUDE_CODE_ENTRYPOINT=cli`` still gets it."""
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        cmd_pre = hooks_mod.build_precompact_command(td_p)
        hooks_mod.armed_file_path(td_p).write_text(
            json.dumps({"armed": True, "ts": 1.0, "from_slot": 1, "to_slot": 2, "cross_org": True,
                        "pinned_warn_slots": [7]}),
            encoding="utf-8",
        )
        base_env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
        stdin = '{"session_id":"sid-r","trigger":"auto"}'
        pinned_env = {**base_env, "CLAUDE_CONFIG_DIR": "/tmp/.claude-swap-backup/sessions/7-work"}

        loud = _run_hook_under(cmd_pre, stdin, {**base_env, "CLAUDE_CODE_ENTRYPOINT": "cli"}, ("--resume", "abc"))
        assert loud.returncode == 0 and "next step" in loud.stdout, loud.stdout
        loud_pin = _run_hook_under(cmd_pre, stdin, pinned_env, ("--resume", "abc"))
        assert "slot #7 nearing limit" in loud_pin.stdout, loud_pin.stdout

        routes = {
            "entrypoint sdk-cli": ({**base_env, "CLAUDE_CODE_ENTRYPOINT": "sdk-cli"}, ("--resume", "abc")),
            "argv -p": (base_env, ("-p", "summarize")),
            "argv --print": (base_env, ("--print", "summarize")),
            "argv -p, pinned": (pinned_env, ("-p", "summarize")),
        }
        for label, (env, argv) in routes.items():
            got = _run_hook_under(cmd_pre, stdin, env, argv)
            assert got.returncode == 0, (label, got.returncode)
            assert got.stdout == "", (label, got.stdout)
        # The marks line is still written on every route: silence is about stdout only.
        marks = hooks_mod.marks_file_path(td_p).read_text(encoding="utf-8").splitlines()
        assert len(marks) == 2 + len(routes), marks


def _dotfiles_home(td_p: Path, text: str) -> tuple[Path, Path]:
    """``<home>/.claude/settings.json`` as a symlink into ``<td>/dotfiles`` (E7's shape)."""
    target = td_p / "dotfiles" / "claude-settings.json"
    target.parent.mkdir(parents=True)
    target.write_text(text, encoding="utf-8")
    link = td_p / "home" / ".claude" / "settings.json"
    link.parent.mkdir(parents=True)
    link.symlink_to(target)
    return link, target


def test_hooks_write_through_a_symlinked_settings_file() -> None:
    """A dotfiles-managed ``settings.json`` is a symlink; ``os.replace`` on the link would turn it
    into a plain file, so the dotfiles copy goes stale and the link is lost without a word. On and
    off must leave the link a link, put the edit in the file it points to, and restore it exactly."""
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        original = '{\n  "model": "opus",\n  "theme": "dark"\n}\n'
        link, target = _dotfiles_home(td_p, original)
        target.chmod(0o644)

        st = hooks_mod.install_hooks(link, widget_home=td_p)
        assert st["installed"] is True and st["changed"] is True
        assert link.is_symlink(), "install replaced the symlink with a plain file"
        assert Path(os.readlink(link)) == target
        on_disk = json.loads(target.read_text(encoding="utf-8"))
        assert on_disk["model"] == "opus" and "PreCompact" in on_disk["hooks"], on_disk
        assert (target.stat().st_mode & 0o777) == 0o644, oct(target.stat().st_mode)
        # No stray temp files beside either end.
        assert sorted(p.name for p in target.parent.iterdir()) == ["claude-settings.json"]

        st2 = hooks_mod.uninstall_hooks(link, widget_home=td_p)
        assert st2["changed"] is True and st2["restored_exact"] is True
        assert link.is_symlink(), "uninstall replaced the symlink with a plain file"
        assert target.read_text(encoding="utf-8") == original

        # A link to nothing is refused, and nothing is created at its far end.
        gone = td_p / "dotfiles" / "missing.json"
        dangling = td_p / "home2" / ".claude" / "settings.json"
        dangling.parent.mkdir(parents=True)
        dangling.symlink_to(gone)
        try:
            hooks_mod.install_hooks(dangling, widget_home=td_p)
        except ValueError as exc:
            assert "link to a missing file" in str(exc) and str(td_p) not in str(exc), exc
        else:
            raise AssertionError("install through a dangling settings link must be refused")
        assert dangling.is_symlink() and not gone.exists()


def test_hooks_refuse_an_unparseable_settings_file_untouched() -> None:
    """Claude Code's settings may be mid-edit by hand. A file that is not a JSON object is
    refused by on and off alike: same bytes after, no backup taken, and the error names the
    file only (no folder path)."""
    for bad in ('{"model": "opus",,}\n', '["not", "an", "object"]\n'):
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            settings = td_p / "settings.json"
            settings.write_text(bad, encoding="utf-8")
            for op in (hooks_mod.install_hooks, hooks_mod.uninstall_hooks):
                try:
                    op(settings, widget_home=td_p)
                except ValueError as exc:
                    assert "settings.json" in str(exc) and str(td_p) not in str(exc), exc
                else:
                    raise AssertionError(f"{op.__name__} accepted {bad!r}")
                assert settings.read_text(encoding="utf-8") == bad
                assert not hooks_mod.backup_settings_path(settings).exists()


def test_hooks_keep_a_concurrent_claude_code_write() -> None:
    """Claude Code writes ``settings.json`` itself (``/model`` saving a default). A write that
    lands between our read and our write must survive: the edit is made again on the new bytes.
    When the file never holds still, nothing is written rather than overwriting it."""
    real_read = hooks_mod._read_bytes_or_none

    for op_name in ("install", "uninstall"):
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            settings = td_p / "settings.json"
            settings.write_text('{"model": "opus"}\n', encoding="utf-8")
            if op_name == "uninstall":
                hooks_mod.install_hooks(settings, widget_home=td_p)
            calls = {"n": 0}

            def racing_read(path: Path) -> bytes | None:
                out = real_read(path)
                calls["n"] += 1
                if calls["n"] == 1:  # Claude Code saves a new default right after our read
                    data = json.loads(path.read_text(encoding="utf-8"))
                    data["model"] = "fable"
                    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
                return out

            with _patch_attrs([(hooks_mod, "_read_bytes_or_none", racing_read)]):
                op = hooks_mod.install_hooks if op_name == "install" else hooks_mod.uninstall_hooks
                st = op(settings, widget_home=td_p)
            after = json.loads(settings.read_text(encoding="utf-8"))
            assert after["model"] == "fable", (op_name, after)
            assert st["installed"] is (op_name == "install"), (op_name, st)
            assert ("hooks" in after) is (op_name == "install"), (op_name, after)

    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        settings = td_p / "settings.json"
        settings.write_text('{"n": 0}\n', encoding="utf-8")
        counter = {"n": 0}

        def never_still(path: Path) -> bytes | None:
            out = real_read(path)
            counter["n"] += 1
            path.write_text(json.dumps({"n": counter["n"]}) + "\n", encoding="utf-8")
            return out

        with _patch_attrs([(hooks_mod, "_read_bytes_or_none", never_still)]):
            try:
                hooks_mod.install_hooks(settings, widget_home=td_p)
            except ValueError as exc:
                assert "kept changing" in str(exc), exc
            else:
                raise AssertionError("a file that never holds still must not be overwritten")
        assert "hooks" not in json.loads(settings.read_text(encoding="utf-8"))


def test_hooks_wait_their_turn_behind_another_bswap() -> None:
    """Two ``bswap hooks`` runs at once (a second terminal, the panel's button) must not
    interleave their read-modify-write. While another holds the lock, the edit waits a bounded
    time and then refuses, leaving the file exactly as it was."""
    import fcntl

    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        settings = td_p / "settings.json"
        settings.write_text('{"model": "opus"}\n', encoding="utf-8")
        lock = settings.with_name(".settings.json.belkins.lock")
        fd = os.open(str(lock), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            with _patch_attrs([(hooks_mod, "_LOCK_WAIT_S", 0.2)]):
                try:
                    hooks_mod.install_hooks(settings, widget_home=td_p)
                except ValueError as exc:
                    assert "another bswap" in str(exc), exc
                else:
                    raise AssertionError("install ran while another bswap held the lock")
            assert settings.read_text(encoding="utf-8") == '{"model": "opus"}\n'
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
        assert hooks_mod.install_hooks(settings, widget_home=td_p)["installed"] is True
        assert (lock.stat().st_mode & 0o777) == 0o600


def test_hooks_off_keeps_a_users_empty_event_list() -> None:
    """``bswap hooks off`` promises never to change user hooks. A user's own empty list under an
    event that comes AFTER ours in the file (``"Stop": []``) is the user's and must survive."""
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        settings = td_p / "settings.json"
        settings.write_text('{"model": "opus"}\n', encoding="utf-8")
        hooks_mod.install_hooks(settings, widget_home=td_p)
        data = json.loads(settings.read_text(encoding="utf-8"))
        assert list(data["hooks"]) == ["PreCompact", "SessionStart"]
        data["hooks"]["Stop"] = []  # added after ours, so it is walked after a stripped event
        settings.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

        st = hooks_mod.uninstall_hooks(settings, widget_home=td_p)
        assert st["changed"] is True and st["installed"] is False
        assert json.loads(settings.read_text(encoding="utf-8")) == {"model": "opus", "hooks": {"Stop": []}}


def test_hooks_version_gate_is_the_accounts_gate() -> None:
    """One gate for ``CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG`` (review SHOULD 5): the CLI exports the
    variable through hooks, the engine holds the alert through accounts, and two parsers once
    disagreed on the same text. hooks must hand out the accounts function itself."""
    assert hooks_mod.account_dialog_off_supported is accounts_mod.account_dialog_off_supported
    assert hooks_mod.MIN_CLAUDE_CODE_VERSION_ACCOUNT_DIALOG_OFF is accounts_mod.MIN_CLAUDE_CODE_VERSION_ACCOUNT_DIALOG_OFF


def test_bswap_hooks_cli_round_trip() -> None:
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        settings = td_p / "settings.json"
        settings.write_text('{"foo": "bar"}\n', encoding="utf-8")
        before = settings.read_bytes()

        with _patch_attrs([
            (bswap_cli, "_data_home", lambda: td_p),
            (bswap_cli, "_notify_panel_wake", lambda scopes: None),
        ]):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc_on = bswap_cli._cmd_hooks(["on"], settings_path=settings)
            assert rc_on == 0
            assert "Installed" in _plain(buf.getvalue())

            buf2 = io.StringIO()
            with contextlib.redirect_stdout(buf2):
                rc_st = bswap_cli._cmd_hooks(["status"], settings_path=settings)
            assert rc_st == 0
            assert "INSTALLED" in _plain(buf2.getvalue())

            buf3 = io.StringIO()
            with contextlib.redirect_stdout(buf3):
                rc_off = bswap_cli._cmd_hooks(["off"], settings_path=settings)
            assert rc_off == 0
            assert settings.read_bytes() == before


# ---------------------------------------------------------------------------
# F7: bswap handoff + opt-in skill + latched recovery
# ---------------------------------------------------------------------------

def test_handoff_install_skill_opt_in() -> None:
    with tempfile.TemporaryDirectory() as td:
        skills_root = Path(td) / "skills"
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = bswap_cli._cmd_handoff(["--install-skill"], skills_root=skills_root)
        assert rc == 0
        skill_file = skills_root / "handoff" / "SKILL.md"
        assert skill_file.is_file()
        content = skill_file.read_text(encoding="utf-8")
        for needle in ("Goal", "Done", "Decisions & Why", "State of Tree", "Next Step", "Do Not Redo", "Open Questions"):
            assert needle in content, f"Missing {needle!r} in SKILL.md"


def test_handoff_launches_pinned_successor_from_note() -> None:
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        # The skill writes notes inside the repository's git folder (never the working tree).
        (td_p / ".git").mkdir()
        note = td_p / ".git" / "belkins-handoff-20261205.md"
        note.write_text("# Handoff\n## Next Step\nShip Phase 3.\n", encoding="utf-8")

        rows = [
            _row(1, "acct-1", is_active=True, five_hour_pct=96.0, seven_day_pct=90.0),
            _row(2, "acct-2", is_active=False, five_hour_pct=15.0, seven_day_pct=20.0),
        ]
        src = _FakeAccountSource(rows)
        sess = SimpleNamespace(
            pid=4242,
            cwd=str(td_p),
            name="phase3-work",
            status="idle",
            slot=1,
            pinned=False,
            owner_slot=1,
            org_shifted=False,
            latched_credits=False,
            hit_rate_limit=False,
            session_id="sess-abc-123",
        )
        launched: list[list[str]] = []

        def _fake_run(cmd: list[str], **kwargs: Any) -> SimpleNamespace:
            launched.append(list(cmd))
            return SimpleNamespace(returncode=0)

        store = SettingsStore(path=td_p / "settings.json")
        store.load()
        with _patch_attrs([
            (bswap_cli, "_find_cswap", lambda: Path("/usr/local/bin/cswap")),
            (bswap_cli, "_backup_dir", lambda: td_p),
            (bswap_cli, "_widget_settings_store", lambda: store),
            (accounts_mod, "create_account_source", lambda: src),
            (fleet_mod, "account_identities", lambda bdir: {1: ("a1@x", "org-1"), 2: ("a2@x", "org-2")}),
            (fleet_mod, "collect", lambda **kw: fleet_mod.FleetSnapshot(sessions=(sess,))),
            (subprocess, "run", _fake_run),
        ]):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = bswap_cli._cmd_handoff(["sess-abc-123"], confirm=lambda _q: True)
            assert rc == 0
            assert len(launched) == 1
            cmd = launched[0]
            assert cmd[:4] == ["/usr/local/bin/cswap", "run", "2", "--share-history"]
            assert cmd[4] == "--"
            assert f"Read {note}. Continue from Next step." == cmd[5]


def test_handoff_does_not_prefer_an_owner_whose_usage_was_not_read() -> None:
    """The panel never calls a stopped session's account open when its usage read is stale
    (SPEC-CAPACITY 17.1 rule 5). Admission alone judges such an account on its last figures,
    so handoff preferred a stale owner that looked empty over an account known to have room
    (the wave-5 review): the successor goes to the account that was read. The words never call
    the owner spent, and a freshly read owner with room is still the choice."""
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        (td_p / ".git").mkdir()
        note = td_p / ".git" / "belkins-handoff-20261205.md"
        note.write_text("# Handoff\n## Next Step\nShip it.\n", encoding="utf-8")
        # The default login (slot 3) is nearly full and never the choice: both candidates are
        # pinned launches, so the test stays off the default-login path and its follower checks.
        busy = _row(3, "acct-3", is_active=True, five_hour_pct=96.0, seven_day_pct=90.0)
        # Last read long ago at 5% and 5%: by those figures alone it is the best account there is.
        import dataclasses

        unread = dataclasses.replace(_row(1, "acct-1", is_active=False, five_hour_pct=5.0, seven_day_pct=5.0),
                                     usage_age_seconds=1_000_000.0)
        assert unread.usage_is_stale, "the fixture must be a stale read"
        fresh = _row(2, "acct-2", is_active=False, five_hour_pct=15.0, seven_day_pct=20.0)
        sess = SimpleNamespace(pid=4242, cwd=str(td_p), name="work", status="idle", slot=1, pinned=False,
                               owner_slot=1, org_shifted=False, latched_credits=False, hit_rate_limit=False,
                               session_id="sess-abc-123")
        store = SettingsStore(path=td_p / "settings.json")
        store.load()

        def run(rows: list[Any]) -> tuple[int, list[list[str]], str]:
            launched: list[list[str]] = []

            def _fake_run(cmd: list[str], **kwargs: Any) -> SimpleNamespace:
                launched.append(list(cmd))
                return SimpleNamespace(returncode=0)

            with _patch_attrs([
                (bswap_cli, "_find_cswap", lambda: Path("/usr/local/bin/cswap")),
                (bswap_cli, "_backup_dir", lambda: td_p),
                (bswap_cli, "_widget_settings_store", lambda: store),
                (accounts_mod, "create_account_source", lambda: _FakeAccountSource(rows)),
                (fleet_mod, "account_identities",
                 lambda bdir: {1: ("a1@x", "org-1"), 2: ("a2@x", "org-2"), 3: ("a3@x", "org-3")}),
                (fleet_mod, "collect", lambda **kw: fleet_mod.FleetSnapshot(sessions=(sess,))),
                (subprocess, "run", _fake_run),
            ]):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = bswap_cli._cmd_handoff(["sess-abc-123"], confirm=lambda _q: True)
            runs = [cmd for cmd in launched if cmd[:2] == ["/usr/local/bin/cswap", "run"]]
            return rc, runs, _plain(buf.getvalue())

        rc, launched, out = run([busy, unread, fresh])
        assert rc == 0 and len(launched) == 1, (rc, launched, out)
        assert launched[0][:3] == ["/usr/local/bin/cswap", "run", "2"], launched[0]
        assert "latched/spent" not in out, out
        # Read and with room, the owner is still the natural successor.
        read_owner = _row(1, "acct-1", is_active=False, five_hour_pct=5.0, seven_day_pct=5.0)
        crowded = _row(2, "acct-2", is_active=False, five_hour_pct=60.0, seven_day_pct=70.0)
        rc, launched, out = run([busy, read_owner, crowded])
        assert rc == 0 and len(launched) == 1 and launched[0][:3] == ["/usr/local/bin/cswap", "run", "1"], (rc, launched)


def test_handoff_latched_session_prints_both_recovery_options() -> None:
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        now = 1_800_000_000.0
        rows = [
            _row(
                7,
                "owner-7",
                is_active=True,
                five_hour_pct=100.0,
                seven_day_pct=92.0,
                five_hour_resets_at=_iso(now + 3600),
            ),
            _row(9, "fresh-9", is_active=False, five_hour_pct=10.0, seven_day_pct=12.0),
        ]
        src = _FakeAccountSource(rows)
        sess = SimpleNamespace(
            pid=5150,
            cwd=str(td_p),
            name="latched-work",
            status="idle",
            slot=7,
            pinned=False,
            owner_slot=7,
            org_shifted=False,
            latched_credits=True,
            hit_rate_limit=False,
            session_id="sess-latched-99",
        )
        store = SettingsStore(path=td_p / "settings.json")
        store.load()
        with _patch_attrs([
            (bswap_cli, "_backup_dir", lambda: td_p),
            (bswap_cli, "_now_ts", lambda: now),
            (bswap_cli, "_widget_settings_store", lambda: store),
            (accounts_mod, "create_account_source", lambda: src),
            (fleet_mod, "account_identities", lambda bdir: {7: ("a7@x", "org-7"), 9: ("a9@x", "org-9")}),
            (fleet_mod, "collect", lambda **kw: fleet_mod.FleetSnapshot(sessions=(sess,))),
        ]):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = bswap_cli._cmd_handoff(["sess-latched-99"])
            assert rc == 0
            out = _plain(buf.getvalue())
            assert "bswap claude 7 -- --resume sess-latched-99" in out
            assert "bswap claude 9 --cross-account -- --resume sess-latched-99" in out
            assert "full reread" in out and "reasoning regenerated" in out


# ---------------------------------------------------------------------------
# F9: account_dialog_off + bswap doctor
# ---------------------------------------------------------------------------

def test_account_dialog_cli_and_env_export() -> None:
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        store = SettingsStore(path=td_p / "settings.json")
        store.load()

        with _patch_attrs([
            (bswap_cli, "_data_home", lambda: td_p),
            (bswap_cli, "_widget_settings_store", lambda: store),
            (bswap_cli, "_notify_panel_wake", lambda scopes: None),
            (hooks_mod, "claude_code_version", lambda *a, **kw: "2.1.337"),
        ]):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc_on = bswap_cli._cmd_account_dialog(["on"])
            assert rc_on == 0
            out = _plain(buf.getvalue())
            assert "shares its history with that account" in out
            assert "does not prevent cross-org thinking drops" in out
            assert bswap_cli._account_dialog_off_enabled() is True

            # Supported version + enabled -> exports CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG=1
            env = bswap_cli._claude_child_env()
            assert env is not None and env.get("CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG") == "1"

            # Unsupported version -> does NOT export
            with _patch_attrs([(hooks_mod, "claude_code_version", lambda *a, **kw: "2.1.336")]):
                assert bswap_cli._claude_child_env() is None

            # Disabled -> does NOT export
            buf_off = io.StringIO()
            with contextlib.redirect_stdout(buf_off):
                rc_off = bswap_cli._cmd_account_dialog(["off"])
            assert rc_off == 0
            assert bswap_cli._account_dialog_off_enabled() is False
            assert bswap_cli._claude_child_env() is None


def test_doctor_reports_ownership_version_followers_and_hooks() -> None:
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        store = SettingsStore(path=td_p / "settings.json")
        store.load()
        rows = [_row(1, "acct-1", is_active=True)]
        src = _FakeAccountSource(rows)
        follower = SimpleNamespace(
            pid=9001,
            cwd=str(td_p),
            name="proj",
            status="idle",
            slot=1,
            pinned=False,
            owner_slot=1,
            org_shifted=False,
            latched_credits=False,
            hit_rate_limit=False,
            session_id="sid-doc-1",
        )
        with _patch_attrs([
            (bswap_cli, "_data_home", lambda: td_p),
            (bswap_cli, "_backup_dir", lambda: td_p),
            (bswap_cli, "_widget_settings_store", lambda: store),
            (bswap_cli, "_shim_status", lambda: {"installed": False, "in_path": False}),
            (bswap_cli, "_check_launchagent_status", lambda: ("skipped", "test")),
            (bswap_cli, "_check_runtime_venv_health", lambda: {"checked": False, "version_ok": True, "rumps_appkit_ok": True, "error": ""}),
            (bswap_cli, "_detect_rival_actors", lambda: []),
            (bswap_cli, "_collect_codex_quota_rows", lambda **kw: []),
            (bswap_cli, "_inspect_agy_key_health", lambda: {"configured": False, "source": None, "bad_perms": False, "is_symlink": False, "malformed": False, "path": ""}),
            (bswap_cli, "_read_cached_update_info", lambda: None),
            (bswap_cli, "_worktrees_doctor_view", lambda: None),
            (accounts_mod, "create_account_source", lambda: src),
            (fleet_mod, "account_identities", lambda bdir: {1: ("a1@x", "org-1")}),
            (fleet_mod, "collect", lambda **kw: fleet_mod.FleetSnapshot(sessions=(follower,))),
            (hooks_mod, "claude_code_version", lambda *a, **kw: "2.1.337"),
            (hooks_mod, "hooks_status", lambda **kw: {"installed": True, "events": ["PreCompact", "SessionStart"], "marks_path": str(td_p / ".compact_marks.jsonl")}),
        ]):
            buf_json = io.StringIO()
            with contextlib.redirect_stdout(buf_json):
                rc = bswap_cli._cmd_doctor(["--json"])
            assert rc == 0
            payload = json.loads(buf_json.getvalue())
            own = payload["ownership"]
            assert own["claude_code_version"] == "2.1.337"
            assert own["account_dialog_off_supported"] is True
            assert own["account_dialog_off"] is False
            assert own["live_followers"] == 1
            assert own["recommend_shim"] is True
            assert own["hooks"]["installed"] is True
            assert own["hooks"]["events"] == ["PreCompact", "SessionStart"]

            buf_txt = io.StringIO()
            with contextlib.redirect_stdout(buf_txt):
                rc2 = bswap_cli._cmd_doctor([])
            assert rc2 == 0
            txt = _plain(buf_txt.getvalue())
            assert "Claude Code: 2.1.337" in txt
            assert "bswap hooks: INSTALLED" in txt
            assert "bswap shim on" in txt


# ---------------------------------------------------------------------------
# F5: bswap sessions & bswap roi
# ---------------------------------------------------------------------------

def test_sessions_badges_grouping_and_unanimous_owner_restore() -> None:
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        store = SettingsStore(path=td_p / "settings.json")
        store.load()
        rows = [
            _row(7, "owner-7", is_active=False, five_hour_pct=15.0, seven_day_pct=20.0),
            _row(9, "owner-9", is_active=True, five_hour_pct=20.0, seven_day_pct=25.0),
        ]

        # Case A: Mixed follower owners (#7 x2, #9 x1) -> NO [Restore] and fix-thinking does NOT switch!
        src_mixed = _FakeAccountSource(rows)
        mixed_sessions = (
            SimpleNamespace(pid=101, cwd="/tmp/proj-a", name="a", status="idle", slot=9, pinned=False, owner_slot=7, owner_account_slot=7, org_shifted=True, account_shifted=True, awaiting_account_choice=True, thinking_dropped=False, latched_credits=False, hit_rate_limit=False, session_id="s-a"),
            SimpleNamespace(pid=102, cwd="/tmp/proj-b", name="b", status="busy", slot=9, pinned=False, owner_slot=7, owner_account_slot=7, org_shifted=True, account_shifted=True, awaiting_account_choice=False, thinking_dropped=True, latched_credits=False, hit_rate_limit=False, session_id="s-b"),
            SimpleNamespace(pid=103, cwd="/tmp/proj-c", name="c", status="idle", slot=9, pinned=False, owner_slot=9, owner_account_slot=9, org_shifted=False, account_shifted=False, awaiting_account_choice=False, thinking_dropped=False, latched_credits=False, hit_rate_limit=False, session_id="s-c"),
        )
        with _patch_attrs([
            (bswap_cli, "_backup_dir", lambda: td_p),
            (bswap_cli, "_widget_settings_store", lambda: store),
            (bswap_cli, "_ensure_optimal_autoswitch_policy", lambda bdir: False),
            (bswap_cli, "_notify_panel_wake", lambda scopes: None),
            (accounts_mod, "create_account_source", lambda: src_mixed),
            (fleet_mod, "account_identities", lambda bdir: {7: ("a7@x", "org-7"), 9: ("a9@x", "org-9")}),
            (fleet_mod, "collect", lambda **kw: fleet_mod.FleetSnapshot(sessions=mixed_sessions)),
            (fleet_mod, "set_mapping", lambda *a, **kw: None),
        ]):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = bswap_cli._cmd_sessions(["--fix"])
            assert rc == 0
            out = _plain(buf.getvalue())
            assert "2 followers on #7 · 1 on #9" in out
            assert "ASKING" in out
            assert "THINKING" in out
            assert "Restore held" in out
            assert "[Restore #" not in out
            assert src_mixed.switched_to == [], f"Must not switch global login under mixed owners: {src_mixed.switched_to}"

        # Case B: Unanimous follower owner (#7 x2) -> offers [Restore #7] and --fix restores #7!
        src_unan = _FakeAccountSource(rows)
        unan_sessions = (
            SimpleNamespace(pid=201, cwd="/tmp/proj-a", name="a", status="idle", slot=9, pinned=False, owner_slot=7, owner_account_slot=7, org_shifted=True, account_shifted=True, awaiting_account_choice=True, thinking_dropped=False, latched_credits=False, hit_rate_limit=False, session_id="s-a"),
            SimpleNamespace(pid=202, cwd="/tmp/proj-b", name="b", status="idle", slot=9, pinned=False, owner_slot=7, owner_account_slot=7, org_shifted=True, account_shifted=True, awaiting_account_choice=False, thinking_dropped=False, latched_credits=False, hit_rate_limit=False, session_id="s-b"),
        )
        with _patch_attrs([
            (bswap_cli, "_backup_dir", lambda: td_p),
            (bswap_cli, "_widget_settings_store", lambda: store),
            (bswap_cli, "_ensure_optimal_autoswitch_policy", lambda bdir: False),
            (bswap_cli, "_notify_panel_wake", lambda scopes: None),
            (accounts_mod, "create_account_source", lambda: src_unan),
            (accounts_mod, "record_cli_switch_marker", lambda bdir, t: None),
            (fleet_mod, "account_identities", lambda bdir: {7: ("a7@x", "org-7"), 9: ("a9@x", "org-9")}),
            (fleet_mod, "collect", lambda **kw: fleet_mod.FleetSnapshot(sessions=unan_sessions)),
            (fleet_mod, "set_mapping", lambda *a, **kw: None),
        ]):
            buf_ro = io.StringIO()
            with contextlib.redirect_stdout(buf_ro):
                rc_ro = bswap_cli._cmd_sessions([])
            assert rc_ro == 0
            assert "[Restore #7]" in _plain(buf_ro.getvalue())

            buf_fix = io.StringIO()
            with contextlib.redirect_stdout(buf_fix):
                rc_fix = bswap_cli._cmd_sessions(["--fix"])
            assert rc_fix == 0
            assert src_unan.switched_to == ["7"]


def test_roi_counts_crossings_with_zero_false_positives() -> None:
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        sessions_dir = td_p / "sessions"
        projects_dir = td_p / "projects"
        sessions_dir.mkdir()
        proj = projects_dir / "proj"
        proj.mkdir(parents=True)
        transcript = proj / "sess1.jsonl"
        lines = [
            # False positive traps in user prompts (E3 & E4 text quoted by user!)
            json.dumps({"type": "user", "message": {"role": "user", "content": "This session belongs to another account, so nothing was sent."}}),
            json.dumps({"type": "user", "message": {"role": "user", "content": "Claude can't use thinking from another organization stored_login_refused"}}),
            # Real E3 main-thread stored_login_refused
            json.dumps({"type": "assistant", "isApiErrorMessage": True, "isSidechain": False, "apiError": "stored_login_refused"}),
            # Real E4 thinking dropped
            json.dumps({"type": "system", "subtype": "informational", "level": "warning", "content": "Claude can't use thinking from another organization"}),
        ]
        transcript.write_text("\n".join(lines) + "\n", encoding="utf-8")

        real_counter = fleet_mod.count_session_crossings
        seen_calls: list[tuple[tuple[Any, ...], dict[str, Any], dict[str, int]]] = []

        def _spy_counter(*a: Any, **kw: Any) -> dict[str, int]:
            res = real_counter(*a, **kw)
            seen_calls.append((a, dict(kw), dict(res)))
            return res

        orig_sess_env = os.environ.get("CC_USAGE_WIDGET_SESSIONS_DIR")
        try:
            os.environ["CC_USAGE_WIDGET_SESSIONS_DIR"] = str(sessions_dir)
            with _patch_attrs([(fleet_mod, "count_session_crossings", _spy_counter)]):
                # 1. Default call (`projects_dir=None`, `days=14`) hits real `fleet.count_session_crossings(max_age_s=...)`
                counts_default = bswap_cli._recent_session_crossings(days=14)
                assert counts_default == {"account_crossings": 1, "thinking_drops": 1}, counts_default
                assert len(seen_calls) == 1, seen_calls
                call_args, call_kw, raw_res = seen_calls[0]
                assert call_args == (), call_args
                assert call_kw == {"max_age_s": 14.0 * 86400.0}, call_kw
                assert raw_res["account_choice_events"] == 1 and raw_res["thinking_dropped_events"] == 1, raw_res

                # 2. Explicit `projects_dir` also delegates cleanly to `fleet.count_session_crossings`
                counts_explicit = bswap_cli._recent_session_crossings(projects_dir=projects_dir, days=30)
                assert counts_explicit == {"account_crossings": 1, "thinking_drops": 1}, counts_explicit
                assert len(seen_calls) == 2
        finally:
            if orig_sess_env is None:
                os.environ.pop("CC_USAGE_WIDGET_SESSIONS_DIR", None)
            else:
                os.environ["CC_USAGE_WIDGET_SESSIONS_DIR"] = orig_sess_env


def test_sessions_and_doctor_pass_exact_owner_slot_to_resume_command() -> None:
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        store = SettingsStore(path=td_p / "settings.json")
        store.load()
        rows = [
            _row(2, "active-2", is_active=True, five_hour_pct=20.0, seven_day_pct=30.0),
            _row(7, "owner-7", is_active=False, five_hour_pct=100.0, seven_day_pct=92.0),
        ]
        src = _FakeAccountSource(rows)
        # Same-org account-shifted latched session: slot=2, owner_slot=2 (same org), owner_account_slot=7!
        latched_sess = SimpleNamespace(
            pid=3030,
            cwd="/tmp/proj-latched",
            name="latched",
            status="idle",
            slot=2,
            pinned=False,
            owner_slot=2,
            owner_account_slot=7,
            org_shifted=False,
            account_shifted=True,
            awaiting_account_choice=False,
            thinking_dropped=False,
            latched_credits=True,
            hit_rate_limit=False,
            session_id="sid-latched-7",
        )
        with _patch_attrs([
            (bswap_cli, "_data_home", lambda: td_p),
            (bswap_cli, "_backup_dir", lambda: td_p),
            (bswap_cli, "_widget_settings_store", lambda: store),
            (bswap_cli, "_ensure_optimal_autoswitch_policy", lambda bdir: False),
            (bswap_cli, "_notify_panel_wake", lambda scopes: None),
            (bswap_cli, "_shim_status", lambda: {"installed": True, "in_path": True}),
            (bswap_cli, "_check_launchagent_status", lambda: ("skipped", "test")),
            (bswap_cli, "_check_runtime_venv_health", lambda: {"checked": False, "version_ok": True, "rumps_appkit_ok": True, "error": ""}),
            (bswap_cli, "_detect_rival_actors", lambda: []),
            (bswap_cli, "_collect_codex_quota_rows", lambda **kw: []),
            (bswap_cli, "_inspect_agy_key_health", lambda: {"configured": False, "source": None, "bad_perms": False, "is_symlink": False, "malformed": False, "path": ""}),
            (bswap_cli, "_read_cached_update_info", lambda: None),
            (bswap_cli, "_worktrees_doctor_view", lambda: None),
            (accounts_mod, "create_account_source", lambda: src),
            (fleet_mod, "account_identities", lambda bdir: {2: ("a2@x", "org-shared"), 7: ("a7@x", "org-shared")}),
            (fleet_mod, "collect", lambda **kw: fleet_mod.FleetSnapshot(sessions=(latched_sess,))),
            (hooks_mod, "claude_code_version", lambda *a, **kw: "2.1.337"),
            (hooks_mod, "hooks_status", lambda **kw: {"installed": False, "events": [], "marks_path": str(td_p / ".compact_marks.jsonl")}),
        ]):
            # 1. `_cmd_sessions` passes `owner_slot=7` to `_resume_command` (no plain `claude --resume`!)
            buf_s = io.StringIO()
            with contextlib.redirect_stdout(buf_s):
                rc_s = bswap_cli._cmd_sessions([])
            assert rc_s == 0
            out_s = _plain(buf_s.getvalue())
            assert "cd /tmp/proj-latched && bswap claude 7 -- --resume sid-latched-7" in out_s, out_s
            assert "&& claude --resume" not in out_s, out_s

            # 2. `_cmd_doctor` prefers `owner_account_slot` (7) over org-level `owner_slot` (2)!
            buf_d = io.StringIO()
            with contextlib.redirect_stdout(buf_d):
                rc_d = bswap_cli._cmd_doctor([])
            assert rc_d == 0
            out_d = _plain(buf_d.getvalue())
            assert "cd /tmp/proj-latched && bswap claude 7 -- --resume sid-latched-7" in out_d, out_d


def test_cmd_dashboard_renders_ownership_section_and_rereads() -> None:
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        out_html = td_p / "dashboard.html"
        store = SettingsStore(path=td_p / "settings.json")
        store.load()
        rows = [_row(7, "secret-alias", is_active=True, five_hour_pct=20.0, seven_day_pct=30.0)]
        sess = SimpleNamespace(
            pid=8080,
            cwd="/Users/secret-user/private-repo",
            name="secret-session",
            status="idle",
            slot=7,
            pinned=False,
            entrypoint="cli",
            owner_slot=7,
            owner_account_slot=7,
            org_shifted=False,
            account_shifted=False,
            awaiting_account_choice=True,
            thinking_dropped=False,
            latched_credits=False,
            hit_rate_limit=False,
            session_id="sid-secret-8080",
        )
        with _patch_attrs([
            (bswap_cli, "_data_home", lambda: td_p),
            (bswap_cli, "_backup_dir", lambda: td_p),
            (bswap_cli, "_widget_settings_store", lambda: store),
            (bswap_cli, "_collect_claude_radar_rows", lambda: (rows, {})),
            (bswap_cli, "_collect_codex_quota_rows", lambda **kw: []),
            (bswap_cli, "_load_antigravity_snapshot", lambda **kw: None),
            (fleet_mod, "collect", lambda **kw: fleet_mod.FleetSnapshot(sessions=(sess,))),
            (
                fleet_mod,
                "count_session_crossings",
                lambda *a, **kw: {
                    "files_scanned": 5,
                    "account_choice_events": 2,
                    "account_choice_sessions": 1,
                    "thinking_dropped_events": 1,
                    "thinking_dropped_sessions": 1,
                },
            ),
        ]):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = bswap_cli._cmd_dashboard(["--no-open", "--path", str(out_html)])
            assert rc == 0, buf.getvalue()
            assert out_html.is_file()
            assert (out_html.stat().st_mode & 0o777) == 0o600
            html = out_html.read_text(encoding="utf-8")
            assert 'id="ownership"' in html, "Expected Session Ownership section in CLI dashboard"
            assert "Session Ownership &amp; Isolation" in html
            assert "Ownership re-reads" in html
            # Strict zero-PII check on ownership section
            assert "/Users/secret-user/private-repo" not in html
            assert "sid-secret-8080" not in html


def test_cmd_dashboard_leaves_out_rereads_when_no_transcript_was_read() -> None:
    # Why: the scanner returns zeros without raising when it read no transcript; a 0 there
    # means not counted. The row is left out (the dashboard's form of unknown), never a 0
    # (wave 4b join: bswap roi and the panel already say unknown for the same case).
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        out_html = td_p / "dashboard.html"
        store = SettingsStore(path=td_p / "settings.json")
        store.load()
        rows = [_row(7, "secret-alias", is_active=True, five_hour_pct=20.0, seven_day_pct=30.0)]
        sess = SimpleNamespace(
            pid=8080,
            cwd="/Users/secret-user/private-repo",
            name="secret-session",
            status="idle",
            slot=7,
            pinned=False,
            entrypoint="cli",
            owner_slot=7,
            owner_account_slot=7,
            org_shifted=False,
            account_shifted=False,
            awaiting_account_choice=True,
            thinking_dropped=False,
            latched_credits=False,
            hit_rate_limit=False,
            session_id="sid-secret-8080",
        )
        with _patch_attrs([
            (bswap_cli, "_data_home", lambda: td_p),
            (bswap_cli, "_backup_dir", lambda: td_p),
            (bswap_cli, "_widget_settings_store", lambda: store),
            (bswap_cli, "_collect_claude_radar_rows", lambda: (rows, {})),
            (bswap_cli, "_collect_codex_quota_rows", lambda **kw: []),
            (bswap_cli, "_load_antigravity_snapshot", lambda **kw: None),
            (fleet_mod, "collect", lambda **kw: fleet_mod.FleetSnapshot(sessions=(sess,))),
            (
                fleet_mod,
                "count_session_crossings",
                lambda *a, **kw: {
                    "files_scanned": 0,
                    "account_choice_events": 0,
                    "account_choice_sessions": 1,
                    "thinking_dropped_events": 0,
                    "thinking_dropped_sessions": 1,
                },
            ),
        ]):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = bswap_cli._cmd_dashboard(["--no-open", "--path", str(out_html)])
            assert rc == 0, buf.getvalue()
            assert out_html.is_file()
            assert (out_html.stat().st_mode & 0o777) == 0o600
            html = out_html.read_text(encoding="utf-8")
            assert 'id="ownership"' in html, "Expected Session Ownership section in CLI dashboard"
            assert "Session Ownership &amp; Isolation" in html
            assert "Ownership re-reads" not in html, "a scan that read nothing must not show a 0"


def main() -> int:
    tests = [
        test_hooks_byte_identical_round_trip_and_idempotency,
        test_hooks_uninstall_preserves_concurrent_user_edits,
        test_hooks_shell_execution_marks_armed_print_mode_and_bounds,
        test_version_gate_for_account_dialog_off,
        test_hooks_stay_silent_on_every_real_scripted_route,
        test_hooks_write_through_a_symlinked_settings_file,
        test_hooks_refuse_an_unparseable_settings_file_untouched,
        test_hooks_keep_a_concurrent_claude_code_write,
        test_hooks_wait_their_turn_behind_another_bswap,
        test_hooks_off_keeps_a_users_empty_event_list,
        test_hooks_version_gate_is_the_accounts_gate,
        test_bswap_hooks_cli_round_trip,
        test_handoff_install_skill_opt_in,
        test_handoff_launches_pinned_successor_from_note,
        test_handoff_does_not_prefer_an_owner_whose_usage_was_not_read,
        test_handoff_latched_session_prints_both_recovery_options,
        test_account_dialog_cli_and_env_export,
        test_doctor_reports_ownership_version_followers_and_hooks,
        test_sessions_badges_grouping_and_unanimous_owner_restore,
        test_roi_counts_crossings_with_zero_false_positives,
        test_sessions_and_doctor_pass_exact_owner_slot_to_resume_command,
        test_cmd_dashboard_renders_ownership_section_and_rereads,
        test_cmd_dashboard_leaves_out_rereads_when_no_transcript_was_read,
    ]
    failed = 0
    for fn in tests:
        try:
            fn()
            print(f"PASS {fn.__name__}")
        except Exception:
            failed += 1
            print(f"FAIL {fn.__name__}")
            traceback.print_exc()
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
