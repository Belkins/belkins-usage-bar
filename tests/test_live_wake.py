"""Tests for live CLI->widget wake signaling, anti-clobber state, atomic restores, and notify fixes.

Run directly or with pytest::

    CC_USAGE_WIDGET_NO_REVEAL=1 ~/.local/share/uv/tools/claude-swap/bin/python tests/test_live_wake.py
"""

from __future__ import annotations

import fcntl
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path
from typing import Any

os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cc_usage_widget import __main__ as main_mod  # noqa: E402
from cc_usage_widget import belkins_game  # noqa: E402
from cc_usage_widget import contracts  # noqa: E402
from cc_usage_widget import notify as notify_mod  # noqa: E402
from cc_usage_widget import state as state_mod  # noqa: E402
from cc_usage_widget import statebackup  # noqa: E402
from cc_usage_widget import wake as wake_mod  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]


def _age(path: Path, seconds: float) -> None:
    past = time.time() - seconds
    os.utime(path, (past, past))


# ---------------------------------------------------------------------------
# 1. wake.py: flock safety, 0600 zero-PII file, <200ms SIGUSR1 delivery
# ---------------------------------------------------------------------------


def test_notify_widget_wake_missing_lockfile_returns_false_and_writes_0600() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        sent = wake_mod.notify_widget_wake(
            ["Settings", "codex", "SECRET_EMAIL_DO_NOT_STORE@example.com"],
            widget_home=home,
        )
        assert sent is False
        wpath = wake_mod.wake_file_path(home)
        assert wpath.is_file()
        assert stat.S_IMODE(wpath.stat().st_mode) == 0o600
        raw_text = wpath.read_text(encoding="utf-8")
        assert "SECRET_EMAIL_DO_NOT_STORE" not in raw_text
        data = json.loads(raw_text)
        assert set(data.keys()) == {"seq", "ts", "scopes"}
        assert data["scopes"] == ["codex", "settings"]
        assert isinstance(data["seq"], int) and data["seq"] > 0


def test_notify_widget_wake_stale_unlocked_lockfile_never_signals() -> None:
    """A stale unlocked widget.lock pointing at a live PID MUST NOT receive SIGUSR1."""
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        hit_file = home / "sigusr1_hit"
        ready_file = home / "child_ready"
        script = (
            "import pathlib, signal, time\n"
            f"hit = pathlib.Path({str(hit_file)!r})\n"
            f"ready = pathlib.Path({str(ready_file)!r})\n"
            "signal.signal(signal.SIGUSR1, lambda *_: hit.write_text('HIT'))\n"
            "ready.write_text('OK')\n"
            "time.sleep(10)\n"
        )
        child = subprocess.Popen([sys.executable, "-c", script])
        try:
            deadline = time.monotonic() + 5.0
            while not ready_file.exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            assert ready_file.exists(), "helper child did not start"

            # Write child's PID to widget.lock WITHOUT holding flock.
            lock_path = home / "widget.lock"
            lock_path.write_text(f"{child.pid}\n", encoding="utf-8")

            sent = wake_mod.notify_widget_wake(
                ["accounts"],
                widget_home=home,
                verify_cmdline=False,
            )
            assert sent is False
            time.sleep(0.1)
            assert not hit_file.exists(), "stale unlocked lockfile triggered SIGUSR1!"
        finally:
            child.terminate()
            child.wait(timeout=5)


