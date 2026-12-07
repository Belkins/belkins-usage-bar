"""Standalone unit tests for Track 2: `bswap setup`, Memory Gate hook, Codex trust inspector & doctor readiness.

Covers:
  1. `hooks.memory_gate_status` / `install_memory_gate` / `uninstall_memory_gate`:
     byte-identical round-trip, idempotency, user-hook & empty-list preservation,
     coexistence + interleaved install/uninstall with compaction hooks, symlink-following,
     unparseable JSON refusal with no backup written, real `/bin/sh` execution of the
     installed command against `tools/agent_memory_gate.py`.
  2. `hooks.codex_gate_status`: strictly read-only inspection of `~/.codex/hooks.json`
     and `~/.codex/config.toml` `[hooks.state]` (never writes trust hashes, zero paths/PII).
  3. `hooks.setup_readiness`: zero-subprocess, zero-PII 7-item checklist + opt-in
     `account_dialog_off` and `account_dialog_supported` from session registry.
  4. `bswap hooks [on|off|status] --with-memory-gate`: CLI round-trip and coexistence.
  5. `bswap setup --dry-run --json`: zero writes, zero ANSI, zero emails/tokens/paths.
  6. `bswap setup --apply --skip-runtime-update`: end-to-end onboarding in isolated temp
     HOME/WIDGET_HOME, idempotency, custom `/handoff` skill preservation, stale credit
     cache cleanup, Codex read-only trust guide, relogin reminders (no emails), live wake.
  7. `bswap setup --with-dialog-off` version gate (`>= 2.1.337`) & caveat + opt-out flags.
  8. `bswap doctor` (`--json` & text) `setup_readiness` + `Run 'bswap setup' to enable N recommended protections` hint.
  9. CLI dispatch, `--help`, shell completions (`zsh`/`bash`/`fish`), TUI `PANEL & TOOLS` entry,
     and isolated subprocess smoke test under bare `python3 -W error`.

Must run standalone without `app.py` or `rumps`::

    CC_USAGE_WIDGET_NO_REVEAL=1 python3 -W error tests/test_track2_setup_cli.py
"""

from __future__ import annotations

import builtins
import contextlib
import fcntl
import io
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path
from types import SimpleNamespace
from typing import Any

os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")
REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from cc_usage_widget import accounts as accounts_mod  # noqa: E402
from cc_usage_widget import bswap_cli  # noqa: E402
from cc_usage_widget import fleet as fleet_mod  # noqa: E402
from cc_usage_widget import hooks as hooks_mod  # noqa: E402
from cc_usage_widget.contracts import VENDOR_CLAUDE, VENDOR_CODEX, AccountRow  # noqa: E402
from cc_usage_widget.state import SettingsStore  # noqa: E402

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
EMAIL_CANARY = "secret.onboard@belkins-private.example"
TOKEN_CANARY = "sk-ant-oat01-SECRET_TOKEN_CANARY_99441"


class _NeedsClaudeSwap(Exception):
    """A test that cannot run without the optional dependency (claude_swap's terminal menu).

    Never swallowed: the runner prints one ``skip`` line per test and the summary counts it,
    so a machine without claude-swap reads as ``11 passed, 1 skipped`` and never as all green.
    """


def _plain(text: str) -> str:
    return ANSI_RE.sub("", text)


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.lstat().st_mode)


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


@contextlib.contextmanager
def _env_patch(overrides: dict[str, str | None]):
    saved = {k: os.environ.get(k) for k in overrides}
    try:
        for k, v in overrides.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        yield
    finally:
        for k, orig in saved.items():
            if orig is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = orig


class _FakeClaudeSource:
    def __init__(self, rows: list[AccountRow], sentinels: dict[int, str] | None = None) -> None:
        self._rows = list(rows)
        self._sentinels = dict(sentinels or {})

    def refresh(self, *, force: bool = False) -> None:
        _ = force

    def rows(self) -> tuple[AccountRow, ...]:
        return tuple(self._rows)

    def active(self) -> AccountRow | None:
        return next((r for r in self._rows if r.is_active), None)

    def sentinels(self) -> dict[int, str]:
        return dict(self._sentinels)


def _claude_row(
    slot: int,
    alias: str,
    *,
    is_active: bool = False,
    switchable: bool = True,
    attention_note: str = "",
) -> AccountRow:
    return AccountRow(
        slot=slot,
        alias=alias,
        email=EMAIL_CANARY,
        is_active=is_active,
        five_hour_pct=15.0,
        seven_day_pct=25.0,
        switchable=switchable,
        attention_note=attention_note,
        plan_type="claude_max_20x",
        vendor=VENDOR_CLAUDE,
    )


def _codex_row(alias: str, *, attention_note: str = "", attention_kind: str = "") -> AccountRow:
    return AccountRow(
        slot=0,
        alias=alias,
        email=EMAIL_CANARY,
        is_active=False,
        five_hour_pct=10.0,
        seven_day_pct=40.0,
        switchable=not bool(attention_note),
        attention_note=attention_note,
        attention_kind=attention_kind,
        plan_type="pro",
        vendor=VENDOR_CODEX,
    )


# ---------------------------------------------------------------------------
# 1. Memory gate hook: byte-identical round-trip, idempotency & execution
# ---------------------------------------------------------------------------


