"""Capacity, trap 2.6 (SPEC-CAPACITY 2.6, 17.7): a folder name or an argv that holds ``$(...)``
and backticks reaches no shell anywhere in the Capacity engine.

The engine reads other programs' command lines and folders and then spawns helpers of its own
(``ps``, ``top``, ``launchctl``, ``git``). One helper built as a shell string, or one argument
assembled from what it read, would run whatever a folder's name says. Reading the code proves
nothing about the next edit, so this file proves it with a spawn recorder: every
``subprocess.Popen``, ``os.posix_spawn`` and ``os.posix_spawnp`` call is recorded (and goes
ahead, read-only), ``os.system`` and ``os.popen`` refuse, and the whole engine runs over a
process table and a repository whose names hold the trap. Then: no call had ``shell=True``,
none ran a shell, none carried the trap's text, Capacity's own helpers ran by absolute path,
and the canary files the trap would create do not exist.

SAFETY. The real helpers this runs are read-only (``ps``, ``top -l 1``, ``launchctl print``,
``git status`` and the like in a repository this file makes under ``tempfile.mkdtemp``). Stops
go to a recording killer, the Trash to a recording stand-in. Names are synthetic.

Run directly::

    CC_USAGE_WIDGET_NO_REVEAL=1 ~/.local/share/uv/tools/claude-swap/bin/python tests/test_capacity_shell_trap.py
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import traceback
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")  # never open Finder, quit or signal from a test
_GIT_HOME = tempfile.mkdtemp(prefix="trap-gitcfg-")
os.environ.update({
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_NOSYSTEM": "1",
    "XDG_CONFIG_HOME": _GIT_HOME,
    "GIT_AUTHOR_NAME": "pat",
    "GIT_AUTHOR_EMAIL": "pat@example.com",
    "GIT_COMMITTER_NAME": "pat",
    "GIT_COMMITTER_EMAIL": "pat@example.com",
    "GIT_TERMINAL_PROMPT": "0",
})

from cc_usage_widget import apps, capacity, capacity_stop, procs, worktrees_trash  # noqa: E402
from cc_usage_widget.procs import HostSample, StaticTable  # noqa: E402
from cc_usage_widget.worktrees import WorktreeEngine, token_for  # noqa: E402

GIB = 1024**3
MIB = 1024**2
UID = os.getuid()
NOW = 1_800_000_000.0
PANEL = 900
SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "fish", "csh", "tcsh"}
_TOP = Path(tempfile.mkdtemp(prefix="trap-")).resolve()
CANARY = _TOP / "PWNED"


def _trap(word: str) -> str:
    """A name a shell would run twice: once for ``$(...)``, once for the backticks."""
    return f"{word}-$(touch {CANARY}-dollar)-`touch {CANARY}-tick`"


class Spawns:
    """Records every spawn and lets it go ahead; refuses the two calls that always use a shell."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[str, ...], bool]] = []
        self.refused: list[str] = []
        self._lock = threading.Lock()
        self._saved: dict[str, Any] = {}

    def record(self, how: str, argv: Any, shell: bool = False) -> None:
        words = (argv,) if isinstance(argv, (str, bytes)) else tuple(argv or ())
        with self._lock:
            self.calls.append((how, tuple(os.fsdecode(w) if isinstance(w, bytes) else str(w) for w in words),
                               bool(shell)))

    def __enter__(self) -> "Spawns":
        real_popen = subprocess.Popen
        spawns = self

        class Recording(real_popen):  # type: ignore[misc, valid-type]
            def __init__(self, args: Any, *a: Any, **kw: Any) -> None:
                spawns.record("Popen", args, kw.get("shell", False))
                super().__init__(args, *a, **kw)

        self._saved = {"Popen": real_popen, "posix_spawn": os.posix_spawn, "posix_spawnp": os.posix_spawnp,
                       "system": os.system, "popen": os.popen}

        def wrap(name: str) -> Any:
            real = self._saved[name]

            def call(path: Any, argv: Any, *a: Any, **kw: Any) -> Any:
                spawns.record(name, argv)
                return real(path, argv, *a, **kw)

            return call

        def refuse(name: str) -> Any:
            def call(*a: Any, **_kw: Any) -> Any:
                spawns.refused.append(name)
                raise OSError(f"{name} refused by the spawn recorder")

            return call

        subprocess.Popen = Recording  # type: ignore[misc]
        os.posix_spawn = wrap("posix_spawn")  # type: ignore[assignment]
        os.posix_spawnp = wrap("posix_spawnp")  # type: ignore[assignment]
        os.system = refuse("system")  # type: ignore[assignment]
        os.popen = refuse("popen")  # type: ignore[assignment]
        return self

    def __exit__(self, *_exc: Any) -> None:
        subprocess.Popen = self._saved["Popen"]  # type: ignore[misc]
        os.posix_spawn = self._saved["posix_spawn"]  # type: ignore[assignment]
        os.posix_spawnp = self._saved["posix_spawnp"]  # type: ignore[assignment]
        os.system = self._saved["system"]  # type: ignore[assignment]
        os.popen = self._saved["popen"]  # type: ignore[assignment]

    def assert_no_shell(self, *, absolute: bool) -> None:
        assert not self.refused, self.refused
        for how, argv, shell in self.calls:
            assert not shell, (how, argv)
            assert argv and os.path.basename(argv[0]) not in SHELLS, (how, argv)
            assert not any("$(" in word or "`" in word for word in argv), (how, argv)
            if absolute:
                assert argv[0].startswith("/"), (how, argv)
        assert not list(_TOP.glob("PWNED*")), "the trap ran"