def test_live_flock_held_wake_delivers_sigusr1_under_200ms() -> None:
    """End-to-end cross-process flock + SIGUSR1 + WakeSignalListener delivery < 200ms."""
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        lock_path = home / "widget.lock"
        fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
        os.write(fd, f"{os.getpid()}\n".encode("utf-8"))
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

        received: list[tuple[float, tuple[str, ...]]] = []
        woke = threading.Event()

        def _on_wake(scopes: tuple[str, ...]) -> None:
            received.append((time.time(), scopes))
            woke.set()

        prev_handler = signal.getsignal(signal.SIGUSR1)
        listener = wake_mod.WakeSignalListener(_on_wake, widget_home=home)
        try:
            assert listener.start() is True
            assert listener.running is True

            # Trigger notify_widget_wake from a separate child process so
            # pid != os.getpid() and real cross-process flock + SIGUSR1 run.
            sender_code = (
                "import sys, time\n"
                f"sys.path.insert(0, {str(REPO_ROOT)!r})\n"
                "from pathlib import Path\n"
                "from cc_usage_widget.wake import notify_widget_wake\n"
                "t0 = time.time()\n"
                f"ok = notify_widget_wake(['settings', 'codex'], widget_home=Path({str(home)!r}), verify_cmdline=True)\n"
                "print(f'{ok}|{t0:.6f}', flush=True)\n"
            )
            proc = subprocess.run(
                [sys.executable, "-c", sender_code],
                check=True,
                capture_output=True,
                text=True,
                timeout=10,
            )
            ok_str, t0_str = proc.stdout.strip().split("|")
            assert ok_str == "True", f"expected True from notify_widget_wake, got {proc.stdout!r}"
            t0 = float(t0_str)

            assert woke.wait(timeout=2.0), "WakeSignalListener did not fire on SIGUSR1"
            wake_ts, scopes = received[0]
            latency_ms = (wake_ts - t0) * 1000.0
            assert latency_ms < 200.0, f"wake latency too high: {latency_ms:.1f}ms"
            assert scopes == ("codex", "settings"), scopes

            # Verify .widget_wake.json permissions & zero PII.
            wpath = wake_mod.wake_file_path(home)
            assert stat.S_IMODE(wpath.stat().st_mode) == 0o600
            payload = json.loads(wpath.read_text(encoding="utf-8"))
            assert set(payload.keys()) == {"seq", "ts", "scopes"}
        finally:
            listener.stop()
            assert listener.running is False
            assert signal.getsignal(signal.SIGUSR1) == prev_handler
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)


def test_wake_listener_defaults_to_all_when_file_absent_and_read_rejects_symlink() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        received: list[tuple[str, ...]] = []
        woke = threading.Event()

        def _on_wake(scopes: tuple[str, ...]) -> None:
            received.append(scopes)
            woke.set()

        with wake_mod.WakeSignalListener(_on_wake, widget_home=home) as listener:
            assert listener.running
            os.kill(os.getpid(), signal.SIGUSR1)
            assert woke.wait(timeout=1.0)
            assert received == [("all",)]

        # Symlinked .widget_wake.json must be refused by read_wake_scopes.
        real = home / "real.json"
        real.write_text(json.dumps({"seq": 9999999999999, "ts": 1.0, "scopes": ["game"]}), encoding="utf-8")
        link = wake_mod.wake_file_path(home)
        link.symlink_to(real)
        seq, scopes = wake_mod.read_wake_scopes(widget_home=home, last_seq=0)
        assert seq == 0 and scopes == ()


def test_main_start_wake_listener_duck_types_trigger_or_refresh() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        seen_trigger: list[tuple[str, ...]] = []
        evt1 = threading.Event()

        class _AppWithTrigger:
            def trigger_external_wake(self, scopes: tuple[str, ...]) -> None:
                seen_trigger.append(scopes)
                evt1.set()

        wake_mod.notify_widget_wake(["antigravity"], widget_home=home)
        listener = main_mod._start_wake_listener(_AppWithTrigger(), widget_home=home)
        assert listener is not None
        try:
            os.kill(os.getpid(), signal.SIGUSR1)
            assert evt1.wait(timeout=1.0)
            assert seen_trigger == [("antigravity",)]
        finally:
            listener.stop()

        seen_refresh: list[bool] = []
        evt2 = threading.Event()

        class _LegacyApp:
            def refresh(self) -> None:
                seen_refresh.append(True)
                evt2.set()

        listener2 = main_mod._start_wake_listener(_LegacyApp(), widget_home=home)
        assert listener2 is not None
        try:
            os.kill(os.getpid(), signal.SIGUSR1)
            assert evt2.wait(timeout=1.0)
            assert seen_refresh == [True]
        finally:
            listener2.stop()


def test_acquire_single_instance_lock_enforces_0600() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        lock_file = Path(tmp) / "widget.lock"
        # Pre-seed loose 0o644 lockfile to verify self-heal to 0o600.
        lock_file.write_text("999999\n", encoding="utf-8")
        os.chmod(lock_file, 0o644)

        orig_path = main_mod.LOCK_PATH
        orig_handle = main_mod._lock_handle
        main_mod.LOCK_PATH = lock_file
        main_mod._lock_handle = None
        try:
            acquired, detail = main_mod.acquire_single_instance_lock()
            assert acquired is True, detail
            assert stat.S_IMODE(lock_file.stat().st_mode) == 0o600
        finally:
            if main_mod._lock_handle is not None:
                main_mod._lock_handle.close()
            main_mod._lock_handle = orig_handle
            main_mod.LOCK_PATH = orig_path