def test_memory_gate_byte_identical_round_trip_idempotency_and_shell_exec() -> None:
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        settings = td_p / "settings.json"
        original_text = (
            '{\n'
            '    "zKey": 42,\n'
            '    "aKey": "preserve-me",\n'
            '    "hooks": {\n'
            '        "PreToolUse": [\n'
            '            {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo user-bash-guard"}]}\n'
            '        ],\n'
            '        "PostToolUse": []\n'
            '    }\n'
            '}\n'
        )
        settings.write_text(original_text, encoding="utf-8")
        before_bytes = settings.read_bytes()

        st0 = hooks_mod.memory_gate_status(settings)
        assert st0["installed"] is False
        assert st0["script_exists"] is True
        assert st0["script_path"].endswith("agent_memory_gate.py")

        st1 = hooks_mod.install_memory_gate(settings)
        assert st1["installed"] is True
        assert st1["script_exists"] is True
        assert st1["changed"] is True

        gate_bak = hooks_mod.backup_memory_gate_path(settings)
        assert gate_bak.is_file()
        assert gate_bak.read_bytes() == before_bytes
        assert _mode(gate_bak) == 0o600

        # Idempotent second install
        after_first = settings.read_bytes()
        st2 = hooks_mod.install_memory_gate(settings)
        assert st2["installed"] is True
        assert st2["changed"] is False
        assert settings.read_bytes() == after_first

        parsed = json.loads(settings.read_text(encoding="utf-8"))
        assert parsed["zKey"] == 42 and parsed["aKey"] == "preserve-me"
        assert parsed["hooks"]["PostToolUse"] == []
        pre_groups = parsed["hooks"]["PreToolUse"]
        assert len(pre_groups) == 2
        assert pre_groups[0]["matcher"] == "Bash"
        assert pre_groups[0]["hooks"][0]["command"] == "echo user-bash-guard"
        gate_group = pre_groups[1]
        assert gate_group["matcher"] == "Agent|Task|Workflow"
        gate_hook = gate_group["hooks"][0]
        assert gate_hook["type"] == "command"
        assert gate_hook["timeout"] == 120
        assert "python3" in gate_hook["command"]
        assert "agent_memory_gate.py" in gate_hook["command"]

        # Execute the installed command via /bin/sh against the real gate script. Exit 0 with no
        # output is also what a command that never starts the script gives, so the room file says
        # the Mac is full (wait bound 0 s): only a gate that really ran prints its note.
        agent_call = '{"hook_event_name":"PreToolUse","tool_name":"Agent","tool_input":{}}'
        full_room = td_p / "room_full.json"
        full_room.write_text(
            json.dumps({"schema": "bswap.room/1", "written_at": time.time(), "machine": "no", "reasons": ["swapping"]}),
            encoding="utf-8",
        )
        gate_env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "AMG_ROOM": str(full_room),
            "AMG_STATE_DIR": str(td_p / "amg_state"),
            "AMG_WAIT_S": "0",
        }
        proc = subprocess.run(
            ["/bin/sh", "-c", gate_hook["command"]], input=agent_call, text=True, capture_output=True,
            env=gate_env, timeout=15,
        )
        assert proc.returncode == 0, proc.stderr
        assert "Agent memory gate: the Mac is still full" in proc.stdout, (proc.stdout, proc.stderr)
        # With no room file the gate lets the call through in silence.
        proc_quiet = subprocess.run(
            ["/bin/sh", "-c", gate_hook["command"]], input=agent_call, text=True, capture_output=True,
            env={**gate_env, "AMG_ROOM": str(td_p / "no_room.json")}, timeout=15,
        )
        assert proc_quiet.returncode == 0 and proc_quiet.stdout == "", (proc_quiet.returncode, proc_quiet.stdout)

        # Uninstall restores exact original bytes
        st3 = hooks_mod.uninstall_memory_gate(settings)
        assert st3["installed"] is False
        assert st3["changed"] is True
        assert st3["restored_exact"] is True
        assert settings.read_bytes() == before_bytes

        # Second uninstall is a no-op
        st4 = hooks_mod.uninstall_memory_gate(settings)
        assert st4["installed"] is False
        assert st4["changed"] is False

        # A missing settings.json is created private: it can hold other people's hook commands.
        fresh = td_p / "fresh" / "settings.json"
        moved_dir = td_p / "moved"
        moved_dir.mkdir()
        moved_script = moved_dir / "agent_memory_gate.py"
        moved_script.write_text("import sys\nsys.exit(3)\n", encoding="utf-8")
        st_fresh = hooks_mod.install_memory_gate(fresh, script_path=moved_script)
        assert st_fresh["installed"] is True
        assert _mode(fresh) == 0o600, oct(_mode(fresh))
        fresh_cmd = json.loads(fresh.read_text(encoding="utf-8"))["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        sh_env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
        # While the script is there the command reaches it (its exit 3 comes back) ...
        ran = subprocess.run(["/bin/sh", "-c", fresh_cmd], input=agent_call, text=True, capture_output=True, env=sh_env, timeout=15)
        assert ran.returncode == 3, (ran.returncode, ran.stderr)
        # ... and once the panel is moved or removed the command fails open: python3 on a missing
        # file exits 2, which Claude Code reads as a block of every Agent/Task/Workflow call.
        moved_script.unlink()
        gone = subprocess.run(["/bin/sh", "-c", fresh_cmd], input=agent_call, text=True, capture_output=True, env=sh_env, timeout=15)
        assert gone.returncode == 0 and gone.stdout == "", (gone.returncode, gone.stdout, gone.stderr)


def test_memory_gate_coexistence_with_compaction_hooks_and_concurrent_edits() -> None:
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        settings = td_p / "settings.json"
        original_text = '{\n    "model": "opus",\n    "custom": [1, 2, 3]\n}\n'
        settings.write_text(original_text, encoding="utf-8")
        before_bytes = settings.read_bytes()

        # Order A: hooks on -> gate on -> gate off -> hooks off
        hooks_mod.install_hooks(settings, widget_home=td_p)
        hooks_mod.install_memory_gate(settings, widget_home=td_p)
        assert hooks_mod.hooks_status(settings, widget_home=td_p)["installed"] is True
        assert hooks_mod.memory_gate_status(settings, widget_home=td_p)["installed"] is True

        st_gate_off = hooks_mod.uninstall_memory_gate(settings, widget_home=td_p)
        assert st_gate_off["installed"] is False
        assert hooks_mod.hooks_status(settings, widget_home=td_p)["installed"] is True

        st_hooks_off = hooks_mod.uninstall_hooks(settings, widget_home=td_p)
        assert st_hooks_off["installed"] is False
        assert st_hooks_off["restored_exact"] is True
        assert settings.read_bytes() == before_bytes

        # Order B: gate on -> hooks on -> hooks off -> gate off
        hooks_mod.install_memory_gate(settings, widget_home=td_p)
        hooks_mod.install_hooks(settings, widget_home=td_p)
        hooks_mod.uninstall_hooks(settings, widget_home=td_p)
        assert hooks_mod.hooks_status(settings, widget_home=td_p)["installed"] is False
        assert hooks_mod.memory_gate_status(settings, widget_home=td_p)["installed"] is True

        st_gate_off2 = hooks_mod.uninstall_memory_gate(settings, widget_home=td_p)
        assert st_gate_off2["installed"] is False
        assert st_gate_off2["restored_exact"] is True
        assert settings.read_bytes() == before_bytes

        # Concurrent user edit while memory gate is installed is preserved on uninstall
        hooks_mod.install_memory_gate(settings, widget_home=td_p)
        cur = json.loads(settings.read_text(encoding="utf-8"))
        cur["userEdited"] = True
        settings.write_text(json.dumps(cur, indent=2) + "\n", encoding="utf-8")

        st_after_edit = hooks_mod.uninstall_memory_gate(settings, widget_home=td_p)
        assert st_after_edit["installed"] is False
        assert st_after_edit["restored_exact"] is False
        final_doc = json.loads(settings.read_text(encoding="utf-8"))
        assert final_doc == {"model": "opus", "custom": [1, 2, 3], "userEdited": True}

        # The user's own hooks survive install and uninstall unchanged: a python3 hook of theirs
        # (it is not the gate), and a hook that shares the gate's group.
        shared = td_p / "shared_settings.json"
        hooks_mod.install_memory_gate(shared, widget_home=td_p)
        gate_entry = json.loads(shared.read_text(encoding="utf-8"))["hooks"]["PreToolUse"][0]["hooks"][0]
        own_py = {"type": "command", "command": "python3 -I ~/x/other_gate.py"}
        user_shared = {"type": "command", "command": "echo shared-user"}
        shared.write_text(
            json.dumps(
                {
                    "hooks": {
                        "PreToolUse": [
                            {"matcher": "Bash", "hooks": [own_py]},
                            {"matcher": "Agent", "hooks": [user_shared, gate_entry]},
                        ]
                    }
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        hooks_mod.uninstall_memory_gate(shared, widget_home=td_p)
        assert json.loads(shared.read_text(encoding="utf-8")) == {
            "hooks": {
                "PreToolUse": [
                    {"matcher": "Bash", "hooks": [own_py]},
                    {"matcher": "Agent", "hooks": [user_shared]},
                ]
            }
        }
        hooks_mod.install_memory_gate(shared, widget_home=td_p)
        again = json.loads(shared.read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
        assert again[0] == {"matcher": "Bash", "hooks": [own_py]}, again
        assert again[1] == {"matcher": "Agent", "hooks": [user_shared]}, again
        assert hooks_mod.memory_gate_status(shared, widget_home=td_p)["installed"] is True

        # Claude Code writes settings.json between bswap's read and its write: that write is kept.
        race = td_p / "race_settings.json"
        race.write_text('{"model": "opus"}\n', encoding="utf-8")
        outside_bytes = b'{"model": "opus", "outsideEdit": true}\n'
        real_read = hooks_mod._read_bytes_or_none
        reads = [0]

        def _racing_read(path: Path) -> bytes | None:
            if Path(path) == race:
                reads[0] += 1
                if reads[0] == 2:
                    race.write_bytes(outside_bytes)
            return real_read(path)

        with _patch_attrs([(hooks_mod, "_read_bytes_or_none", _racing_read)]):
            hooks_mod.install_memory_gate(race, widget_home=td_p)
        raced = json.loads(race.read_text(encoding="utf-8"))
        assert raced.get("outsideEdit") is True, raced
        assert hooks_mod.memory_gate_status(race, widget_home=td_p)["installed"] is True, raced

        # Another bswap holds the edit lock: the install is refused and writes nothing.
        locked = td_p / "locked_settings.json"
        locked.write_text('{"keep": 1}\n', encoding="utf-8")
        lock_fd = os.open(str(locked.with_name(f".{locked.name}.belkins.lock")), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with _patch_attrs([(hooks_mod, "_LOCK_WAIT_S", 0.2)]):
                try:
                    hooks_mod.install_memory_gate(locked, widget_home=td_p)
                    raise AssertionError("install must refuse while another bswap holds the lock")
                except ValueError:
                    pass
        finally:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
            os.close(lock_fd)
        assert locked.read_text(encoding="utf-8") == '{"keep": 1}\n'


def test_memory_gate_symlink_safety_custom_script_quoting_and_corrupt_refusal() -> None:
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        dotfiles = td_p / "dotfiles"
        dotfiles.mkdir()
        real_settings = dotfiles / "settings.json"
        real_settings.write_text('{"theme": "light"}\n', encoding="utf-8")
        before_bytes = real_settings.read_bytes()

        link_settings = td_p / "settings.json"
        link_settings.symlink_to(real_settings)

        # Script path with space and single quote
        tricky_dir = td_p / "my dir's"
        tricky_dir.mkdir()
        tricky_script = tricky_dir / "agent_memory_gate.py"
        tricky_script.write_text(
            "import os, pathlib\npathlib.Path(os.environ['GATE_SENTINEL']).write_text('ran')\n", encoding="utf-8"
        )

        st_on = hooks_mod.install_memory_gate(link_settings, script_path=tricky_script)
        assert st_on["installed"] is True
        assert st_on["script_exists"] is True
        assert st_on["script_path"] == str(tricky_script)
        assert link_settings.is_symlink()
        assert Path(os.path.realpath(link_settings)) == Path(os.path.realpath(real_settings))

        # Status without explicit script_path extracts the installed path accurately
        st_read = hooks_mod.memory_gate_status(link_settings)
        assert st_read["installed"] is True
        assert st_read["script_exists"] is True
        assert st_read["script_path"] == str(tricky_script)

        # The command installed under that path really starts the script when run by /bin/sh.
        tricky_cmd = json.loads(real_settings.read_text(encoding="utf-8"))["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        sentinel = td_p / "sentinel.txt"
        ran = subprocess.run(
            ["/bin/sh", "-c", tricky_cmd],
            input="{}",
            text=True,
            capture_output=True,
            env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "GATE_SENTINEL": str(sentinel)},
            timeout=15,
        )
        assert ran.returncode == 0, ran.stderr
        assert sentinel.is_file() and sentinel.read_text() == "ran", (ran.stdout, ran.stderr)

        # Removing script flips script_exists to False while installed stays True
        tricky_script.unlink()
        st_missing = hooks_mod.memory_gate_status(link_settings)
        assert st_missing["installed"] is True
        assert st_missing["script_exists"] is False

        st_off = hooks_mod.uninstall_memory_gate(link_settings)
        assert st_off["installed"] is False
        assert st_off["restored_exact"] is True
        assert link_settings.is_symlink()
        assert real_settings.read_bytes() == before_bytes

        # Unparseable JSON is refused untouched with no backup written
        bad_settings = td_p / "bad_settings.json"
        bad_raw = b"{not valid json\n"
        bad_settings.write_bytes(bad_raw)
        try:
            hooks_mod.install_memory_gate(bad_settings)
            raise AssertionError("Expected ValueError on corrupt settings.json")
        except ValueError:
            pass
        assert bad_settings.read_bytes() == bad_raw
        assert not hooks_mod.backup_memory_gate_path(bad_settings).exists()
        assert hooks_mod.memory_gate_status(bad_settings)["installed"] is False


# ---------------------------------------------------------------------------
# 2. Codex gate status: strictly read-only guarantee (SPEC-CAPACITY §20)
# ---------------------------------------------------------------------------


def test_codex_gate_status_is_strictly_read_only() -> None:
    with tempfile.TemporaryDirectory() as td:
        home = Path(td)

        # A. Missing ~/.codex -> never creates directory or files
        st0 = hooks_mod.codex_gate_status(home=home)
        assert st0["hooks_configured"] is False
        assert st0["trusted"] is False
        assert str(home) not in st0["note"]
        assert not (home / ".codex").exists()

        # B. ~/.codex/hooks.json with gate configured, NO config.toml -> untrusted, never creates config.toml
        codex_dir = home / ".codex"
        codex_dir.mkdir()
        hooks_json = codex_dir / "hooks.json"
        hooks_json.write_text(
            json.dumps(
                {
                    "hooks": {
                        "PreToolUse": [
                            {
                                "matcher": "Bash",
                                "hooks": [{"type": "command", "command": "echo existing"}],
                            },
                            {
                                "matcher": "Bash|spawn_agent",
                                "hooks": [
                                    {
                                        "type": "command",
                                        "command": "python3 -I ~/.claude/cc-usage-widget/tools/agent_memory_gate.py --codex",
                                        "timeout": 120,
                                    }
                                ],
                            },
                        ]
                    }
                }
            ),
            encoding="utf-8",
        )
        st1 = hooks_mod.codex_gate_status(home=home)
        assert st1["hooks_configured"] is True
        assert st1["trusted"] is False
        assert not (codex_dir / "config.toml").exists()

        # C. Read-only config.toml with only 1 trusted_hash for 2 hooks -> still untrusted, never modified!
        cfg_toml = codex_dir / "config.toml"
        toml_partial = '[hooks.state.existing]\ntrusted_hash = "abc123"\n'
        cfg_toml.write_text(toml_partial, encoding="utf-8")
        os.chmod(cfg_toml, 0o444)
        try:
            st2 = hooks_mod.codex_gate_status(home=home)
            assert st2["hooks_configured"] is True
            assert st2["trusted"] is False
            assert cfg_toml.read_text(encoding="utf-8") == toml_partial

            # D. config.toml with 2 trusted_hash entries -> trusted, never modified!
            os.chmod(cfg_toml, 0o644)
            toml_full = (
                '[hooks.state.existing]\ntrusted_hash = "abc123"\n'
                '[hooks.state.gate]\ntrusted_hash = "def456"\n'
            )
            cfg_toml.write_text(toml_full, encoding="utf-8")
            os.chmod(cfg_toml, 0o444)
            st3 = hooks_mod.codex_gate_status(home=home)
            assert st3["hooks_configured"] is True
            assert st3["trusted"] is True
            assert cfg_toml.read_text(encoding="utf-8") == toml_full
            assert str(home) not in st3["note"]
        finally:
            os.chmod(cfg_toml, 0o644)


# ---------------------------------------------------------------------------
# 3. setup_readiness: zero-PII, zero-subprocess contract
# ---------------------------------------------------------------------------


def test_setup_readiness_zero_subprocess_and_score_contract() -> None:
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        home = td_p / "home"
        wh = td_p / "widget"
        home.mkdir()
        wh.mkdir()

        def _forbid_subprocess(*a: Any, **kw: Any) -> Any:
            raise AssertionError("setup_readiness must NOT spawn subprocesses!")

        with _patch_attrs([(subprocess, "run", _forbid_subprocess), (subprocess, "Popen", _forbid_subprocess)]):
            rd0 = hooks_mod.setup_readiness(home=home, widget_home=wh)
            assert rd0["ready"] is False
            assert rd0["total"] == 6
            assert rd0["score"] == 1  # belkins_fable_guard defaults to True
            assert set(rd0["items"].keys()) == {
                "shim",
                "hooks",
                "memory_gate",
                "handoff_skill",
                "strategy_weekly_first",
                "fable_guard",
                "account_dialog_off",
                "account_dialog_supported",
            }
            # Codex auto-switch replaces the Codex login by itself: opt-in, never counted as missing.
            assert rd0["optional"] == {"codex_autoswitch": False}, rd0["optional"]
            assert rd0["items"]["fable_guard"] is True
            assert rd0["items"]["account_dialog_off"] is False
            assert rd0["items"]["account_dialog_supported"] is False
            assert len(rd0["missing"]) == 5
            assert "codex_autoswitch" not in rd0["missing"]
            # Only weekly-first is the recommended strategy.
            for other in ("consume-first", "best"):
                rd_s = hooks_mod.setup_readiness(home=home, widget_home=wh, strategy=other)
                assert rd_s["items"]["strategy_weekly_first"] is False, other
            assert hooks_mod.setup_readiness(home=home, widget_home=wh, strategy="weekly-first")["items"][
                "strategy_weekly_first"
            ] is True
            assert str(td_p) not in json.dumps(rd0)

            # Session registry version 2.1.337 -> account_dialog_supported=True without subprocess
            sess_dir = home / ".claude" / "sessions"
            sess_dir.mkdir(parents=True)
            (sess_dir / "1001.json").write_text(json.dumps({"pid": 1001, "version": "2.1.337"}), encoding="utf-8")

            # Populate all 6 recommended items
            (wh / "shims").mkdir(parents=True)
            (wh / "shims" / "claude").write_text("#!/bin/bash\n", encoding="utf-8")
            # The shim item wants both shims, as `bswap doctor` and `bswap setup` count them.
            assert hooks_mod.setup_readiness(home=home, widget_home=wh)["items"]["shim"] is False
            (wh / "shims" / "codex").write_text("#!/bin/bash\n", encoding="utf-8")
            assert hooks_mod.setup_readiness(home=home, widget_home=wh)["items"]["shim"] is True
            hooks_mod.install_hooks(home / ".claude" / "settings.json", widget_home=wh)
            hooks_mod.install_memory_gate(home / ".claude" / "settings.json", widget_home=wh)
            skill = home / ".claude" / "skills" / "handoff" / "SKILL.md"
            skill.parent.mkdir(parents=True)
            skill.write_text("# handoff\n", encoding="utf-8")
            bdir = home / ".claude-swap-backup"
            bdir.mkdir()
            (bdir / "settings.json").write_text(
                json.dumps({"autoswitch": {"strategy": "weekly-first"}}), encoding="utf-8"
            )
            # Codex auto-switch OFF does not lower the score ...
            (wh / "settings.json").write_text(
                json.dumps({"belkins_fable_guard": True, "codex_autoswitch_enabled": False, "account_dialog_off": False}),
                encoding="utf-8",
            )
            rd1 = hooks_mod.setup_readiness(home=home, widget_home=wh)
            assert rd1["ready"] is True
            assert rd1["score"] == 6
            assert rd1["total"] == 6
            assert rd1["missing"] == []
            assert rd1["optional"] == {"codex_autoswitch": False}
            assert rd1["items"]["account_dialog_off"] is False
            assert rd1["items"]["account_dialog_supported"] is True

            # ... and ON does not raise it.
            (wh / "settings.json").write_text(
                json.dumps({"belkins_fable_guard": True, "codex_autoswitch_enabled": True}), encoding="utf-8"
            )
            rd2 = hooks_mod.setup_readiness(home=home, widget_home=wh)
            assert (rd2["score"], rd2["total"], rd2["optional"]) == (6, 6, {"codex_autoswitch": True}), rd2


# ---------------------------------------------------------------------------
# 4. bswap hooks --with-memory-gate CLI
# ---------------------------------------------------------------------------


def test_bswap_hooks_cli_with_memory_gate_round_trip() -> None:
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        settings = td_p / "settings.json"
        settings.write_text('{"keep": "yes"}\n', encoding="utf-8")
        before = settings.read_bytes()
        wakes: list[tuple[str, ...]] = []

        with _patch_attrs([
            (bswap_cli, "_data_home", lambda: td_p),
            (bswap_cli, "_notify_panel_wake", lambda scopes, **kw: (wakes.append(tuple(scopes)), True)[1]),
        ]):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = bswap_cli._cmd_hooks(["on", "--with-memory-gate"], settings_path=settings)
            assert rc == 0
            out = _plain(buf.getvalue())
            assert "Installed Belkins Claude Code hooks" in out
            assert "Memory Gate hook" in out

            buf_st = io.StringIO()
            with contextlib.redirect_stdout(buf_st):
                rc_st = bswap_cli._cmd_hooks(["status"], settings_path=settings)
            assert rc_st == 0
            st_out = _plain(buf_st.getvalue())
            assert "Belkins Hooks: INSTALLED" in st_out
            assert "Memory Gate:   INSTALLED" in st_out

            # `hooks off` without `--with-memory-gate` leaves memory gate intact
            buf_off1 = io.StringIO()
            with contextlib.redirect_stdout(buf_off1):
                rc_off1 = bswap_cli._cmd_hooks(["off"], settings_path=settings)
            assert rc_off1 == 0
            assert hooks_mod.hooks_status(settings, widget_home=td_p)["installed"] is False
            assert hooks_mod.memory_gate_status(settings, widget_home=td_p)["installed"] is True

            # Re-install both, then `hooks off --with-memory-gate` restores exact original bytes
            with contextlib.redirect_stdout(io.StringIO()):
                assert bswap_cli._cmd_hooks(["on", "--with-memory-gate"], settings_path=settings) == 0
                assert bswap_cli._cmd_hooks(["off", "--with-memory-gate"], settings_path=settings) == 0
            assert settings.read_bytes() == before
            assert ("settings", "accounts") in wakes


# ---------------------------------------------------------------------------
# 5 & 6. bswap setup --dry-run --json and --apply --skip-runtime-update
# ---------------------------------------------------------------------------


def test_bswap_setup_dry_run_json_zero_writes_zero_pii_and_zero_paths() -> None:
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        home = td_p / "home"
        wh = td_p / "widget"
        bdir = home / ".claude-swap-backup"
        home.mkdir()
        wh.mkdir()
        bdir.mkdir()
        claude_json = home / ".claude.json"
        claude_json.write_text(
            json.dumps({"cachedExtraUsageDisabledReason": "overage_disabled", "secret": TOKEN_CANARY}),
            encoding="utf-8",
        )
        claude_json_before = claude_json.read_bytes()

        store = SettingsStore(path=wh / "settings.json")
        store.load(seed_missing=False)
        store.set("belkins_fable_guard", False)

        fake_src = _FakeClaudeSource(
            [_claude_row(2, "work-seat", is_active=True, switchable=False, attention_note=f"relogin {EMAIL_CANARY}")],
            sentinels={2: f"401 expired ({EMAIL_CANARY})"},
        )
        fake_codex = [_codex_row("codex-alpha", attention_note=f"relogin {EMAIL_CANARY}", attention_kind="warn")]
        wakes: list[tuple[str, ...]] = []

        with _env_patch({"HOME": str(home), "CC_USAGE_WIDGET_HOME": str(wh)}), _patch_attrs([
            (bswap_cli, "_data_home", lambda: wh),
            (bswap_cli, "_backup_dir", lambda: bdir),
            (bswap_cli, "SHIMS_DIR", wh / "shims"),
            (bswap_cli, "_widget_settings_store", lambda: store),
            (bswap_cli, "_notify_panel_wake", lambda scopes, **kw: (wakes.append(tuple(scopes)), True)[1]),
            (bswap_cli, "_collect_codex_quota_rows", lambda **kw: fake_codex),
            (accounts_mod, "create_account_source", lambda: fake_src),
            (hooks_mod, "claude_code_version", lambda *a, **kw: "2.1.337"),
        ]):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = bswap_cli.main(["setup", "--dry-run", "--json", "--skip-runtime-update"])
            assert rc == 0
            raw_out = buf.getvalue()
            assert ANSI_RE.search(raw_out) is None, raw_out
            assert EMAIL_CANARY not in raw_out
            assert TOKEN_CANARY not in raw_out
            assert str(td_p) not in raw_out
            assert str(home) not in raw_out
            assert str(wh) not in raw_out

            data = json.loads(raw_out)
            assert data["mode"] == "dry-run"
            assert data["applied"] is False
            assert data["before"] == data["after"]
            assert data["after"]["ready"] is False
            assert data["after"]["score"] == 0
            assert any(a["id"] == "shim" and a["status"] == "planned" for a in data["actions"])
            assert any(a["id"] == "memory_gate" and a["status"] == "planned" for a in data["actions"])
            assert any(a["id"] == "credit_cache" and a["status"] == "planned" for a in data["actions"])
            assert len(data["relogin_needed"]["claude"]) == 1
            assert data["relogin_needed"]["claude"][0]["slot"] == 2
            assert len(data["relogin_needed"]["codex"]) == 1
            assert data["relogin_needed"]["codex"][0]["alias"] == "codex-alpha"

            cdx_act = next(a for a in data["actions"] if a["id"] == "codex_autoswitch")
            assert cdx_act["status"] == "unchanged", cdx_act
            assert cdx_act["detail"] == "Off (optional: --with-codex-auto turns it on)", cdx_act

            # --json without --dry-run or --apply also changes nothing
            buf_j = io.StringIO()
            with contextlib.redirect_stdout(buf_j):
                rc_j = bswap_cli.main(["setup", "--json", "--skip-runtime-update"])
            assert rc_j == 0
            data_j = json.loads(buf_j.getvalue())
            assert data_j["mode"] == "dry-run" and data_j["applied"] is False, data_j["mode"]
            assert store.get("belkins_fable_guard") is False

            # Zero mutations & zero wake on dry-run
            assert wakes == []
            assert not (wh / "shims").exists()
            assert not (home / ".claude" / "settings.json").exists()
            assert not (home / ".claude" / "skills" / "handoff" / "SKILL.md").exists()
            assert claude_json.read_bytes() == claude_json_before


def test_bswap_setup_apply_end_to_end_idempotency_and_custom_skill_preservation() -> None:
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        home = td_p / "home"
        wh = td_p / "widget"
        bdir = home / ".claude-swap-backup"
        home.mkdir()
        wh.mkdir()
        bdir.mkdir()

        # Pre-seed user hook in ~/.claude/settings.json
        claude_settings = home / ".claude" / "settings.json"
        claude_settings.parent.mkdir(parents=True)
        claude_settings.write_text(
            json.dumps(
                {
                    "hooks": {
                        "PreToolUse": [
                            {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo keep-user"}]}
                        ]
                    }
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )

        # Pre-seed stale credit cache in ~/.claude.json
        claude_json = home / ".claude.json"
        claude_json.write_text(
            json.dumps({"cachedExtraUsageDisabledReason": "extra_usage_disabled", "numStartups": 3}),
            encoding="utf-8",
        )

        # Pre-seed Codex directory with untrusted gate and read-only config.toml
        codex_dir = home / ".codex"
        codex_dir.mkdir()
        codex_cfg = codex_dir / "config.toml"
        codex_cfg.write_text('model = "gpt-5"\n', encoding="utf-8")
        os.chmod(codex_cfg, 0o444)

        store = SettingsStore(path=wh / "settings.json")
        store.load(seed_missing=False)
        store.set("belkins_fable_guard", False)

        fake_src = _FakeClaudeSource([_claude_row(1, "acct-main", is_active=True)])
        wakes: list[tuple[str, ...]] = []

        try:
            with _env_patch({"HOME": str(home), "CC_USAGE_WIDGET_HOME": str(wh)}), _patch_attrs([
                (bswap_cli, "_data_home", lambda: wh),
                (bswap_cli, "_backup_dir", lambda: bdir),
                (bswap_cli, "SHIMS_DIR", wh / "shims"),
                (bswap_cli, "_widget_settings_store", lambda: store),
                (bswap_cli, "_notify_panel_wake", lambda scopes, **kw: (wakes.append(tuple(scopes)), True)[1]),
                (bswap_cli, "_collect_codex_quota_rows", lambda **kw: []),
                (accounts_mod, "create_account_source", lambda: fake_src),
                (hooks_mod, "claude_code_version", lambda *a, **kw: "2.1.337"),
            ]):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = bswap_cli.main(["setup", "--apply", "--skip-runtime-update"])
                assert rc == 0
                txt = _plain(buf.getvalue())
                assert "Readiness (Before → After):" in txt
                assert "6/6" in txt
                assert "Codex Auto-Switch (optional)" in txt
                assert "Codex Memory Gate" in txt
                assert "config.toml" in txt

                # Verify every single artifact configured
                assert (wh / "shims" / "claude").is_file()
                assert (wh / "shims" / "codex").is_file()
                assert hooks_mod.hooks_status(claude_settings, widget_home=wh)["installed"] is True
                assert hooks_mod.memory_gate_status(claude_settings, widget_home=wh)["installed"] is True
                parsed_cs = json.loads(claude_settings.read_text(encoding="utf-8"))
                assert any(
                    h.get("command") == "echo keep-user"
                    for g in parsed_cs["hooks"]["PreToolUse"]
                    for h in g.get("hooks", [])
                )
                assert (home / ".claude" / "skills" / "handoff" / "SKILL.md").is_file()
                assert bswap_cli._read_setup_strategy(bdir) == "weekly-first"
                assert store.get("belkins_fable_guard") is True
                # --apply alone leaves Codex auto-switch as it was (it replaces the Codex login by itself).
                assert store.get("codex_autoswitch_enabled", False) is False
                assert store.get("account_dialog_off") is False  # default OFF!
                assert "cachedExtraUsageDisabledReason" not in json.loads(claude_json.read_text(encoding="utf-8"))
                assert codex_cfg.read_text(encoding="utf-8") == 'model = "gpt-5"\n'
                assert ("accounts", "codex", "settings") in wakes

                # Second run is idempotent
                buf2 = io.StringIO()
                with contextlib.redirect_stdout(buf2):
                    rc2 = bswap_cli.main(["setup", "--apply", "--skip-runtime-update", "--json"])
                assert rc2 == 0
                d2 = json.loads(buf2.getvalue())
                assert d2["before"]["ready"] is True
                assert d2["after"]["ready"] is True
                assert d2["before"]["score"] == 6 and d2["after"]["score"] == 6
                assert all(a["status"] in {"unchanged", "skipped"} for a in d2["actions"]), d2["actions"]

                # Custom user /handoff skill is preserved untouched
                skill_path = home / ".claude" / "skills" / "handoff" / "SKILL.md"
                skill_path.write_text("# My custom handoff skill\n", encoding="utf-8")
                buf3 = io.StringIO()
                with contextlib.redirect_stdout(buf3):
                    rc3 = bswap_cli.main(["setup", "--apply", "--skip-runtime-update", "--json"])
                assert rc3 == 0
                assert skill_path.read_text(encoding="utf-8") == "# My custom handoff skill\n"
                d3 = json.loads(buf3.getvalue())
                sk_act = next(a for a in d3["actions"] if a["id"] == "handoff_skill")
                assert sk_act["status"] == "skipped"
                assert "preserved" in sk_act["detail"].lower()

                # The dry run says so too, before anything is applied.
                buf4 = io.StringIO()
                with contextlib.redirect_stdout(buf4):
                    assert bswap_cli.main(["setup", "--dry-run", "--skip-runtime-update", "--json"]) == 0
                sk_dry = next(a for a in json.loads(buf4.getvalue())["actions"] if a["id"] == "handoff_skill")
                assert sk_dry["status"] == "skipped", sk_dry
        finally:
            os.chmod(codex_cfg, 0o644)


# ---------------------------------------------------------------------------
# 7. --with-dialog-off version gate & opt-out flags
# ---------------------------------------------------------------------------


def test_bswap_setup_dialog_off_version_gate_and_opt_out_flags() -> None:
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        home = td_p / "home"
        wh = td_p / "widget"
        bdir = home / ".claude-swap-backup"
        home.mkdir()
        wh.mkdir()
        bdir.mkdir()
        store = SettingsStore(path=wh / "settings.json")
        store.load(seed_missing=False)
        fake_src = _FakeClaudeSource([_claude_row(1, "acct-1", is_active=True)])

        base_patches = [
            (bswap_cli, "_data_home", lambda: wh),
            (bswap_cli, "_backup_dir", lambda: bdir),
            (bswap_cli, "SHIMS_DIR", wh / "shims"),
            (bswap_cli, "_widget_settings_store", lambda: store),
            (bswap_cli, "_notify_panel_wake", lambda scopes, **kw: True),
            (bswap_cli, "_collect_codex_quota_rows", lambda **kw: []),
            (accounts_mod, "create_account_source", lambda: fake_src),
        ]

        # A. Below 2.1.337 + --with-dialog-off -> refused/skipped, stays False!
        with _env_patch({"HOME": str(home), "CC_USAGE_WIDGET_HOME": str(wh)}), _patch_attrs(
            base_patches + [(hooks_mod, "claude_code_version", lambda *a, **kw: "2.1.336")]
        ):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = bswap_cli.main(
                    [
                        "setup",
                        "--apply",
                        "--skip-runtime-update",
                        "--with-dialog-off",
                        "--no-memory-gate",
                        "--no-codex-auto",
                        "--strategy",
                        "consume-first",
                        "--json",
                    ]
                )
            assert rc == 0
            d = json.loads(buf.getvalue())
            assert store.get("account_dialog_off") is False
            assert store.get("codex_autoswitch_enabled") is False
            assert d["after"]["items"]["memory_gate"] is False
            assert d["after"]["items"]["account_dialog_off"] is False
            assert d["after"]["items"]["account_dialog_supported"] is False
            assert bswap_cli._read_setup_strategy(bdir) == "consume-first"
            dlg_act = next(a for a in d["actions"] if a["id"] == "account_dialog_off")
            assert dlg_act["status"] == "skipped"
            assert "2.1.337" in dlg_act["detail"]

        # B. >= 2.1.337 + --with-dialog-off -> enabled & caveat printed!
        with _env_patch({"HOME": str(home), "CC_USAGE_WIDGET_HOME": str(wh)}), _patch_attrs(
            base_patches + [(hooks_mod, "claude_code_version", lambda *a, **kw: "2.1.337")]
        ):
            buf_txt = io.StringIO()
            with contextlib.redirect_stdout(buf_txt):
                rc2 = bswap_cli.main(["setup", "--apply", "--skip-runtime-update", "--with-dialog-off"])
            assert rc2 == 0
            out_txt = _plain(buf_txt.getvalue())
            assert store.get("account_dialog_off") is True
            assert "shares its history with that account" in out_txt
            assert "does not prevent cross-org thinking drops" in out_txt

            # C. --no-dialog-off disables it again
            with contextlib.redirect_stdout(io.StringIO()):
                rc3 = bswap_cli.main(["setup", "--apply", "--skip-runtime-update", "--no-dialog-off"])
            assert rc3 == 0
            assert store.get("account_dialog_off") is False

            # D. Codex auto-switch changes only with its own flags
            with contextlib.redirect_stdout(io.StringIO()):
                assert bswap_cli.main(["setup", "--apply", "--skip-runtime-update", "--with-codex-auto"]) == 0
            assert store.get("codex_autoswitch_enabled") is True
            with contextlib.redirect_stdout(io.StringIO()):
                assert bswap_cli.main(["setup", "--apply", "--skip-runtime-update"]) == 0
            assert store.get("codex_autoswitch_enabled") is True
            buf_off = io.StringIO()
            with contextlib.redirect_stdout(buf_off):
                assert bswap_cli.main(["setup", "--apply", "--skip-runtime-update", "--no-codex-auto", "--json"]) == 0
            assert store.get("codex_autoswitch_enabled") is False
            cdx_off = next(a for a in json.loads(buf_off.getvalue())["actions"] if a["id"] == "codex_autoswitch")
            assert (cdx_off["status"], cdx_off["detail"]) == ("applied", "Turned off"), cdx_off

            # E. Invalid strategy / unknown option -> exit code 2
            with contextlib.redirect_stderr(io.StringIO()):
                assert bswap_cli.main(["setup", "--strategy", "bogus"]) == 2
                assert bswap_cli.main(["setup", "--unknown-flag"]) == 2


# ---------------------------------------------------------------------------
# 8. bswap doctor readiness line & JSON payload
# ---------------------------------------------------------------------------


def test_bswap_doctor_includes_setup_readiness_and_hint() -> None:
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        home = td_p / "home"
        wh = td_p / "widget"
        bdir = home / ".claude-swap-backup"
        home.mkdir()
        wh.mkdir()
        bdir.mkdir()
        store = SettingsStore(path=wh / "settings.json")
        store.load(seed_missing=False)
        fake_src = _FakeClaudeSource([_claude_row(1, "acct-1", is_active=True)])

        patches = [
            (bswap_cli, "_data_home", lambda: wh),
            (bswap_cli, "_backup_dir", lambda: bdir),
            (bswap_cli, "SHIMS_DIR", wh / "shims"),
            (bswap_cli, "_widget_settings_store", lambda: store),
            (bswap_cli, "_check_launchagent_status", lambda: ("skipped", "test")),
            (bswap_cli, "_check_runtime_venv_health", lambda: {"checked": False, "version_ok": True, "rumps_appkit_ok": True, "error": ""}),
            (bswap_cli, "_detect_rival_actors", lambda: []),
            (bswap_cli, "_collect_codex_quota_rows", lambda **kw: []),
            (bswap_cli, "_inspect_agy_key_health", lambda: {"configured": False, "source": None, "bad_perms": False, "is_symlink": False, "malformed": False, "path": ""}),
            (bswap_cli, "_read_cached_update_info", lambda: None),
            (bswap_cli, "_worktrees_doctor_view", lambda: None),
            (accounts_mod, "create_account_source", lambda: fake_src),
            (fleet_mod, "account_identities", lambda b: {1: ("a@x", "org-1")}),
            (fleet_mod, "collect", lambda **kw: fleet_mod.FleetSnapshot(sessions=())),
            (hooks_mod, "claude_code_version", lambda *a, **kw: "2.1.337"),
        ]

        with _env_patch({"HOME": str(home), "CC_USAGE_WIDGET_HOME": str(wh)}), _patch_attrs(patches):
            buf_j = io.StringIO()
            with contextlib.redirect_stdout(buf_j):
                rc_j = bswap_cli._cmd_doctor(["--json"])
            assert rc_j == 0
            doc_json = json.loads(buf_j.getvalue())
            sr = doc_json["setup_readiness"]
            assert sr["ready"] is False
            assert sr["score"] == 1 and sr["total"] == 6
            assert len(sr["missing"]) == 5
            assert sr["optional"] == {"codex_autoswitch": False}

            buf_t = io.StringIO()
            with contextlib.redirect_stdout(buf_t):
                rc_t = bswap_cli._cmd_doctor([])
            assert rc_t == 0
            doc_txt = _plain(buf_t.getvalue())
            assert "Run 'bswap setup' to enable 5 recommended protections" in doc_txt
            assert "codex_autoswitch" not in doc_txt
            assert "Codex auto-switch: OFF (optional)" in doc_txt

            # After applying setup, doctor reports ready with no missing hint
            with contextlib.redirect_stdout(io.StringIO()):
                assert bswap_cli.main(["setup", "--apply", "--skip-runtime-update"]) == 0
            buf_t2 = io.StringIO()
            with contextlib.redirect_stdout(buf_t2):
                assert bswap_cli._cmd_doctor([]) == 0
            doc_txt2 = _plain(buf_t2.getvalue())
            assert "Setup readiness: 6/6" in doc_txt2
            assert "Run 'bswap setup' to enable" not in doc_txt2
            assert "Codex auto-switch: OFF (optional)" in doc_txt2


# ---------------------------------------------------------------------------
# 9. Help, completions, TUI menu registration & isolated subprocess smoke
# ---------------------------------------------------------------------------


def test_help_completions_tui_and_isolated_subprocess_smoke() -> None:
    buf_h = io.StringIO()
    with contextlib.redirect_stdout(buf_h):
        assert bswap_cli.main(["--help"]) == 0
    help_txt = _plain(buf_h.getvalue())
    assert "bswap setup" in help_txt
    assert "--with-memory-gate" in help_txt

    for shell in ("zsh", "bash", "fish"):
        comp = bswap_cli._render_completions(shell)
        assert "setup" in comp
        assert "--with-memory-gate" in comp
        assert "--with-dialog-off" in comp

    # Bare subprocess end-to-end smoke in completely isolated HOME & CC_USAGE_WIDGET_HOME
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        home = td_p / "home"
        wh = td_p / "widget"
        home.mkdir()
        wh.mkdir()
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(home),
            "CC_USAGE_WIDGET_HOME": str(wh),
            "CC_USAGE_WIDGET_NO_REVEAL": "1",
            "PYTHONPATH": str(REPO_ROOT),
        }
        proc = subprocess.run(
            [
                sys.executable,
                "-W",
                "error",
                "-m",
                "cc_usage_widget.bswap_cli",
                "setup",
                "--apply",
                "--skip-runtime-update",
                "--json",
            ],
            capture_output=True,
            text=True,
            env=env,
            timeout=30,
        )
        assert proc.returncode == 0, f"stderr={proc.stderr!r}\nstdout={proc.stdout!r}"
        assert ANSI_RE.search(proc.stdout) is None
        assert str(td_p) not in proc.stdout
        payload = json.loads(proc.stdout)
        assert payload["applied"] is True
        assert payload["after"]["ready"] is True
        assert payload["after"]["score"] == 6
        assert payload["after"]["optional"] == {"codex_autoswitch": False}
        assert (wh / "shims" / "claude").is_file()
        assert (home / ".claude" / "settings.json").is_file()
        assert (home / ".claude" / "skills" / "handoff" / "SKILL.md").is_file()


def _setup_sandbox(td_p: Path) -> tuple[Path, Path, Path, SettingsStore]:
    home = td_p / "home"
    wh = td_p / "widget"
    bdir = home / ".claude-swap-backup"
    home.mkdir()
    wh.mkdir()
    bdir.mkdir()
    store = SettingsStore(path=wh / "settings.json")
    store.load(seed_missing=False)
    return home, wh, bdir, store


def test_bswap_setup_step_error_exits_1_and_hides_home_paths() -> None:
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        home, wh, bdir, store = _setup_sandbox(td_p)
        fake_src = _FakeClaudeSource([_claude_row(1, "acct-1", is_active=True)])

        def _failing_strategy(b: Path, wanted: str) -> tuple[bool, str]:
            return False, f"[Errno 13] Permission denied: '{b / 'settings.json'}' (home {home})"

        with _env_patch({"HOME": str(home), "CC_USAGE_WIDGET_HOME": str(wh)}), _patch_attrs([
            (bswap_cli, "_data_home", lambda: wh),
            (bswap_cli, "_backup_dir", lambda: bdir),
            (bswap_cli, "SHIMS_DIR", wh / "shims"),
            (bswap_cli, "_widget_settings_store", lambda: store),
            (bswap_cli, "_notify_panel_wake", lambda scopes, **kw: True),
            (bswap_cli, "_collect_codex_quota_rows", lambda **kw: []),
            (bswap_cli, "_apply_setup_strategy", _failing_strategy),
            (accounts_mod, "create_account_source", lambda: fake_src),
            (hooks_mod, "claude_code_version", lambda *a, **kw: "2.1.337"),
        ]):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = bswap_cli.main(["setup", "--apply", "--skip-runtime-update", "--json"])
            raw = buf.getvalue()
            # A failed step is a failed run for scripts that read the exit code.
            assert rc == 1, rc
            act = next(a for a in json.loads(raw)["actions"] if a["id"] == "strategy")
            assert act["status"] == "error", act
            # The error text named the home folder: it never reaches the output.
            assert "Permission denied" in act["detail"] and "<redacted>" in act["detail"], act
            assert str(home) not in raw and str(td_p) not in raw


def test_bswap_setup_interactive_shows_plan_before_asking_and_asks_three_questions() -> None:
    q1 = "Apply 7 recommended setup change(s) now? [Y/n]: "
    q2 = (
        "Also turn on Codex auto-switch? The panel then replaces the Codex login (~/.codex/auth.json) "
        "by itself when a seat fills. [y/N]: "
    )
    q3 = "Also upgrade the account runtime now (uv tool upgrade claude-swap, a network download)? [y/N]: "

    def _run(
        answers: dict[str, bool] | list[str],
        *,
        tty: bool = False,
        args: tuple[str, ...] = (),
        six_on_first: bool = False,
    ) -> dict[str, Any]:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            home, wh, bdir, store = _setup_sandbox(td_p)
            store.set("belkins_fable_guard", False)
            (home / ".claude.json").write_text(
                json.dumps({"cachedExtraUsageDisabledReason": "overage_disabled"}), encoding="utf-8"
            )
            upgrades: list[int] = []
            asked: list[tuple[str, str, bool, bool]] = []
            out = io.StringIO()

            def _note(prompt: str) -> None:
                # What had been printed, and whether anything was written, when this question came.
                asked.append(
                    (
                        prompt,
                        _plain(out.getvalue()),
                        (wh / "shims").exists(),
                        (home / ".claude" / "settings.json").exists(),
                    )
                )

            def _confirm(prompt: str) -> bool:
                _note(prompt)
                assert isinstance(answers, dict)
                return answers[prompt]

            patches = [
                (bswap_cli, "_data_home", lambda: wh),
                (bswap_cli, "_backup_dir", lambda: bdir),
                (bswap_cli, "SHIMS_DIR", wh / "shims"),
                (bswap_cli, "_widget_settings_store", lambda: store),
                (bswap_cli, "_notify_panel_wake", lambda scopes, **kw: True),
                (bswap_cli, "_collect_codex_quota_rows", lambda **kw: []),
                (bswap_cli, "_installed_claude_swap_version", lambda: "1.0.0"),
                (bswap_cli, "_upgrade_runtime_engine", lambda: upgrades.append(1)),
                # The fake old runtime would refuse weekly-first; write it with the stdlib helper.
                (bswap_cli, "_apply_setup_strategy", lambda b, w: (bswap_cli._write_strategy_to_settings(b, w), "")),
                (accounts_mod, "create_account_source", lambda: _FakeClaudeSource([])),
                (hooks_mod, "claude_code_version", lambda *a, **kw: "2.1.337"),
            ]
            if tty:
                assert isinstance(answers, list)
                typed = list(answers)

                def _input(prompt: str = "") -> str:
                    _note(prompt)
                    return typed.pop(0)

                class _Tty(io.StringIO):
                    def isatty(self) -> bool:
                        return True

                out = _Tty()
                patches += [
                    (bswap_cli.sys, "stdin", SimpleNamespace(isatty=lambda: True)),
                    (builtins, "input", _input),
                ]
            with _env_patch({"HOME": str(home), "CC_USAGE_WIDGET_HOME": str(wh)}), _patch_attrs(patches):
                if six_on_first:
                    # Turn the six protections on first, without the runtime upgrade.
                    with contextlib.redirect_stdout(io.StringIO()):
                        assert bswap_cli._cmd_setup(["--apply", "--skip-runtime-update"]) == 0
                    assert upgrades == []
                with contextlib.redirect_stdout(out):
                    rc = bswap_cli._cmd_setup(list(args), confirm=None if tty else _confirm)
            cfg = json.loads((home / ".claude.json").read_text(encoding="utf-8"))
            return {
                "rc": rc,
                "asked": asked,
                "codex": bool(store.get("codex_autoswitch_enabled", False)),
                "fable": bool(store.get("belkins_fable_guard", True)),
                "shims": (wh / "shims" / "claude").is_file(),
                "upgrades": len(upgrades),
                "out": _plain(out.getvalue()),
                "credit_flag_kept": "cachedExtraUsageDisabledReason" in cfg,
                "strategy": bswap_cli._read_setup_strategy(bdir),
                "backup_root_files": sorted(p.name for p in bdir.iterdir()),
            }

    # Yes to the changes, no to both extras.
    r = _run({q1: True, q2: False, q3: False})
    assert r["rc"] == 0, r["out"]
    assert [a[0] for a in r["asked"]] == [q1, q2, q3], [a[0] for a in r["asked"]]
    printed_before_q1, shims_before_q1, settings_before_q1 = r["asked"][0][1:]
    # The plan is on screen before the first question, and nothing has been written yet.
    assert "Planned changes:" in printed_before_q1, printed_before_q1
    assert "CLI shims (claude & codex): Install pinned claude & codex shims" in printed_before_q1
    assert "Fable Guard: Enable belkins_fable_guard = True" in printed_before_q1
    assert "claude-swap runtime: Upgrade claude-swap v1.0.0" in printed_before_q1
    assert not shims_before_q1 and not settings_before_q1
    assert r["shims"] and r["fable"]
    assert r["codex"] is False and r["upgrades"] == 0
    # A yes clears the stale credit flag and writes the strategy: the same reads see the no case below.
    assert r["credit_flag_kept"] is False and r["strategy"] == "weekly-first", r

    # No to the changes: nothing is applied and nothing else is asked.
    r = _run({q1: False})
    assert [a[0] for a in r["asked"]] == [q1]
    assert not r["shims"] and not r["fable"] and r["codex"] is False and r["upgrades"] == 0
    # The stale credit flag stays in .claude.json, and the account runtime's settings get no strategy.
    assert r["credit_flag_kept"] is True, "a no must leave cachedExtraUsageDisabledReason in .claude.json"
    assert r["strategy"] != "weekly-first" and r["backup_root_files"] == [], r["backup_root_files"]

    # --with-codex-auto: the Codex change is not one of the recommended seven and has no question of its own.
    r = _run({q1: True, q3: False}, args=("--with-codex-auto",))
    assert [a[0] for a in r["asked"]] == [q1, q3], [a[0] for a in r["asked"]]
    assert "Codex auto-switch: Turn on" in r["asked"][0][1], r["asked"][0][1]
    assert r["codex"] is True and r["shims"] and r["upgrades"] == 0

    # All six protections already on: no first question, yet Codex and the runtime upgrade are still offered.
    r = _run({q2: False, q3: True}, six_on_first=True)
    assert [a[0] for a in r["asked"]] == [q2, q3], [a[0] for a in r["asked"]]
    assert r["codex"] is False and r["upgrades"] == 1

    # Yes to all three.
    r = _run({q1: True, q2: True, q3: True})
    assert r["codex"] is True and r["upgrades"] == 1 and r["shims"]

    # In a terminal, Enter means yes to the changes and no to each extra.
    r = _run(["", "", ""], tty=True)
    assert [a[0] for a in r["asked"]] == [q1, q2, q3], [a[0] for a in r["asked"]]
    assert "Planned changes:" in r["asked"][0][1]
    assert r["shims"] and r["fable"]
    assert r["codex"] is False, "Enter on the Codex question must mean no"
    assert r["upgrades"] == 0, "Enter on the upgrade question must mean no"


def test_bswap_setup_closing_hint_names_the_command_that_applies_what_it_counts() -> None:
    hint_re = re.compile(r"Run `(bswap setup[^`]*)` to apply (\d+) planned change\(s\)\.")

    def _hint(argv: list[str]) -> tuple[str, int]:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            assert bswap_cli.main(argv) == 0
        found = hint_re.findall(_plain(buf.getvalue()))
        assert len(found) == 1, _plain(buf.getvalue())
        return found[0][0], int(found[0][1])

    for codex_on, flag, wanted in (
        (False, None, "bswap setup --apply"),
        (False, "--with-codex-auto", "bswap setup --apply --with-codex-auto"),
        (True, "--no-codex-auto", "bswap setup --apply --no-codex-auto"),
        # Already as asked: no Codex row is planned, so the plain command applies everything counted.
        (True, "--with-codex-auto", "bswap setup --apply"),
        # The two other rows a plain --apply would not apply as planned: another strategy, the dialog opt-in.
        (False, "--strategy consume-first", "bswap setup --apply --strategy consume-first"),
        (False, "--with-dialog-off", "bswap setup --apply --with-dialog-off"),
    ):
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            home, wh, bdir, store = _setup_sandbox(td_p)
            store.set("codex_autoswitch_enabled", codex_on)
            with _env_patch({"HOME": str(home), "CC_USAGE_WIDGET_HOME": str(wh)}), _patch_attrs([
                (bswap_cli, "_data_home", lambda: wh),
                (bswap_cli, "_backup_dir", lambda: bdir),
                (bswap_cli, "SHIMS_DIR", wh / "shims"),
                (bswap_cli, "_widget_settings_store", lambda: store),
                (bswap_cli, "_notify_panel_wake", lambda scopes, **kw: True),
                (bswap_cli, "_collect_codex_quota_rows", lambda **kw: []),
                (bswap_cli, "_installed_claude_swap_version", lambda: None),
                (bswap_cli, "_apply_setup_strategy", lambda b, w: (bswap_cli._write_strategy_to_settings(b, w), "")),
                (accounts_mod, "create_account_source", lambda: _FakeClaudeSource([])),
                (hooks_mod, "claude_code_version", lambda *a, **kw: "2.1.337"),
            ]):
                flags = flag.split() if flag else []
                argv = ["setup", "--dry-run"] + flags
                planned = [
                    a for a in _json_out(["setup", "--json"] + flags)["actions"]
                    if a["status"] == "planned"
                ]
                cmd, count = _hint(argv)
                assert cmd == wanted, (flag, codex_on, cmd)
                # The count stays the number of planned rows, the Codex row included.
                assert count == len(planned) and count > 0, (count, planned)
                # Running exactly the suggested command leaves nothing of the same request planned and makes the change.
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    assert bswap_cli.main(cmd.split()[1:]) == 0
                left = [a["id"] for a in _json_out(["setup", "--json"] + flags)["actions"] if a["status"] == "planned"]
                assert left == [], (cmd, left)
                want_codex = codex_on if flag is None else flag == "--with-codex-auto"
                assert bool(store.get("codex_autoswitch_enabled", False)) is want_codex, cmd


def test_bswap_setup_closing_hint_keeps_every_flag_that_changes_a_plain_apply() -> None:
    """Why: a plain `bswap setup --apply` sets weekly-first, installs the memory gate and upgrades the runtime.
    A hint that drops this run's own flag names a command that undoes the choice, in rows it never counted."""
    hint_re = re.compile(r"Run `(bswap setup[^`]*)` to apply (\d+) planned change\(s\)\.")

    def _case(flags: list[str], *, strategy_before: str | None = None, runtime: str | None = None) -> dict[str, Any]:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            home, wh, bdir, store = _setup_sandbox(td_p)
            if strategy_before:
                bswap_cli._write_strategy_to_settings(bdir, strategy_before)
            installed = [runtime]
            upgrades: list[int] = []

            def _upgrade() -> None:
                upgrades.append(1)
                installed[0] = "99.0.0"

            with _env_patch({"HOME": str(home), "CC_USAGE_WIDGET_HOME": str(wh)}), _patch_attrs([
                (bswap_cli, "_data_home", lambda: wh),
                (bswap_cli, "_backup_dir", lambda: bdir),
                (bswap_cli, "SHIMS_DIR", wh / "shims"),
                (bswap_cli, "_widget_settings_store", lambda: store),
                (bswap_cli, "_notify_panel_wake", lambda scopes, **kw: True),
                (bswap_cli, "_collect_codex_quota_rows", lambda **kw: []),
                (bswap_cli, "_installed_claude_swap_version", lambda: installed[0]),
                (bswap_cli, "_upgrade_runtime_engine", _upgrade),
                (bswap_cli, "_apply_setup_strategy", lambda b, w: (bswap_cli._write_strategy_to_settings(b, w), "")),
                (accounts_mod, "create_account_source", lambda: _FakeClaudeSource([])),
                (hooks_mod, "claude_code_version", lambda *a, **kw: "2.1.337"),
            ]):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    assert bswap_cli.main(["setup", "--dry-run"] + flags) == 0
                found = hint_re.findall(_plain(buf.getvalue()))
                assert len(found) == 1, _plain(buf.getvalue())
                cmd, count = found[0][0], int(found[0][1])
                planned = [a["id"] for a in _json_out(["setup", "--json"] + flags)["actions"] if a["status"] == "planned"]
                assert count == len(planned) and count > 0, (count, planned)
                assert upgrades == [], "neither the dry run nor --json upgrades"
                with contextlib.redirect_stdout(io.StringIO()):
                    assert bswap_cli.main(cmd.split()[1:]) == 0
                after = {a["id"]: a["status"] for a in _json_out(["setup", "--json"] + flags)["actions"]}
                plain = {a["id"]: a["status"] for a in _json_out(["setup", "--json"])["actions"]}
                return {
                    "cmd": cmd,
                    "left": [k for k, v in after.items() if v == "planned"],
                    "strategy": bswap_cli._read_setup_strategy(bdir),
                    "memory_gate_of_a_plain_run": plain["memory_gate"],
                    "upgrades": len(upgrades),
                }

    # The strategy is already the one asked for: its row is not planned, yet a plain --apply would set weekly-first.
    r = _case(["--strategy", "consume-first"], strategy_before="consume-first")
    assert r["cmd"] == "bswap setup --apply --strategy consume-first", r
    assert r["left"] == [] and r["strategy"] == "consume-first", r

    # --no-memory-gate: the command must not install the gate this run left out.
    r = _case(["--no-memory-gate"])
    assert r["cmd"] == "bswap setup --apply --no-memory-gate", r
    assert r["left"] == [] and r["memory_gate_of_a_plain_run"] == "planned", r

    # --skip-runtime-update with an old runtime: the command must not download an upgrade.
    r = _case(["--skip-runtime-update"], runtime="1.0.0")
    assert r["cmd"] == "bswap setup --apply --skip-runtime-update", r
    assert r["left"] == [] and r["upgrades"] == 0, r

    # The control: the same old runtime without the flag is upgraded by the plain command, and counted.
    r = _case([], runtime="1.0.0")
    assert r["cmd"] == "bswap setup --apply", r
    assert r["left"] == [] and r["upgrades"] == 1, r


def _json_out(argv: list[str]) -> dict[str, Any]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        assert bswap_cli.main(argv) == 0
    return json.loads(buf.getvalue())


def test_tui_setup_screen_counts_six_and_shows_codex_auto_as_optional() -> None:
    try:
        from claude_swap.tui import dashboard as cswap_dash  # type: ignore[import-not-found]
        from claude_swap.tui.app import CswapApp  # type: ignore[import-not-found]
    except Exception:
        raise _NeedsClaudeSwap("claude_swap's terminal menu is not installed") from None

    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        home = td_p / "home"
        wh = td_p / "widget"
        home.mkdir()
        wh.mkdir()
        with _env_patch({"HOME": str(home), "CC_USAGE_WIDGET_HOME": str(wh)}), _patch_attrs([
            (bswap_cli, "_data_home", lambda: wh),
            (bswap_cli, "SHIMS_DIR", wh / "shims"),
            (bswap_cli, "_backup_dir", lambda: home / ".claude-swap-backup"),
        ]):
            app = bswap_cli._build_belkins_tui_app(SimpleNamespace(), start="dashboard", detected="dark")
            pushed: list[Any] = []
            orig_push = CswapApp.push_screen
            try:
                CswapApp.push_screen = lambda self, scr, *a, **kw: pushed.append(scr)  # type: ignore[method-assign]
                app.push_screen(cswap_dash.DashboardScreen())
            finally:
                CswapApp.push_screen = orig_push  # type: ignore[method-assign]
            dash_scr = pushed[0]
            root_ids = [aid for _lbl, aid in dash_scr._root_entries()]
            assert "belkins-setup" in root_ids
            setup_entries = dash_scr._setup_entries()
            assert any(aid == "setup-run-apply" for _l, aid in setup_entries)
            labels = [lbl for lbl, _aid in setup_entries]
            assert labels[0] == "Setup Readiness: 1/6 recommended protections active", labels[0]
            assert any("OFF" in lbl and "Codex Auto-Switch (optional)" in lbl for lbl in labels), labels


def main() -> int:
    tests = [
        test_memory_gate_byte_identical_round_trip_idempotency_and_shell_exec,
        test_memory_gate_coexistence_with_compaction_hooks_and_concurrent_edits,
        test_memory_gate_symlink_safety_custom_script_quoting_and_corrupt_refusal,
        test_codex_gate_status_is_strictly_read_only,
        test_setup_readiness_zero_subprocess_and_score_contract,
        test_bswap_hooks_cli_with_memory_gate_round_trip,
        test_bswap_setup_dry_run_json_zero_writes_zero_pii_and_zero_paths,
        test_bswap_setup_apply_end_to_end_idempotency_and_custom_skill_preservation,
        test_bswap_setup_dialog_off_version_gate_and_opt_out_flags,
        test_bswap_doctor_includes_setup_readiness_and_hint,
        test_help_completions_tui_and_isolated_subprocess_smoke,
        test_bswap_setup_step_error_exits_1_and_hides_home_paths,
        test_bswap_setup_interactive_shows_plan_before_asking_and_asks_three_questions,
        test_bswap_setup_closing_hint_names_the_command_that_applies_what_it_counts,
        test_bswap_setup_closing_hint_keeps_every_flag_that_changes_a_plain_apply,
        test_tui_setup_screen_counts_six_and_shows_codex_auto_as_optional,
    ]
    failures: list[str] = []
    skipped: list[str] = []
    for fn in tests:
        name = fn.__name__
        try:
            fn()
        except _NeedsClaudeSwap as exc:
            skipped.append(name)
            print(f"skip  {name}: {exc}")
        except Exception:
            failures.append(name)
            print(f"FAIL  {name}")
            print(traceback.format_exc().rstrip())
        else:
            print(f"pass  {name}")
    total = len(tests)
    passed = total - len(failures) - len(skipped)
    tail = f", {len(skipped)} skipped" if skipped else ""
    print(f"\n{passed} passed, {len(failures)} failed{tail}, out of {total}")
    if skipped:
        print("skipped (claude_swap not installed): " + ", ".join(skipped))
    if failures:
        print("failed: " + ", ".join(failures))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