def _host() -> HostSample:
    return HostSample(ram_total=48 * GIB, free=4 * GIB, purgeable=GIB, inactive=8 * GIB, file_backed=4 * GIB,
                      compressor_occupied=2 * GIB, compressor_stored=6 * GIB, swap_used=0, swap_total=0,
                      pressure=procs.PRESSURE_NORMAL, ncpu=8, cpu_idle_ticks=500, cpu_total_ticks=1000,
                      thermal="nominal", disk_free=100 * GIB, disk_total=500 * GIB)


def _trap_table() -> StaticTable:
    """Leftover candidates, a session and an app whose argv and folders hold the trap."""
    start = int((NOW - 7200) * 1e6)
    folder = f"/work/{_trap('orbit')}"
    rows: dict[int, dict[str, Any]] = {
        PANEL: dict(ppid=50, uid=UID, ruid=UID, start_us=start, footprint=100 * MIB, cwd="/work",
                    argv=("python3", "-m", "cc_usage_widget"), path="/opt/python/bin/python3",
                    env={"XPC_SERVICE_NAME": "0"}),
        600: dict(ppid=1, uid=UID, ruid=UID, start_us=start, footprint=2 * GIB, cwd=folder,
                  argv=("node", f"{folder}/{_trap('server')}.js", _trap("--flag")), path="/opt/node/bin/node",
                  env=None),
        601: dict(ppid=600, uid=UID, ruid=UID, start_us=start, footprint=GIB, cwd=folder,
                  argv=("node", _trap("worker")), path="/opt/node/bin/node", env={"XPC_SERVICE_NAME": "0"}),
        610: dict(ppid=1, uid=UID, ruid=UID, start_us=start, footprint=300 * MIB, cwd=folder,
                  argv=("claude", _trap("--resume")), path="/opt/claude/versions/2.1.0"),
        620: dict(ppid=1, uid=UID, ruid=UID, start_us=start, footprint=3 * GIB, cwd=folder,
                  argv=(f"/Applications/{_trap('Orbit')}.app/Contents/MacOS/Orbit",),
                  path=f"/Applications/{_trap('Orbit')}.app/Contents/MacOS/Orbit"),
    }
    return StaticTable(rows, _host())


def test_the_capacity_engine_its_helpers_and_stop_reach_no_shell() -> None:
    """A pass (with ``ps``, ``top`` and ``launchctl`` really run, read-only), a judge, a Stop and
    a Force stop with a recording killer, the app offers and the session hosts, all over a table
    whose command lines and folders hold the trap: no shell, the helpers by absolute path."""
    table = _trap_table()
    start = int((NOW - 7200) * 1e6)
    with Spawns() as spawns:
        snap = capacity.collect_once((), {}, table=table, sleep=lambda _s: None, self_pid=PANEL, cpu_window=0.0,
                                     foreign_runner=procs.run_ps, system_big_runner=procs.run_ps,
                                     launchd_jobs=lambda: procs.launchd_job_pids())
        engine = capacity.CapacityEngine(table, clock=lambda: NOW, self_pid=PANEL, folder_stat=lambda _p: None,
                                         sleep=lambda _s: None, launchd_jobs=lambda: procs.launchd_job_pids())
        engine.sample((), {})
        sent: list[tuple[int, int]] = []
        for pid in (600, 601, 610, 620):
            capacity_stop.stop(pid, start, judge=engine.judge, killer=lambda p, s: sent.append((p, s)))
            capacity_stop.force_stop(pid, start, judge=engine.judge, identity=lambda _p: start,
                                     killer=lambda p, s: sent.append((p, s)))
        hosts = apps.session_hosts(table, ())
        apps.offers(snap, hosts, (), table=table)
    assert snap.ok, snap.notes
    spawns.assert_no_shell(absolute=True)  # first: a shell call must fail here, by name
    whats = {os.path.basename(argv[0]) for how, argv, _shell in spawns.calls if how == "Popen"}
    assert {"ps", "top", "launchctl"} <= whats, f"the helpers did not run, so nothing was proven: {whats}"
    # A folder's last part may still carry a backtick into a row's name (``place_for`` cuts at the
    # last slash): that is text a person reads, and every surface hands it on as data (the
    # notification fallback passes it to osascript as an item of argv, never inside a script).