# ---------------------------------------------------------------------------
# 2. state.py: SettingsStore.reload_if_changed() + 0644 -> 0600 self-heal
# ---------------------------------------------------------------------------


def test_settings_store_reload_if_changed_and_self_heals_0644_to_0600() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "settings.json"
        path.write_text(json.dumps({"ui_interval_seconds": 60, "belkins_fable_guard": True}), encoding="utf-8")
        os.chmod(path, 0o644)
        assert stat.S_IMODE(path.stat().st_mode) == 0o644

        store = state_mod.SettingsStore(path)
        loaded = store.load()
        assert loaded["belkins_fable_guard"] is True
        assert store.reload_if_changed() is None

        # Simulate external CLI write via atomic replace (changes inode/mtime/size).
        tmp_ext = Path(tmp) / ".settings.ext.tmp"
        tmp_ext.write_text(
            json.dumps(
                {
                    "ui_interval_seconds": 90,
                    "belkins_fable_guard": False,
                    "future_unknown_key": "keep-me",
                }
            ),
            encoding="utf-8",
        )
        os.chmod(tmp_ext, 0o644)
        os.replace(tmp_ext, path)

        reloaded = store.reload_if_changed()
        assert reloaded is not None
        assert reloaded["belkins_fable_guard"] is False
        assert reloaded["ui_interval_seconds"] == 90
        assert store.get("future_unknown_key") == "keep-me"
        assert store.reload_if_changed() is None

        # Corrupt JSON externally must NOT wipe valid in-memory values.
        tmp_bad = Path(tmp) / ".settings.bad.tmp"
        tmp_bad.write_text("{broken json", encoding="utf-8")
        os.replace(tmp_bad, path)
        assert store.reload_if_changed() is None
        assert store.get("ui_interval_seconds") == 90

        # Next save clamps mode from 0o644 -> 0o600 automatically.
        os.chmod(path, 0o644)
        assert store.set("ui_interval_seconds", 120) is True
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert store.reload_if_changed() is None


# ---------------------------------------------------------------------------
# 3. belkins_game.py: WIDGET_HOME, stat-keyed reload, 0600 mkstemp write
# ---------------------------------------------------------------------------


def test_belkins_game_respects_widget_home_reloads_externally_and_writes_0600() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        custom_home = Path(tmp) / "custom-widget-home"
        orig_widget_home = contracts.WIDGET_HOME
        orig_env = os.environ.pop("BELKINS_SHOP_PATH", None)
        contracts.WIDGET_HOME = custom_home
        try:
            expected_path = custom_home / "belkins_shop.json"
            assert belkins_game._shop_save_path() == expected_path

            # Initial load (missing file) returns defaults.
            st0 = belkins_game.load_game_save()
            assert st0["bonus_coins"] == 0

            # Save via save_game_state -> 0600, no stray .tmp files.
            st0["bonus_coins"] = 250
            st0["owned"] = {"deal_shades"}
            st0["equipped"] = {"deal_shades"}
            assert belkins_game.save_game_state(st0) is True
            assert expected_path.is_file()
            assert stat.S_IMODE(expected_path.stat().st_mode) == 0o600
            leftover_tmps = [p.name for p in custom_home.iterdir() if ".tmp" in p.name]
            assert leftover_tmps == [], leftover_tmps

            # Populate companion cache on a synthetic snapshot, then externally
            # replace belkins_shop.json and confirm companion state refreshes too.
            snap = object()
            comp0 = belkins_game.companion_from_snapshot(snap)
            assert comp0.equipped_items == ("deal_shades",)

            # External CLI write is picked up immediately by load_game_save().
            ext_tmp = custom_home / ".ext_shop.tmp"
            ext_tmp.write_text(
                json.dumps(
                    {
                        "owned": ["deal_shades", "shiny_core"],
                        "equipped": ["deal_shades", "shiny_core"],
                        "bonus_coins": 777,
                        "boss_tier": 3,
                    }
                ),
                encoding="utf-8",
            )
            os.chmod(ext_tmp, 0o600)
            os.replace(ext_tmp, expected_path)

            st1 = belkins_game.load_game_save()
            assert st1["bonus_coins"] == 777
            assert st1["boss_tier"] == 3
            assert st1["owned"] == {"deal_shades", "shiny_core"}
            comp1 = belkins_game.companion_from_snapshot(snap)
            assert comp1.equipped_items == ("deal_shades", "shiny_core")
        finally:
            contracts.WIDGET_HOME = orig_widget_home
            if orig_env is not None:
                os.environ["BELKINS_SHOP_PATH"] = orig_env


