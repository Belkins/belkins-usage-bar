"""Tests for upstream claude-swap v1.2.0 infrastructure adoptions:

1. ``install.sh`` LaunchAgent plist proxy / CA-bundle / Claude profile
   ``EnvironmentVariables`` forwarding, XML escaping, empty lowercase proxy
   preservation (``https_proxy=""``), unset omission, and atomic 0600 writes
   (upstream #519).
2. Fork-free macOS subprocess spawning in ``fleet.py``, ``__main__.py``, and
   ``notify.py`` via ``claude_swap.spawn.run`` with stdlib Darwin
   ``posix_spawn`` fallback and monkeypatch compatibility (upstream #518).
3. Claude 24h pre-expiry login countdown and lapsed-plan (``plan_expired``)
   ledger-deduped notifications in ``notify.py`` (upstream #392, #499).

All tests run hermetically inside temporary directories — never touching
``~/Library/LaunchAgents``, live credentials, or the real Notification Center.
"""

from __future__ import annotations

import os
import plistlib
import shutil
import stat
import subprocess
import sys
import tempfile
import traceback
import types
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")

sys.path.insert(0, str(REPO_ROOT))

from cc_usage_widget import __main__ as main_mod  # noqa: E402
from cc_usage_widget import fleet as fleet_mod  # noqa: E402
from cc_usage_widget import notify as notify_mod  # noqa: E402
from cc_usage_widget.contracts import (  # noqa: E402
    VENDOR_CLAUDE,
    VENDOR_CODEX,
    normalize_settings,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_FAKE_LAUNCHCTL = """#!/bin/sh
case "$1" in
  print) exit 113 ;;
  bootout) exit 0 ;;
  bootstrap) exit 0 ;;
esac
exit 0
"""


def _run_isolated_install(
    root: Path,
    extra_env: dict[str, str] | None = None,
) -> tuple[subprocess.CompletedProcess[str], Path]:
    """Run a copy of ``install.sh --launch-agent`` in a temp HOME and return
    ``(completed_proc, plist_path)`` without touching the host LaunchAgents."""
    here = root / "widget"
    shutil.copytree(
        REPO_ROOT / "cc_usage_widget",
        here / "cc_usage_widget",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    shutil.copy2(REPO_ROOT / "install.sh", here / "install.sh")

    venv = root / "venv"
    (venv / "bin").mkdir(parents=True)
    stub_site = root / "stub_site"
    stub_site.mkdir()
    (stub_site / "rumps.py").write_text("", encoding="utf-8")
    (stub_site / "AppKit.py").write_text("", encoding="utf-8")
    py_stub = venv / "bin" / "python"
    py_stub.write_text(
        f'#!/bin/sh\nPYTHONPATH="{stub_site}${{PYTHONPATH:+:$PYTHONPATH}}" exec "{sys.executable}" "$@"\n',
        encoding="utf-8",
    )
    py_stub.chmod(0o755)

    fakebin = root / "fakebin"
    fakebin.mkdir()
    lc = fakebin / "launchctl"
    lc.write_text(_FAKE_LAUNCHCTL, encoding="utf-8")
    lc.chmod(0o755)

    home = root / "home"
    home.mkdir()
    env: dict[str, str] = {
        "HOME": str(home),
        "PATH": f"{fakebin}:/usr/bin:/bin:/usr/sbin:/sbin",
        "CC_WIDGET_VENV": str(venv),
    }
    if extra_env:
        env.update(extra_env)

    proc = subprocess.run(
        ["/bin/bash", str(here / "install.sh"), "--launch-agent"],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    plist_path = home / "Library" / "LaunchAgents" / "com.cc-usage-widget.plist"
    return proc, plist_path


@dataclass(frozen=True)
class _ClaudeRowStub:
    slot: int = 1
    alias: str = "primary"
    email: str = "private@example.test"
    is_active: bool = True
    vendor: str = VENDOR_CLAUDE
    switchable: bool = True
    disabled: bool = False
    five_hour_pct: float | None = 15.0
    seven_day_pct: float | None = 25.0
    five_hour_resets_at: str | None = None
    seven_day_resets_at: str | None = None
    scoped_windows: tuple[tuple[str, float], ...] = ()
    scoped_resets_at: tuple[tuple[str, str], ...] = ()
    expired_windows: tuple[str, ...] = ()
    attention_note: str = ""
    attention_kind: str = ""
    login_expires_at: float | None = None
    plan_expired: bool = False


@dataclass(frozen=True)
class _SnapStub:
    accounts: tuple[Any, ...] = ()
    quota_rows: tuple[Any, ...] = ()
    account_notes: dict[int, str] = field(default_factory=dict)
    account_note_kinds: dict[int, str] = field(default_factory=dict)
    settings: dict[str, Any] = field(default_factory=lambda: dict(normalize_settings({})))


class _RecordingSender:
    def __init__(self) -> None:
        self.events: list[notify_mod.Event] = []

    def send(self, event: notify_mod.Event) -> bool:
        self.events.append(event)
        return True


def _make_notifier(
    root: Path,
    *,
    clock: Any,
    settings: dict[str, Any] | None = None,
) -> tuple[notify_mod.Notifier, _RecordingSender]:
    mac = _RecordingSender()
    cfg = normalize_settings(settings or {})
    notifier = notify_mod.Notifier(
        settings=lambda: cfg,
        ledger_path=root / "notify_state.json",
        credentials_path=root / "notify.json",
        mac_sender=mac,
        clock=clock,
        dispatch=lambda work: work(),
    )
    return notifier, mac


# ---------------------------------------------------------------------------
# 1. install.sh LaunchAgent proxy / CA-bundle / profile forwarding (#519)
# ---------------------------------------------------------------------------


def test_install_sh_passes_bash_syntax_check() -> None:
    proc = subprocess.run(
        ["/bin/bash", "-n", str(REPO_ROOT / "install.sh")],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert proc.returncode == 0, proc.stderr


def test_install_sh_forwards_proxy_ca_profile_env_with_xml_escaping_and_0600() -> None:
    if sys.platform != "darwin":
        return
    # Secret-like canary with XML special chars (&, <, >, ", ') to verify both
    # proper XML escaping and that install.sh never echoes env values.
    proxy_val = "http://corp&user:p<a's\"s>@proxy.example.test:8443/?a=1&b=2"
    extra_env = {
        "HTTPS_PROXY": proxy_val,
        "https_proxy": "",  # Explicitly empty lowercase MUST be preserved!
        "NO_PROXY": "localhost,127.0.0.1,.corp.local",
        "SSL_CERT_FILE": "/etc/ssl/certs/corp&ca.pem",
        "SSL_CERT_DIR": "/etc/ssl/corp-certs",
        "CLAUDE_CONFIG_DIR": "/tmp/custom-claude",
        "CLAUDE_SECURESTORAGE_CONFIG_DIR": "",
        "XDG_DATA_HOME": "/tmp/xdg-data",
        # Unrelated env var MUST NOT be forwarded
        "UNRELATED_SECRET_TOKEN": "DO_NOT_FORWARD_999",
    }
    with tempfile.TemporaryDirectory() as tmp:
        proc, plist_path = _run_isolated_install(Path(tmp), extra_env=extra_env)
        assert proc.returncode == 0, (proc.returncode, proc.stdout, proc.stderr)
        assert plist_path.is_file()

        # Mode must be 0600 (owner rw only) and no temp leftovers beside plist
        mode = stat.S_IMODE(plist_path.stat().st_mode)
        assert mode == 0o600, f"expected 0600, got {mode:04o}"
        leftovers = [p.name for p in plist_path.parent.iterdir() if p.name.startswith(".com.cc-usage-widget")]
        assert leftovers == [], leftovers

        # Proxy value / unrelated secret must never be echoed to stdout or stderr
        combined_out = proc.stdout + proc.stderr
        assert proxy_val not in combined_out
        assert "DO_NOT_FORWARD_999" not in combined_out

        # Valid XML plist with exact forwarded dict
        raw_bytes = plist_path.read_bytes()
        assert b"&amp;" in raw_bytes and b"&lt;" in raw_bytes, "XML escaping missing"
        data = plistlib.loads(raw_bytes)
        env_dict = data.get("EnvironmentVariables")
        assert isinstance(env_dict, dict), data

        # Set vars (including empty lowercase https_proxy="") are preserved verbatim
        assert env_dict["HTTPS_PROXY"] == proxy_val
        assert "https_proxy" in env_dict and env_dict["https_proxy"] == ""
        assert env_dict["NO_PROXY"] == "localhost,127.0.0.1,.corp.local"
        assert env_dict["SSL_CERT_FILE"] == "/etc/ssl/certs/corp&ca.pem"
        assert env_dict["SSL_CERT_DIR"] == "/etc/ssl/corp-certs"
        assert env_dict["CLAUDE_CONFIG_DIR"] == "/tmp/custom-claude"
        assert "CLAUDE_SECURESTORAGE_CONFIG_DIR" in env_dict
        assert env_dict["CLAUDE_SECURESTORAGE_CONFIG_DIR"] == ""
        assert env_dict["XDG_DATA_HOME"] == "/tmp/xdg-data"

        # Unset allowlisted vars and non-allowlisted vars are omitted
        assert "http_proxy" not in env_dict
        assert "HTTP_PROXY" not in env_dict
        assert "no_proxy" not in env_dict
        assert "UNRELATED_SECRET_TOKEN" not in env_dict


def test_install_sh_omits_environment_variables_when_none_set() -> None:
    if sys.platform != "darwin":
        return
    with tempfile.TemporaryDirectory() as tmp:
        proc, plist_path = _run_isolated_install(Path(tmp), extra_env={})
        assert proc.returncode == 0, (proc.returncode, proc.stdout, proc.stderr)
        assert stat.S_IMODE(plist_path.stat().st_mode) == 0o600
        data = plistlib.loads(plist_path.read_bytes())
        assert "EnvironmentVariables" not in data, data
        assert data["Label"] == "com.cc-usage-widget"
        assert data["ExitTimeOut"] >= 20


# ---------------------------------------------------------------------------
# 2. Fork-free macOS spawning in fleet.py, __main__.py, notify.py (#518)
# ---------------------------------------------------------------------------


def _with_mock_cswap_spawn(fake_run: Any, fn: Any) -> Any:
    """Temporarily install a fake ``claude_swap.spawn`` module in ``sys.modules``."""
    sentinel = object()
    had_pkg = "claude_swap" in sys.modules
    orig_pkg = sys.modules.get("claude_swap", sentinel)
    orig_mod = sys.modules.get("claude_swap.spawn", sentinel)
    fake_mod = types.ModuleType("claude_swap.spawn")
    fake_mod.run = fake_run  # type: ignore[attr-defined]
    if not had_pkg:
        pkg = types.ModuleType("claude_swap")
        pkg.__path__ = []  # type: ignore[attr-defined]
        sys.modules["claude_swap"] = pkg
    sys.modules["claude_swap.spawn"] = fake_mod
    try:
        return fn()
    finally:
        if orig_mod is sentinel:
            sys.modules.pop("claude_swap.spawn", None)
        else:
            sys.modules["claude_swap.spawn"] = orig_mod  # type: ignore[assignment]
        if not had_pkg:
            sys.modules.pop("claude_swap", None)
        elif orig_pkg is not sentinel:
            sys.modules["claude_swap"] = orig_pkg  # type: ignore[assignment]


def _without_cswap_spawn(fn: Any) -> Any:
    """Temporarily hide ``claude_swap.spawn`` so import raises ModuleNotFoundError."""
    sentinel = object()
    orig_mod = sys.modules.get("claude_swap.spawn", sentinel)
    sys.modules["claude_swap.spawn"] = None  # type: ignore[assignment]
    try:
        return fn()
    finally:
        if orig_mod is sentinel:
            sys.modules.pop("claude_swap.spawn", None)
        else:
            sys.modules["claude_swap.spawn"] = orig_mod  # type: ignore[assignment]


def test_spawn_run_delegates_to_claude_swap_spawn_across_all_three_modules() -> None:
    for mod in (fleet_mod, main_mod, notify_mod):
        calls: list[tuple[Any, dict[str, Any]]] = []

        def _fake_cswap_run(cmd: Any, **kw: Any) -> Any:
            calls.append((list(cmd), dict(kw)))
            return subprocess.CompletedProcess(cmd, 0, stdout="from-cswap-spawn", stderr="")

        res = _with_mock_cswap_spawn(
            _fake_cswap_run,
            lambda m=mod: m._spawn_run(["/bin/echo", "hi"], capture_output=True, text=True),
        )
        assert res.stdout == "from-cswap-spawn", mod.__name__
        assert calls == [(["/bin/echo", "hi"], {"capture_output": True, "text": True})], mod.__name__


def test_spawn_run_fallback_uses_darwin_posix_spawn_without_cswap() -> None:
    if sys.platform != "darwin":
        return
    for mod in (fleet_mod, main_mod, notify_mod):
        seen: list[tuple[list[str], dict[str, Any]]] = []

        def _spy(cmd: Any, **kw: Any) -> Any:
            seen.append((list(cmd), dict(kw)))
            return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

        # Force no inheritable FDs > 2 so posix_spawn path triggers deterministically
        orig_fds = mod._inheritable_fds_above_stdio
        mod._inheritable_fds_above_stdio = lambda: False  # type: ignore[assignment]
        try:
            mod._stdlib_spawn_run(["echo", "hello"], _runner=_spy, capture_output=True, text=True)
            assert len(seen) == 1
            argv, kw = seen[0]
            assert os.path.isabs(argv[0]) and argv[0].endswith("/echo"), argv
            assert argv[1:] == ["hello"]
            assert kw.get("close_fds") is False, kw

            # Pass-through kwarg (e.g. cwd) keeps fork path (no close_fds=False forced)
            seen.clear()
            mod._stdlib_spawn_run(["echo", "hello"], _runner=_spy, cwd="/tmp")
            assert len(seen) == 1
            assert "close_fds" not in seen[0][1], seen[0]
        finally:
            mod._inheritable_fds_above_stdio = orig_fds  # type: ignore[assignment]

        # Inheritable FD > 2 falls back cleanly (no close_fds=False)
        seen.clear()
        mod._inheritable_fds_above_stdio = lambda: True  # type: ignore[assignment]
        try:
            mod._stdlib_spawn_run(["echo", "hello"], _runner=_spy, capture_output=True)
            assert len(seen) == 1
            assert "close_fds" not in seen[0][1], seen[0]
        finally:
            mod._inheritable_fds_above_stdio = orig_fds  # type: ignore[assignment]

        # Live end-to-end execution with claude_swap.spawn hidden
        res = _without_cswap_spawn(
            lambda m=mod: m._spawn_run(["echo", "fork-free"], capture_output=True, text=True)
        )
        assert res.returncode == 0 and res.stdout.strip() == "fork-free", mod.__name__


def test_spawn_run_handles_incompatible_cswap_spawn_signature_and_monkeypatches() -> None:
    # 1. Signature mismatch on claude_swap.spawn.run falls back cleanly
    def _bad_sig() -> None:
        raise AssertionError("should fail with TypeError before body")

    res = _with_mock_cswap_spawn(
        _bad_sig,
        lambda: fleet_mod._spawn_run(["echo", "recovered"], capture_output=True, text=True),
    )
    assert res.returncode == 0 and res.stdout.strip() == "recovered"

    # 2. Monkeypatching main_mod.subprocess STILL intercepts _detect_rival_engines
    #    even when claude_swap.spawn is present (regression guard for test_regressions.py).
    cswap_called: list[bool] = []
    sub_called: list[list[str]] = []

    class _FakeSubprocess:
        SubprocessError = subprocess.SubprocessError

        @staticmethod
        def run(cmd: Any, **_kw: Any) -> Any:
            sub_called.append(list(cmd))
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    orig_sub = main_mod.subprocess
    main_mod.subprocess = _FakeSubprocess  # type: ignore[assignment]
    try:
        rivals = _with_mock_cswap_spawn(
            lambda *a, **k: (cswap_called.append(True), subprocess.CompletedProcess(a, 0, "", ""))[1],
            main_mod._detect_rival_engines,
        )
        assert rivals == []
        assert not cswap_called, "patched main_mod.subprocess was bypassed!"
        assert sub_called and sub_called[0][0] == "/usr/bin/pgrep", sub_called
    finally:
        main_mod.subprocess = orig_sub  # type: ignore[assignment]


def test_mac_sender_default_osascript_uses_spawn_run() -> None:
    calls: list[list[str]] = []

    def _fake_cswap_run(cmd: Any, **_kw: Any) -> Any:
        calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    sender = notify_mod.MacSender(notifier=lambda *_a: (_ for _ in ()).throw(RuntimeError("no rumps")))
    ev = notify_mod.Event(
        key="k", kind="test", severity=notify_mod.SEVERITY_INFO, title="Title", subtitle="Sub", message="Msg"
    )
    ok = _with_mock_cswap_spawn(_fake_cswap_run, lambda: sender.send(ev))
    assert ok is True
    assert len(calls) == 1 and calls[0][0] == "osascript", calls


def test_fleet_stdlib_ps_fallback_uses_spawn_run() -> None:
    calls: list[list[str]] = []

    def _fake_cswap_run(cmd: Any, **_kw: Any) -> Any:
        calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, stdout="Mon Nov 27 10:00:00 2026 claude\n", stderr="")

    ok = _with_mock_cswap_spawn(
        _fake_cswap_run,
        lambda: fleet_mod._stdlib_pid_matches_proc_start(12345, "Mon Nov 27 10:00:00 2026"),
    )
    assert ok is True
    assert len(calls) == 1 and calls[0][:2] == ["ps", "-p"], calls


# ---------------------------------------------------------------------------
# 3. Claude 24h pre-expiry login countdown & lapsed-plan alerts (#392, #499)
# ---------------------------------------------------------------------------


def test_claude_login_expiring_within_24h_fires_once_and_dedupes_across_countdown() -> None:
    now = 1_760_000_000.0
    expires_at = now + 12 * 3600.0  # 12h remaining

    row_12h = _ClaudeRowStub(slot=2, alias="work-max", email="secret@corp.test", login_expires_at=expires_at)
    snap_clean = _SnapStub(accounts=(_ClaudeRowStub(slot=2, alias="work-max", login_expires_at=None),))
    snap_12h = _SnapStub(accounts=(row_12h,))

    # Pure detect() fires on transition into <= 24h window
    events = notify_mod.detect(snap_clean, snap_12h, now=now)
    assert len(events) == 1, events
    ev = events[0]
    assert ev.severity == notify_mod.SEVERITY_WARN
    assert "Claude #2 (work-max)" in ev.title
    assert "12h" in ev.subtitle
    assert "bswap add" in ev.message
    # Strict privacy: raw email must never leak
    assert "secret@corp.test" not in ev.text
    assert "secret@corp.test" not in ev.key

    # Ledger dedup: ticking forward to 6h and 30m left MUST NOT re-fire
    with tempfile.TemporaryDirectory() as tmp:
        clock = [now]
        notifier, mac = _make_notifier(Path(tmp), clock=lambda: clock[0])
        sent1 = notifier.notify(None, snap_12h)
        assert len(sent1) == 1 and len(mac.events) == 1

        # 6 hours later (6h left, same expiry_bucket) -> silent
        clock[0] = now + 6 * 3600.0
        sent2 = notifier.notify(snap_12h, snap_12h)
        assert sent2 == [] and len(mac.events) == 1

        # Restart with a fresh Notifier sharing the same ledger -> STILL silent
        clock[0] = now + 11 * 3600.0
        notifier2, mac2 = _make_notifier(Path(tmp), clock=lambda: clock[0])
        sent3 = notifier2.notify(None, snap_12h)
        assert sent3 == [] and mac2.events == []

        # User runs `bswap add` -> expiry jumps to 30 days out -> key releases
        refreshed = _SnapStub(
            accounts=(_ClaudeRowStub(slot=2, alias="work-max", login_expires_at=clock[0] + 30 * 86400.0),)
        )
        clock[0] += 120.0
        assert notifier2.notify(snap_12h, refreshed) == []

        # Weeks later, new login enters <= 24h window -> new expiry_bucket fires once!
        new_exp = clock[0] + 29 * 86400.0 + 10 * 3600.0
        clock[0] += 29 * 86400.0
        snap_next = _SnapStub(
            accounts=(_ClaudeRowStub(slot=2, alias="work-max", login_expires_at=new_exp),)
        )
        sent4 = notifier2.notify(refreshed, snap_next)
        assert len(sent4) == 1 and len(mac2.events) == 1
        assert sent4[0].key != sent1[0].key


def test_claude_login_expiring_ignores_over_24h_past_and_already_dead_sentinel() -> None:
    now = 1_760_000_000.0

    # > 24h away -> silent
    far = _SnapStub(accounts=(_ClaudeRowStub(slot=1, login_expires_at=now + 86_401.0),))
    assert notify_mod.detect(None, far, now=now) == []

    # Exact 24h boundary -> fires
    exact = _SnapStub(accounts=(_ClaudeRowStub(slot=1, login_expires_at=now + 86_400.0),))
    ev_exact = notify_mod.detect(None, exact, now=now)
    assert len(ev_exact) == 1 and "24h" in ev_exact[0].subtitle

    # Already expired (<= 0) -> silent (handled by dead-login sentinel)
    past = _SnapStub(accounts=(_ClaudeRowStub(slot=1, login_expires_at=now - 5.0),))
    assert notify_mod.detect(None, past, now=now) == []

    # Dead-login sentinel already active -> does not double-alert
    dead = _SnapStub(
        accounts=(_ClaudeRowStub(slot=1, login_expires_at=now + 3600.0),),
        account_notes={1: "re-login needed"},
        account_note_kinds={1: "re-login needed"},
    )
    events = notify_mod.detect(None, dead, now=now)
    assert [e.kind for e in events] == ["sentinel"], events

    # Non-Claude row with login_expires_at -> ignored by Claude rule
    codex_row = _ClaudeRowStub(slot=-1, vendor=VENDOR_CODEX, login_expires_at=now + 3600.0)
    assert notify_mod.detect(None, _SnapStub(quota_rows=(codex_row,)), now=now) == []

    # Raw email accidentally placed in alias is scrubbed
    email_alias = _SnapStub(
        accounts=(_ClaudeRowStub(slot=3, alias="alice@corp.test", email="alice@corp.test", login_expires_at=now + 1800.0),)
    )
    ev_scrub = notify_mod.detect(None, email_alias, now=now)
    assert len(ev_scrub) == 1
    assert "@corp.test" not in ev_scrub[0].text
    assert "30m" in ev_scrub[0].subtitle


def test_claude_plan_expired_fires_once_dedupes_and_releases_on_renewal() -> None:
    healthy = _SnapStub(accounts=(_ClaudeRowStub(slot=4, alias="team-seat", email="team@corp.test", plan_expired=False),))
    lapsed = _SnapStub(accounts=(_ClaudeRowStub(slot=4, alias="team-seat", email="team@corp.test", plan_expired=True),))

    # Pure detect
    events = notify_mod.detect(healthy, lapsed)
    assert len(events) == 1, events
    ev = events[0]
    assert ev.kind == "plan-expired"
    assert ev.key == "claude-plan-expired:4"
    assert ev.severity == notify_mod.SEVERITY_WARN
    assert "Claude #4 (team-seat)" in ev.title
    assert "lapsed" in ev.subtitle.lower()
    assert "team@corp.test" not in ev.text
    assert notify_mod.rearms(ev.key) is False

    # Ledger dedup across ticks and restarts, release on renewal
    with tempfile.TemporaryDirectory() as tmp:
        clock = [2_000_000.0]
        notifier, mac = _make_notifier(Path(tmp), clock=lambda: clock[0])

        assert len(notifier.notify(healthy, lapsed)) == 1
        assert len(mac.events) == 1

        # Next tick while still lapsed -> suppressed
        clock[0] += 300.0
        assert notifier.notify(lapsed, lapsed) == []
        assert len(mac.events) == 1

        # Restart while still lapsed -> suppressed
        notifier2, mac2 = _make_notifier(Path(tmp), clock=lambda: clock[0])
        assert notifier2.notify(None, lapsed) == []
        assert mac2.events == []

        # Renewed -> key released after throttle window
        clock[0] += 300.0
        assert notifier2.notify(lapsed, healthy) == []

        # Future lapse -> notifies again
        clock[0] += 300.0
        sent_again = notifier2.notify(healthy, lapsed)
        assert len(sent_again) == 1 and len(mac2.events) == 1


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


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
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