def _git(cwd: Path | str, *args: str) -> None:
    done = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, (args, done.stderr)


def test_a_worktree_whose_folder_name_holds_the_trap_reaches_no_shell() -> None:
    """Discovery, a slice, the judge (every git call of the ten rules), the size walk and the
    move with a recording Trash, in a repository whose worktree folder is named with the trap."""
    main = _TOP / "work" / "orbit"
    main.mkdir(parents=True)
    _git(main, "init", "-q", "-b", "main")
    (main / "README.md").write_text("orbit\n")
    _git(main, "add", "-A")
    _git(main, "commit", "-q", "-m", "first")
    _git(main, "update-ref", "refs/remotes/origin/main", "HEAD")
    lane = main / ".claude" / "worktrees" / _trap("lane")
    lane.parent.mkdir(parents=True)
    _git(main, "worktree", "add", "-q", "-b", "lane-1", str(lane), "main")
    admin = os.path.normpath(os.path.join(str(lane), (lane / ".git").read_text().strip()[len("gitdir:"):].strip()))
    token = token_for(admin)
    trash = _TOP / "Trash"
    trash.mkdir()
    table = StaticTable({os.getpid(): {"cwd": "/", "start_us": 1},
                         7000: {"cwd": str(lane), "argv": ("claude", _trap("x")), "path": "/opt/claude/versions/2.1.0",
                                "start_us": 1}})
    moved: list[str] = []
    with Spawns() as spawns:
        engine = WorktreeEngine(table=table, clock=lambda: NOW, codex_root=str(_TOP / "codex"),
                                trash_dir=str(trash), app_registry=lambda: ((), ()))
        engine.discover([str(lane)], [str(main)])
        engine.read_slice(30.0)
        verdict = engine.judge(token)
        engine.walk_sizes(5.0)
        worktrees_trash.trash(token, engine=engine, trasher=lambda p: moved.append(p) or p)
    assert verdict.token == token and verdict.name, verdict
    spawns.assert_no_shell(absolute=False)  # git is found on PATH by exec, never by a shell
    assert any(os.path.basename(argv[0]) == "git" for _how, argv, _s in spawns.calls), "git never ran"
    assert not list(lane.glob("PWNED*")) and not list(main.glob("PWNED*")), "the trap ran in a git folder"


# ---------------------------------------------------------------------------------------------


def _tests() -> list[tuple[str, Any]]:
    items = [(name, obj) for name, obj in globals().items() if name.startswith("test_") and callable(obj)]
    return sorted(items, key=lambda pair: pair[1].__code__.co_firstlineno)


def _uncollected_tests(collected: list[tuple[str, Any]]) -> list[str]:
    try:
        source = Path(__file__).read_text(encoding="utf-8")
    except OSError:  # pragma: no cover
        return []
    declared = re.findall(r"^def (test_\w+)", source, re.MULTILINE)
    found = {name for name, _ in collected}
    return [name for name in declared if name not in found]


def main() -> int:
    failures: list[str] = []
    tests = _tests()
    try:
        for name, func in tests:
            try:
                func()
            except Exception:
                failures.append(name)
                print(f"FAIL  {name}")
                print(traceback.format_exc().rstrip())
            else:
                print(f"pass  {name}")
    finally:
        shutil.rmtree(_TOP, ignore_errors=True)
        shutil.rmtree(_GIT_HOME, ignore_errors=True)
    total = len(tests)
    print(f"\n{total - len(failures)} passed, {len(failures)} failed, out of {total}")
    if failures:
        print("failed: " + ", ".join(failures))
    orphans = _uncollected_tests(tests)
    if orphans:
        print("ERROR: tests never collected: " + ", ".join(orphans))
    return 1 if (failures or orphans) else 0


if __name__ == "__main__":
    raise SystemExit(main())