# ---------------------------------------------------------------------------
# 4. statebackup.py: atomic 0600 restore_backup
# ---------------------------------------------------------------------------


def test_statebackup_restore_backup_writes_atomically_at_0600() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp) / "home"
        home.mkdir()
        (home / "rollups.json").write_text('{"days": {"2026-11-30": 1}}', encoding="utf-8")
        os.chmod(home / "rollups.json", 0o644)
        (home / "scan_state.json").write_text('{"offset": 42}', encoding="utf-8")

        backup = statebackup.create_backup(home, name="backup-state-20261130-120000")
        assert backup is not None
        # Deliberately loosen backup copy permissions and plant a symlink to ensure
        # restore_backup restores regular files at 0o600 and ignores symlinks.
        os.chmod(backup / "rollups.json", 0o644)
        outside = Path(tmp) / "outside.json"
        outside.write_text('{"evil": true}', encoding="utf-8")
        (backup / "evil_link.json").symlink_to(outside)

        # Mutate live files so we can verify atomic replacement by inode + content.
        (home / "rollups.json").write_text('{"days": {}}', encoding="utf-8")
        old_ino = (home / "rollups.json").stat().st_ino

        restored = statebackup.restore_backup(backup, home)
        assert set(restored) == {"rollups.json", "scan_state.json"}
        assert not (home / "evil_link.json").exists()
        assert json.loads((home / "rollups.json").read_text(encoding="utf-8")) == {
            "days": {"2026-11-30": 1}
        }
        assert stat.S_IMODE((home / "rollups.json").stat().st_mode) == 0o600
        assert stat.S_IMODE((home / "scan_state.json").stat().st_mode) == 0o600
        assert (home / "rollups.json").stat().st_ino != old_ino, "expected atomic replace (new inode)"
        leftover_tmps = [p.name for p in home.iterdir() if p.name.endswith(".tmp")]
        assert leftover_tmps == [], leftover_tmps


# ---------------------------------------------------------------------------
# 5. notify.py: Unicode osascript argv, APP_TITLE == APP_BRAND, symlink block
# ---------------------------------------------------------------------------


def test_notify_osascript_handles_unicode_and_brand_and_rejects_symlink() -> None:
    assert notify_mod.APP_TITLE == contracts.APP_BRAND == "Belkins Usage Panel"

    # Empty snapshot status reply uses APP_BRAND, never legacy "Usage Bar".
    notifier = notify_mod.Notifier()
    reply = notifier._format_status_reply(object())
    assert contracts.APP_BRAND in reply
    assert "Usage Bar" not in reply

    # Capture argv built by MacSender._try_osascript for Unicode + quotes + backslashes.
    captured: list[list[str]] = []
    sender = notify_mod.MacSender(
        notifier=lambda *_a: (_ for _ in ()).throw(RuntimeError("no rumps")),
        runner=lambda argv: captured.append(list(argv)),
    )
    ev_with_sub = notify_mod.Event(
        key="test:unicode",
        kind="threshold",
        severity="warn",
        title=f'{notify_mod.APP_TITLE} · Claude "alpha"',
        subtitle="⚠ 5h 95% … ↺ resets 18:00",
        message='⚡ Auto-switch ready · path C:\\tmp\\"quoted"',
    )
    assert sender.send(ev_with_sub) is True
    assert len(captured) == 1
    argv3 = captured[0]
    assert argv3[0] == "osascript"
    assert "--" in argv3
    sep = argv3.index("--")
    assert argv3[sep + 1 :] == [ev_with_sub.message, ev_with_sub.title, ev_with_sub.subtitle]
    assert "subtitle (item 3 of argv)" in " ".join(argv3[:sep])

    # Event with empty subtitle omits the subtitle clause.
    ev_no_sub = notify_mod.Event(
        key="test:nosub",
        kind="back",
        severity="info",
        title=notify_mod.APP_TITLE,
        subtitle="",
        message="⚡ Back online · ready…",
    )
    assert sender.send(ev_no_sub) is True
    argv2 = captured[1]
    sep2 = argv2.index("--")
    assert argv2[sep2 + 1 :] == [ev_no_sub.message, ev_no_sub.title]
    assert "item 3" not in " ".join(argv2[:sep2])

    # On macOS, verify both generated scripts actually compile with osacompile
    # (catches any AppleScript syntax error such as -2741 on Unicode/quotes).
    if sys.platform == "darwin" and shutil.which("osacompile"):
        with tempfile.TemporaryDirectory() as tmp:
            for idx, argv in enumerate((argv3, argv2)):
                sep_i = argv.index("--")
                script_flags = argv[1:sep_i]
                out_scpt = Path(tmp) / f"notif_{idx}.scpt"
                res = subprocess.run(
                    ["osacompile", "-o", str(out_scpt), *script_flags],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                assert res.returncode == 0, f"osacompile failed: {res.stderr}"

    # Verify load_telegram_credentials rejects symlinked notify.json.
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        real_cred = root / "real_notify.json"
        real_cred.write_text(
            json.dumps({"telegram": {"token": "123:SYNTHETIC_TOKEN", "chat_id": "999"}}),
            encoding="utf-8",
        )
        os.chmod(real_cred, 0o600)
        link_cred = root / "notify.json"
        link_cred.symlink_to(real_cred)
        creds, reason = notify_mod.load_telegram_credentials(link_cred)
        assert creds is None, "symlinked notify.json must be refused"
        assert "symlink" in reason.lower(), reason


# ---------------------------------------------------------------------------
# 6. __main__._TMP_ORPHAN_RE: sweeps new dot-prefixed temp files & relogin cmd
# ---------------------------------------------------------------------------


def test_tmp_orphan_re_sweeps_update_shop_wake_and_relogin_command() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        aged_orphans = [
            ".update_check.a1b2c3.tmp.json",
            ".update_check.z9.tmp",
            ".belkins_shop.json.x1y2.tmp",
            ".belkins_shop.x1y2.tmp",
            "belkins_shop.tmp",
            ".widget_wake.json.q7w8.tmp",
            ".widget_wake.q7w8.tmp",
            "belkins_claude_relogin.command",
        ]
        real_files = [
            "update_check.json",
            "belkins_shop.json",
            ".widget_wake.json",
            "settings.json",
            "notify.json",
            "gemini_api_key.json",
            "widget.lock",
        ]
        for name in aged_orphans + real_files:
            (home / name).write_text("{}", encoding="utf-8")
            _age(home / name, 2 * 86_400)

        for name in aged_orphans:
            assert main_mod._TMP_ORPHAN_RE.match(name), f"should match orphan: {name}"
        for name in real_files:
            assert not main_mod._TMP_ORPHAN_RE.match(name), f"must NOT match real file: {name}"

        main_mod._sweep_tmp_orphans(home=home)
        remaining = {p.name for p in home.iterdir()}
        assert not (set(aged_orphans) & remaining), sorted(set(aged_orphans) & remaining)
        assert set(real_files) <= remaining, sorted(set(real_files) - remaining)


def test_accounts_wake_bypasses_min_take_interval() -> None:
    """Explicit external wake invalidates the 5 s refresh floor without forcing full network fetch."""
    from types import SimpleNamespace
    from cc_usage_widget import accounts as accounts_mod

    take_calls: list[tuple[bool, bool]] = []

    class _FakeSource:
        def take(self, *, full: bool = False, store_only: bool = False) -> Any:
            take_calls.append((full, store_only))
            return SimpleNamespace(active_number="1", entries=(), accounts={})

    fake_backend = SimpleNamespace(
        snapshot_source=_FakeSource(),
        switcher=None,
        settings_store=None,
    )
    src = accounts_mod.SwapAccountSource()
    src._backend = fake_backend  # type: ignore[assignment]
    src._engine = object()  # simulate active autoswitch engine so store_only=True when force=False

    src.refresh(force=False)
    assert take_calls == [(False, True)], take_calls
    saved_ts = src._snapshot_at

    # Immediate second refresh(force=False) within 5s is throttled by _MIN_TAKE_INTERVAL_S.
    src.refresh(force=False)
    assert take_calls == [(False, True)], take_calls

    # External wake invalidates the 5s floor once without corrupting _snapshot_at.
    src.invalidate_min_interval()
    assert src._snapshot_at == saved_ts
    src.refresh(force=False)
    assert take_calls == [(False, True), (False, True)], take_calls

    # Subsequent uninvalidated refresh within 5s is throttled again.
    src.refresh(force=False)
    assert take_calls == [(False, True), (False, True)], take_calls


def _tests() -> list[tuple[str, Any]]:
    items = [
        (name, obj)
        for name, obj in globals().items()
        if name.startswith("test_") and callable(obj)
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
    if failures:
        print("failed: " + ", ".join(failures))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
